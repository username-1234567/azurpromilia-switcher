"""原地将已安装的客户端更新到官方启动器最新版本，并与同卷其他区共享硬链接。

原则：
- 严格只按各区官方启动器清单比对、更新和清理废弃包，绝不扫描或改动游戏内热更新文件；
- 与同卷其他已装客户端共享内容一致的文件（既用于新版本零下载更新，也用于原地去重释放空间）；
- 原地替换走临时硬链接 + os.replace 或 .part + os.replace，避免破坏已有文件；
- 不把几十 GiB 的旧游戏资源整份拷贝进 out/backup/，只对启动器索引文件保留覆盖备份。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import fetch, hardlinks, hashes, indexfile, manifest as manifest_mod, native, network, plan, yostar
from .journal import Entry


def _url(manifest: dict, info: dict) -> str:
    raw = info.get("url") or ""
    if raw.startswith("http"):
        return raw
    host = manifest.get("cdn_host") or ""
    return f"{host}/{raw.lstrip('/')}"


def _is_reparse_point(path: Path) -> bool:
    try:
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return path.is_symlink() or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _same_volume(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_dev == b.stat().st_dev
    except OSError:
        return False


def _same_inode(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _candidates_for_share(rel: str, manifest: dict) -> list[str]:
    """给出目标相对路径在其他区目录中可能的对应路径（兼容日服/国服目录映射）。"""
    out = [rel]
    seen = {rel}
    rules: list[tuple[str, str]] = []
    for jp, cn in yostar.PATH_MAP:
        rules.append((jp, cn))
        rules.append((cn, jp))
    for item in manifest.get("path_map") or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            a, b = str(item[0]), str(item[1])
            rules.append((a, b))
            rules.append((b, a))
    for src, dst in rules:
        cand = ""
        if rel == src:
            cand = dst
        elif src.endswith("/") and rel.startswith(src):
            cand = dst + rel[len(src):]
        if cand and cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def _filter_share_dirs(target: Path, share_dirs: list[Path] | None) -> list[Path]:
    """筛选出与 target 同卷、存在且不重叠的其他区客户端目录（只读来源）。"""
    if not share_dirs:
        return []
    target_resolved = target.resolve()
    result: list[Path] = []
    seen: set[Path] = {target_resolved}
    for raw in share_dirs:
        if raw is None:
            continue
        try:
            cand = Path(raw).resolve()
        except OSError:
            continue
        if cand in seen or not cand.is_dir():
            continue
        try:
            plan.validate_dirs(cand, target_resolved)
        except ValueError:
            continue
        if not _same_volume(cand, target_resolved):
            continue
        seen.add(cand)
        result.append(cand)
    return result


def read_installed_state(
    target: Path,
    kind: str,
    previous_manifest: dict | None = None,
) -> tuple[str, set[str]]:
    """仅从启动器索引读取当前已装版本号与旧版启动器文件集合，绝不扫描游戏目录。"""
    old_version = ""
    old_files: set[str] = set()

    if kind == hashes.CRC64:
        man_path = target / "manifest.json"
        if man_path.is_file():
            try:
                doc = json.loads(man_path.read_text("utf-8"))
                old_version = str(doc.get("version") or "")
                for item in doc.get("files") or []:
                    raw_path = str(item.get("path") or "").lstrip("/")
                    if not raw_path:
                        continue
                    try:
                        old_files.add(plan.safe_rel(raw_path))
                    except ValueError:
                        continue
            except (OSError, ValueError):
                old_version = ""
                old_files = set()
    else:
        ver_path = target / "_index" / "version"
        if ver_path.is_file():
            try:
                vdoc = json.loads(ver_path.read_text("utf-8"))
                old_version = str(vdoc.get("version") or "")
            except (OSError, ValueError):
                old_version = ""
        if old_version:
            try:
                safe_ver = plan.safe_rel(old_version)
                idx_file = target / "_index" / safe_ver
                if "/" not in safe_ver and idx_file.is_file():
                    blob = idx_file.read_bytes()
                    text = blob.decode("utf-8", "ignore")
                    if "\x00" in text[:64] or "," not in text[:2000]:
                        text = manifest_mod.decrypt_index(blob)
                    parsed = manifest_mod.parse_index(text, 2)
                    old_files = set(parsed["files"])
            except Exception:  # noqa: BLE001
                old_files = set()

    if not old_files and previous_manifest and isinstance(previous_manifest.get("files"), dict):
        prev_ver = str(previous_manifest.get("version_code") or "")
        if old_version and prev_ver == old_version:
            for rel in previous_manifest["files"]:
                try:
                    old_files.add(plan.safe_rel(rel))
                except ValueError:
                    continue

    return old_version, old_files


def _md5_file_cancellable(path: Path, cancel_event: threading.Event | None) -> str | None:
    h = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            block = fh.read(hashes.CHUNK)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _hashes_for(
    root: Path,
    rels: list[str],
    kind: str,
    cache: Path | None,
    *,
    cancel_event: threading.Event | None = None,
    on_progress=None,
) -> dict[str, str]:
    """批量计算目录下指定相对路径的校验值（利用本地 mtime+size 缓存提速，支持进度与取消）。"""
    if not rels:
        return {}
    unique = list(dict.fromkeys(rels))
    if kind == hashes.CRC64:
        if on_progress is not None:
            on_progress(0, 0, 0, 0)
        table: dict[str, int] = {}
        try:
            table = native.crc64_for(root, unique, cache)
        except native.NativeError as exc:
            print(f"  {exc}")
        out: dict[str, str] = {}
        total_f = len(unique)
        for idx, rel in enumerate(unique, 1):
            if cancel_event is not None and cancel_event.is_set():
                break
            if rel in table:
                out[rel] = str(table[rel])
            else:
                try:
                    out[rel] = hashes.digest(root / rel, kind)
                except OSError:
                    continue
            if on_progress is not None and (idx % 50 == 0 or idx == total_f):
                on_progress(idx, total_f, 0, 0)
        return out

    md5_cache = cache.with_name("md5.json") if cache is not None else None
    stored: dict[str, list] = {}
    if md5_cache is not None and md5_cache.exists():
        try:
            raw = json.loads(md5_cache.read_text("utf-8"))
            if isinstance(raw, dict):
                stored = raw
        except (OSError, ValueError):
            stored = {}

    root_key = os.path.normcase(str(root.resolve()))
    result: dict[str, str] = {}
    todo: list[tuple[str, str, int, int]] = []
    for rel in unique:
        if cancel_event is not None and cancel_event.is_set():
            return result
        key = f"{root_key}|{rel.lower()}"
        try:
            st = (root / rel).stat()
        except OSError:
            continue
        hit = stored.get(key)
        if hit and len(hit) == 3 and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            result[rel] = str(hit[2])
        else:
            todo.append((rel, key, st.st_size, st.st_mtime_ns))

    if not todo:
        if on_progress is not None:
            on_progress(len(unique), len(unique), 0, 0)
        return result

    total_files = len(todo)
    total_bytes = sum(sz for _, _, sz, _ in todo)
    done_files = 0
    done_bytes = 0
    lock = threading.Lock()
    last_emit = 0.0
    dirty = False

    def _emit(force: bool = False) -> None:
        nonlocal last_emit
        if on_progress is None:
            return
        now = time.monotonic()
        if not force and (now - last_emit) < 0.2:
            return
        last_emit = now
        on_progress(done_files, total_files, done_bytes, total_bytes)

    _emit(force=True)
    workers = min(8, os.cpu_count() or 4, len(todo))

    def _one(item: tuple[str, str, int, int]) -> None:
        nonlocal done_files, done_bytes, dirty
        if cancel_event is not None and cancel_event.is_set():
            return
        rel, key, size, mtime_ns = item
        digest: str | None = None
        try:
            digest = _md5_file_cancellable(root / rel, cancel_event)
        except OSError:
            digest = None
        with lock:
            if digest is not None:
                result[rel] = digest
                stored[key] = [size, mtime_ns, digest]
                dirty = True
            done_files += 1
            done_bytes += size
            _emit(force=(done_files == total_files))

    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(_one, todo))
    finally:
        if dirty and md5_cache is not None:
            try:
                md5_cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = md5_cache.with_suffix(".tmp")
                tmp.write_text(json.dumps(stored, separators=(",", ":")), "utf-8")
                os.replace(tmp, md5_cache)
            except OSError:
                pass
    return result


def _atomic_link(src: Path, dst: Path) -> bool:
    """将 dst 原地原子替换为指向 src 的硬链接；若已是同一文件返回 False。"""
    src_st = src.stat()
    if dst.exists():
        dst_st = dst.stat()
        if _same_inode(src_st, dst_st):
            return False
        tmp = dst.with_name(f".{dst.name}.azplink.{uuid.uuid4().hex[:8]}")
        os.link(src, tmp)
        try:
            hardlinks.replace_file(tmp, dst)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return True
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.link(src, dst)
    return True


def _validate_target_folder(target: Path, manifest: dict) -> None:
    if not target.is_dir():
        raise ValueError(f"目标客户端目录不存在：{target}")
    kind = hashes.kind_of(manifest)
    expected = yostar.FOLDER if kind == hashes.CRC64 else str(manifest.get("game_folder_name") or "")
    if expected and target.name != expected:
        raise ValueError(f"目录名应为 {expected}，当前是 {target.name}")


def run(
    target: Path,
    manifest: dict,
    *,
    index_csv: Path | None = None,
    share_dirs: list[Path] | None = None,
    previous_manifest: dict | None = None,
    workers: int = fetch.DEFAULT_WORKERS,
    max_bps: int = 0,
    dry: bool = False,
    clean_obsolete: bool = True,
    cache: Path | None = None,
    journal: Entry | None = None,
    cancel_event: threading.Event | None = None,
    on_progress=None,
    on_rate=None,
) -> dict:
    """检查并原地更新 target 到 manifest 对应的最新启动器版本。

    - 若提供了同卷的 share_dirs（其他已装区），新版本公共文件直接硬链接复用，
      且本区与同卷其他区内容一致但尚未共享的重复文件也会原地原子去重。
    - 严格只处理启动器清单内文件，绝不扫描或修改游戏内热更新文件。
    """
    target = target.resolve()
    _validate_target_folder(target, manifest)

    files = manifest.get("files") or {}
    for rel in files:
        plan.safe_rel(rel)
    kind = hashes.kind_of(manifest)
    new_version = str(manifest.get("version_code") or "")
    old_version, old_files = read_installed_state(target, kind, previous_manifest=previous_manifest)
    peers = _filter_share_dirs(target, share_dirs)

    def notify(phase: str, done_f: int, total_f: int, done_b: int, total_b: int, msg: str) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, done_f, total_f, done_b, total_b, msg)
            except Exception:  # noqa: BLE001
                pass

    ver_desc = f"{old_version or '未知'} → {new_version or '未知'}"
    print(f"目标 {target}（版本 {ver_desc}）")
    if peers:
        print(f"  同卷共享来源 {len(peers)} 个：" + "、".join(str(p) for p in peers))

    # 1. 仅按新启动器清单检查目标目录现有文件状态
    total_manifest_files = len(files)
    notify("核对本地文件", 0, total_manifest_files, 0, 0, "正在核对启动器清单文件…")
    need_update: list[str] = []
    blocked: list[str] = []
    same_size: list[str] = []
    dst_stats: dict[str, os.stat_result] = {}
    for idx, (rel, info) in enumerate(files.items(), 1):
        if cancel_event is not None and cancel_event.is_set():
            break
        dst = target / rel
        try:
            st = dst.stat()
        except FileNotFoundError:
            need_update.append(rel)
            if idx % 200 == 0 or idx == total_manifest_files:
                notify("核对本地文件", idx, total_manifest_files, 0, 0,
                       f"核对本地文件 {idx:,}/{total_manifest_files:,}")
            continue
        except OSError:
            blocked.append(rel)
            if idx % 200 == 0 or idx == total_manifest_files:
                notify("核对本地文件", idx, total_manifest_files, 0, 0,
                       f"核对本地文件 {idx:,}/{total_manifest_files:,}")
            continue
        if st.st_size != info["size"]:
            need_update.append(rel)
            if idx % 200 == 0 or idx == total_manifest_files:
                notify("核对本地文件", idx, total_manifest_files, 0, 0,
                       f"核对本地文件 {idx:,}/{total_manifest_files:,}")
            continue
        same_size.append(rel)
        dst_stats[rel] = st
        if idx % 200 == 0 or idx == total_manifest_files:
            notify("核对本地文件", idx, total_manifest_files, 0, 0,
                   f"核对本地文件 {idx:,}/{total_manifest_files:,}")

    up_to_date: list[str] = []
    if same_size and not (cancel_event is not None and cancel_event.is_set()):
        notify("校验文件内容", 0, 0, 0, 0, f"正在校验 {len(same_size):,} 个本地文件…")
        target_hashes = _hashes_for(
            target,
            same_size,
            kind,
            cache,
            cancel_event=cancel_event,
            on_progress=lambda df, tf, db, tb: notify(
                "校验文件内容",
                df,
                tf,
                db,
                tb,
                f"正在校验 {len(same_size):,} 个本地文件…" if tf <= 0 else f"已校验 {df:,}/{tf:,}",
            ),
        )
        for rel in same_size:
            expect = str(files[rel]["md5"])
            if target_hashes.get(rel) == expect:
                up_to_date.append(rel)
            else:
                need_update.append(rel)

    # 2. 从同卷其他已装区寻找可共享的硬链接来源（更新复用 + 重复副本去重）
    already_shared = 0
    to_link_update: list[tuple[str, Path, int]] = []
    to_dedup: list[tuple[str, Path, int]] = []
    to_download: list[str] = []

    if peers and not (cancel_event is not None and cancel_event.is_set()):
        notify("比对同卷共享", 0, 0, 0, 0, "正在检查同卷其他区可共享的硬链接…")
        # peer_candidates[peer_idx] = [(target_rel, peer_rel, is_dedup)]
        peer_cands: dict[int, list[tuple[str, str, bool]]] = {i: [] for i in range(len(peers))}

        def _collect_peer(rel: str, is_dedup: bool) -> bool:
            """若已与某同卷区共享同一 inode 返回 True，否则收集同大小候选待校验。"""
            info = files[rel]
            dst_st = dst_stats.get(rel) if is_dedup else None
            cands = _candidates_for_share(rel, manifest)
            for idx, peer in enumerate(peers):
                for peer_rel in cands:
                    cand_path = peer / peer_rel
                    try:
                        pst = cand_path.stat()
                    except OSError:
                        continue
                    if dst_st is not None and _same_inode(dst_st, pst):
                        return True
                    if pst.st_size == info["size"]:
                        peer_cands[idx].append((rel, peer_rel, is_dedup))
                        break
            return False

        for rel in up_to_date:
            if cancel_event is not None and cancel_event.is_set():
                break
            if _collect_peer(rel, is_dedup=True):
                already_shared += 1
        for rel in need_update:
            if cancel_event is not None and cancel_event.is_set():
                break
            _collect_peer(rel, is_dedup=False)

        matched_update: dict[str, Path] = {}
        matched_dedup: dict[str, Path] = {}
        for idx, peer in enumerate(peers):
            if cancel_event is not None and cancel_event.is_set():
                break
            items = [
                (t_rel, p_rel, is_dedup)
                for (t_rel, p_rel, is_dedup) in peer_cands[idx]
                if (t_rel not in matched_dedup if is_dedup else t_rel not in matched_update)
            ]
            if not items:
                continue
            p_hashes = _hashes_for(
                peer,
                [p_rel for _, p_rel, _ in items],
                kind,
                cache,
                cancel_event=cancel_event,
                on_progress=lambda df, tf, db, tb: notify(
                    "比对同卷共享",
                    df,
                    tf,
                    db,
                    tb,
                    "正在比对同卷共享文件…" if tf <= 0 else f"比对共享 {df:,}/{tf:,}",
                ),
            )
            for t_rel, p_rel, is_dedup in items:
                expect = str(files[t_rel]["md5"])
                if p_hashes.get(p_rel) == expect:
                    if is_dedup:
                        matched_dedup.setdefault(t_rel, peer / p_rel)
                    else:
                        matched_update.setdefault(t_rel, peer / p_rel)

        for rel in need_update:
            src = matched_update.get(rel)
            if src is not None:
                to_link_update.append((rel, src, files[rel]["size"]))
            else:
                to_download.append(rel)
        for rel in up_to_date:
            src = matched_dedup.get(rel)
            if src is not None:
                to_dedup.append((rel, src, files[rel]["size"]))
    else:
        to_download = list(need_update)

    # 3. 仅对比「旧启动器清单 − 新启动器清单」计算废弃基础包文件（绝不触碰热更新）
    obsolete_paths: list[tuple[str, int]] = []
    if clean_obsolete and old_files:
        for rel in sorted(old_files - set(files)):
            p = target / rel
            if not p.exists() or _is_reparse_point(p) or not p.is_file():
                continue
            try:
                obsolete_paths.append((rel, p.stat().st_size))
            except OSError:
                continue

    update_link_bytes = sum(sz for _, _, sz in to_link_update)
    dedup_bytes = sum(sz for _, _, sz in to_dedup)
    download_bytes = sum(files[r]["size"] for r in to_download)
    obsolete_bytes = sum(sz for _, sz in obsolete_paths)
    try:
        free_bytes = shutil.disk_usage(target).free
    except OSError:
        free_bytes = 0
    enough_space = (download_bytes == 0) or (free_bytes >= download_bytes)

    print(f"  清单 {len(files):,} 个文件，已最新 {len(up_to_date):,} 个（其中已共享硬链接 {already_shared:,} 个）")
    print(f"  硬链接更新 {len(to_link_update):,} 个 / {update_link_bytes / 2**30:.2f} GiB")
    if to_dedup:
        print(f"  硬链接去重 {len(to_dedup):,} 个 / 预计释放 {dedup_bytes / 2**30:.2f} GiB")
    print(f"  需下载更新 {len(to_download):,} 个 / {download_bytes / 2**30:.2f} GiB")
    if obsolete_paths:
        print(f"  旧版废弃包 {len(obsolete_paths):,} 个 / {obsolete_bytes / 2**30:.2f} GiB（仅限旧启动器清单内）")
    if blocked:
        print(f"  读不到 {len(blocked):,} 个（可能被占用或无权限），跳过不处理")
    if not enough_space:
        space_msg = (
            f"目标盘剩余空间不足：下载更新需要 {download_bytes / 2**30:.2f} GiB，"
            f"当前仅剩 {free_bytes / 2**30:.2f} GiB"
        )
        print(f"  [!] {space_msg}")

    result = {
        "old_version": old_version,
        "new_version": new_version,
        "up_to_date": len(up_to_date),
        "already_shared": already_shared,
        "linked_update": len(to_link_update) if dry else 0,
        "linked_dedup": len(to_dedup) if dry else 0,
        "dedup_freed_bytes": dedup_bytes if dry else 0,
        "downloaded": len(to_download) if dry else 0,
        "download_bytes": download_bytes,
        "free_bytes": free_bytes,
        "enough_space": enough_space,
        "obsolete_count": len(obsolete_paths),
        "obsolete_bytes": obsolete_bytes,
        "blocked": len(blocked),
        "failed": 0,
        "failed_items": [],
        "index_written": [],
        "dry": dry,
    }

    if cancel_event is not None and cancel_event.is_set():
        result["cancelled"] = True
        print("已取消游戏更新。")
        return result

    if dry:
        print("预览结束，未改动任何文件。")
        return result

    if not enough_space:
        raise RuntimeError(
            f"目标盘剩余空间不足：下载更新需要 {download_bytes / 2**30:.2f} GiB，"
            f"当前仅剩 {free_bytes / 2**30:.2f} GiB"
        )

    failed: list[tuple[str, str]] = []
    linked_update = 0
    linked_dedup = 0
    dedup_freed = 0

    try:
        # 4. 执行硬链接更新与同卷去重（原子替换，不备份大文件）
        link_jobs = [(rel, src, sz, False) for rel, src, sz in to_link_update] + [
            (rel, src, sz, True) for rel, src, sz in to_dedup
        ]
        total_link_bytes = update_link_bytes + dedup_bytes
        done_link_bytes = 0
        if link_jobs:
            notify("更新硬链接", 0, len(link_jobs), 0, total_link_bytes,
                   f"正在建立/替换 {len(link_jobs):,} 个硬链接…")
            for idx, (rel, src, sz, is_dedup) in enumerate(link_jobs, 1):
                if cancel_event is not None and cancel_event.is_set():
                    break
                dst = target / rel
                existed = dst.exists()
                try:
                    changed = _atomic_link(src, dst)
                    if is_dedup:
                        if changed:
                            linked_dedup += 1
                            dedup_freed += sz
                    else:
                        linked_update += 1
                        if not existed and journal is not None:
                            journal.add_created(dst, sz)
                except OSError as exc:
                    failed.append((rel, str(exc)))
                done_link_bytes += sz
                if idx % 20 == 0 or idx == len(link_jobs):
                    notify("更新硬链接", idx, len(link_jobs), done_link_bytes, total_link_bytes,
                           f"硬链接 {idx:,}/{len(link_jobs):,}")

        # 5. 下载剩余缺失或已过期的文件（.part 校验通过后 os.replace，不备份大文件）
        downloaded = 0
        dl_bytes_done = 0
        resumed_total = 0
        if to_download and not (cancel_event is not None and cancel_event.is_set()):
            best_cdn = ""
            cand_set: set[str] = set()
            cand_hosts = network.cdn_candidates(manifest)
            if len(cand_hosts) >= 2 and network.get_config().get("auto_cdn", True):
                sample_url = _url(manifest, files[to_download[0]])
                best_cdn, _ = network.select_fastest_cdn(manifest, sample_url=sample_url)
                cand_set = {h.lower() for h in cand_hosts}

            pool = fetch.Connections()
            limiter = fetch.RateLimiter(max_bps) if max_bps and max_bps > 0 else None

            def _download_batch(batch: list[str], n_workers: int) -> list[tuple[str, str]]:
                nonlocal downloaded, dl_bytes_done, resumed_total
                lock = threading.Lock()
                batch_failed: list[tuple[str, str]] = []
                inflight_bytes = 0
                last_emit = 0.0

                def _emit_locked(force: bool = False) -> tuple[int, int, int, int] | None:
                    nonlocal last_emit
                    now = time.monotonic()
                    if not force and (now - last_emit) < 0.2:
                        return None
                    last_emit = now
                    cur_b = min(dl_bytes_done + inflight_bytes, download_bytes)
                    net_b = max(dl_bytes_done + inflight_bytes - resumed_total, 0)
                    return downloaded, cur_b, net_b, max(download_bytes - cur_b, 0)

                def _one(rel: str) -> None:
                    nonlocal downloaded, dl_bytes_done, inflight_bytes, resumed_total
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    info = files[rel]
                    dest = target / rel
                    existed = dest.exists()
                    local_reported = 0
                    local_resumed = 0

                    def _on_chunk(delta: int) -> None:
                        nonlocal inflight_bytes, local_reported
                        if not delta:
                            return
                        snap = None
                        with lock:
                            local_reported = max(0, local_reported + delta)
                            inflight_bytes = max(0, inflight_bytes + delta)
                            if delta > 0:
                                snap = _emit_locked(force=False)
                        if snap is not None:
                            cur_dl, cur_b, net_b, rem_b = snap
                            notify("下载更新", cur_dl, len(to_download), cur_b, download_bytes,
                                   f"下载 {cur_dl:,}/{len(to_download):,}")
                            if on_rate is not None:
                                on_rate(net_b, download_bytes, rem_b)

                    def _on_resume(delta: int) -> None:
                        nonlocal resumed_total, local_resumed
                        if not delta:
                            return
                        with lock:
                            local_resumed = max(0, local_resumed + delta)
                            resumed_total = max(0, resumed_total + delta)

                    orig_url = _url(manifest, info)
                    dl_url = (
                        network.rewrite_url_host(orig_url, cand_set, best_cdn)
                        if best_cdn else orig_url
                    )
                    ok, msg = fetch.download_one(
                        pool, dl_url, dest,
                        info["size"], str(info["md5"]), kind,
                        journal=None,
                        cancel_event=cancel_event,
                        on_progress=_on_chunk,
                        on_resume=_on_resume,
                        limiter=limiter,
                        release_progress=False,
                    )
                    with lock:
                        if local_reported:
                            inflight_bytes = max(0, inflight_bytes - local_reported)
                        if ok:
                            downloaded += 1
                            dl_bytes_done += info["size"]
                            if msg == "skip":
                                resumed_total += info["size"]
                            if msg == "ok" and not existed and journal is not None:
                                journal.add_created(dest, info["size"])
                        else:
                            if local_resumed:
                                resumed_total = max(0, resumed_total - local_resumed)
                            batch_failed.append((rel, msg))
                        snap = _emit_locked(force=True)
                    if snap is not None:
                        cur_dl, cur_b, net_b, rem_b = snap
                        notify("下载更新", cur_dl, len(to_download), cur_b, download_bytes,
                               f"下载 {cur_dl:,}/{len(to_download):,}")
                        if on_rate is not None:
                            on_rate(net_b, download_bytes, rem_b)

                notify("下载更新", downloaded, len(to_download), dl_bytes_done, download_bytes,
                       f"开始下载 {len(batch):,} 个文件（并发 {n_workers}）")
                with ThreadPoolExecutor(max_workers=max(1, n_workers)) as executor:
                    list(executor.map(_one, batch))
                return batch_failed

            try:
                first_failed = _download_batch(to_download, max(1, workers))
                if first_failed and not (cancel_event is not None and cancel_event.is_set()):
                    retry_list = [rel for rel, _ in first_failed]
                    print(f"  重试 {len(retry_list)} 个下载失败文件")
                    second_failed = _download_batch(retry_list, max(1, min(4, workers // 2 or 1)))
                    failed.extend(second_failed)
                else:
                    failed.extend(first_failed)
            finally:
                if hasattr(pool, "close_all"):
                    pool.close_all()

        cancelled = bool(cancel_event is not None and cancel_event.is_set())

        # 6. 仅当全部更新无失败且未取消时，清理旧启动器清单的废弃文件并写入新启动器索引
        removed_obsolete = 0
        removed_obsolete_bytes = 0
        written: list[Path] = []
        if not failed and not cancelled and not blocked:
            if obsolete_paths:
                notify("清理废弃包", 0, len(obsolete_paths), 0, 0,
                       f"清理 {len(obsolete_paths):,} 个旧版启动器废弃文件…")
                for idx, (rel, sz) in enumerate(obsolete_paths, 1):
                    p = target / rel
                    try:
                        p.unlink(missing_ok=True)
                        removed_obsolete += 1
                        removed_obsolete_bytes += sz
                    except OSError:
                        continue
                    if idx % 20 == 0 or idx == len(obsolete_paths):
                        notify("清理废弃包", idx, len(obsolete_paths), 0, 0,
                               f"清理废弃包 {idx:,}/{len(obsolete_paths):,}")

            notify("更新启动器索引", 0, 0, 0, 0,
                   "正在写入启动器版本索引…")
            if kind == hashes.CRC64:
                for name in ("manifest.json", "game-launcher-config.json"):
                    if journal is not None:
                        journal.backup(target / name)
                written = yostar.finalize(target, manifest)
            elif index_csv is not None and index_csv.is_file():
                paths_from = None
                if not (target / "_index" / "paths").exists():
                    for peer in peers:
                        if (peer / "_index" / "paths").is_file():
                            paths_from = peer
                            break
                written = indexfile.write(
                    target_game_dir=target,
                    version_code=new_version,
                    version_name=manifest.get("version_name") or "1.0.0",
                    index_csv=index_csv,
                    paths_from=paths_from,
                    journal=journal,
                )
            for p in written:
                if journal is not None:
                    journal.add_created(p, p.stat().st_size)
                print(f"  写入索引 {p.name}")
    finally:
        if journal is not None and (journal.created or journal.backups):
            journal.save()

    result.update({
        "linked_update": linked_update,
        "linked_dedup": linked_dedup,
        "dedup_freed_bytes": dedup_freed,
        "downloaded": downloaded,
        "download_bytes": dl_bytes_done,
        "obsolete_count": removed_obsolete,
        "obsolete_bytes": removed_obsolete_bytes,
        "failed": len(failed),
        "failed_items": failed,
        "index_written": [str(p) for p in written],
    })
    print(
        f"  更新完成：硬链接更新 {linked_update:,}，硬链接去重 {linked_dedup:,}"
        f"（释放 {dedup_freed / 2**30:.2f} GiB），下载 {downloaded:,}，"
        f"清理废弃包 {removed_obsolete:,}，失败 {len(failed):,}"
    )
    for rel, msg in failed[:10]:
        print(f"    ! {rel}: {msg}")
    return result
