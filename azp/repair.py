"""按清单检查目标目录，只修有问题的文件。

修复有优先级：源区存在同内容的文件就重建硬链接（零下载），否则按清单里的地址重下那一个。
动其余正常文件，也不碰源区。
"""

from __future__ import annotations

import os
import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import fetch, hardlinks, hashes, native, network, plan
from .journal import Entry


def _url(manifest: dict, info: dict) -> str:
    raw = info.get("url") or ""
    if raw.startswith("http"):
        return raw
    host = manifest.get("cdn_host") or ""
    return f"{host}/{raw.lstrip('/')}"


def scan(target: Path, manifest: dict, sample: int = 0, full: bool = False,
         cache: Path | None = None,
         cancel_event: threading.Event | None = None,
         on_progress=None) -> dict:
    """返回出问题的路径：缺失、大小不符、校验值不符（抽样或全量）。"""
    files = manifest.get("files") or {}
    # repair 直接读 manifest.json，不经过 plan.build，必须自己再挡一次越界路径：
    # 否则一条 `../../x` 就会让后面的 unlink / os.link / 下载写到目标目录之外
    for path in files:
        plan.safe_rel(path)
    items = list(files.items())
    kind = hashes.kind_of(manifest)
    if full:
        check_scope = dict(items)
    elif sample:
        check_scope = dict(random.sample(items, min(sample, len(items))))
    else:
        check_scope = {}

    def _notify(phase: str, done_f: int, total_f: int, done_b: int, total_b: int, msg: str) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, done_f, total_f, done_b, total_b, msg)
            except Exception:  # noqa: BLE001
                pass

    missing: list[str] = []
    wrong: list[str] = []
    bad: list[str] = []
    blocked: list[str] = []
    need_hash: list[tuple[str, dict]] = []
    total_items = len(items)
    if total_items:
        _notify("校验目录", 0, total_items, 0, 0, f"扫描文件 0/{total_items:,}")
    for idx, (path, info) in enumerate(items, 1):
        if cancel_event is not None and cancel_event.is_set():
            return {"missing": missing, "wrong": wrong, "bad": bad, "blocked": blocked,
                    "checked": 0, "cancelled": True}
        file_path = target / path
        try:
            stat = file_path.stat()
        except FileNotFoundError:
            missing.append(path)
            if idx % 200 == 0 or idx == total_items:
                _notify("校验目录", idx, total_items, 0, 0, f"扫描文件 {idx:,}/{total_items:,}")
            continue
        except OSError:
            # 被占用/没权限，不能当成缺失去重建，否则会误删好文件
            blocked.append(path)
            if idx % 200 == 0 or idx == total_items:
                _notify("校验目录", idx, total_items, 0, 0, f"扫描文件 {idx:,}/{total_items:,}")
            continue
        if stat.st_size != info["size"]:
            wrong.append(path)
            if idx % 200 == 0 or idx == total_items:
                _notify("校验目录", idx, total_items, 0, 0, f"扫描文件 {idx:,}/{total_items:,}")
            continue
        if path in check_scope:
            need_hash.append((path, info))
        if idx % 200 == 0 or idx == total_items:
            _notify("校验目录", idx, total_items, 0, 0, f"扫描文件 {idx:,}/{total_items:,}")

    if need_hash:
        total_hash = len(need_hash)
        total_hash_bytes = sum(int(info.get("size") or 0) for _, info in need_hash)
        # 日服的 CRC64 交给 7za 批量算，Python 逐字节跑 78 GiB 要几十分钟
        table: dict[str, int] = {}
        if kind == hashes.CRC64:
            _notify("校验文件内容", 0, 0, 0, 0, f"正在用 7-Zip 校验 {total_hash:,} 个文件…")
            try:
                table = native.crc64_for(target, [p for p, _ in need_hash], cache)
            except native.NativeError as exc:
                print(f"  {exc}")
            done_h = 0
            done_hb = 0
            for path, info in need_hash:
                if cancel_event is not None and cancel_event.is_set():
                    return {"missing": missing, "wrong": wrong, "bad": bad, "blocked": blocked,
                            "checked": done_h, "cancelled": True}
                if table and path in table:
                    want = int(info["md5"]) if str(info["md5"]).isdigit() else -1
                    if table[path] != want:
                        bad.append(path)
                elif hashes.digest(target / path, kind) != info["md5"]:
                    # 7za 没算到的路径也走到这里：逐个补算，不能把「没核对」当成「文件坏了」
                    bad.append(path)
                done_h += 1
                done_hb += int(info.get("size") or 0)
                if done_h % 20 == 0 or done_h == total_hash:
                    _notify("校验文件内容", done_h, total_hash, done_hb, total_hash_bytes,
                            f"校验哈希 {done_h:,}/{total_hash:,}")
        else:
            _notify("校验文件内容", 0, total_hash, 0, total_hash_bytes, f"校验哈希 0/{total_hash:,}")
            hash_lock = threading.Lock()
            done_h = 0
            done_hb = 0
            last_emit = 0.0

            def _check_one(item: tuple[str, dict]) -> str | None:
                nonlocal done_h, done_hb, last_emit
                if cancel_event is not None and cancel_event.is_set():
                    return None
                path, info = item
                failed_path = None if hashes.digest(target / path, kind) == info["md5"] else path
                snap = None
                with hash_lock:
                    done_h += 1
                    done_hb += int(info.get("size") or 0)
                    now = time.monotonic()
                    if done_h == total_hash or (now - last_emit) >= 0.2:
                        last_emit = now
                        snap = (done_h, done_hb)
                if snap is not None:
                    _notify("校验文件内容", snap[0], total_hash, snap[1], total_hash_bytes,
                            f"校验哈希 {snap[0]:,}/{total_hash:,}")
                return failed_path

            if len(need_hash) > 1:
                max_workers = min(8, os.cpu_count() or 4, len(need_hash))
                with ThreadPoolExecutor(max_workers=max(1, max_workers)) as executor:
                    for failed_path in executor.map(_check_one, need_hash):
                        if failed_path is not None:
                            bad.append(failed_path)
            else:
                failed_path = _check_one(need_hash[0])
                if failed_path is not None:
                    bad.append(failed_path)
            if cancel_event is not None and cancel_event.is_set():
                return {"missing": missing, "wrong": wrong, "bad": bad, "blocked": blocked,
                        "checked": done_h, "cancelled": True}
    return {"missing": missing, "wrong": wrong, "bad": bad, "blocked": blocked,
            "checked": len(check_scope)}


def _base_path(base: Path, path: str, map_path) -> Path | None:
    """源区的目录名可能和这个区不一样，按清单映射找。"""
    for candidate in (path, map_path(path)):
        file_path = base / candidate
        if file_path.exists():
            return file_path
    return None


def _base_has(base: Path | None, path: str, info: dict, kind: str, map_path) -> bool:
    if base is None:
        return False
    file_path = _base_path(base, path, map_path)
    if file_path is None:
        return False
    try:
        if file_path.stat().st_size != info["size"]:
            return False
        if kind == hashes.CRC64:
            got = native.crc64_file(file_path)
            return got is not None and str(got) == str(info["md5"])
        return hashes.digest(file_path, kind) == info["md5"]
    except OSError:
        return False


def _partition_broken(
    broken: list[str],
    base: Path | None,
    files: dict,
    kind: str,
    map_path,
    cache: Path | None,
    workers: int,
    cancel_event: threading.Event | None = None,
) -> tuple[list[tuple[str, Path]], list[str]]:
    if base is None or not broken:
        return [], list(broken)
    candidates: list[tuple[str, Path, str, dict]] = []
    no_cand: set[str] = set()
    for path in broken:
        if cancel_event is not None and cancel_event.is_set():
            return [], list(broken)
        info = files[path]
        file_path = _base_path(base, path, map_path)
        if file_path is None:
            no_cand.add(path)
            continue
        try:
            if file_path.stat().st_size != info["size"]:
                no_cand.add(path)
                continue
            rel = file_path.relative_to(base).as_posix()
        except (OSError, ValueError):
            no_cand.add(path)
            continue
        candidates.append((path, file_path, rel, info))

    matched: dict[str, Path] = {}
    if candidates and not (cancel_event is not None and cancel_event.is_set()):
        if kind == hashes.CRC64:
            table: dict[str, int] = {}
            try:
                table = native.crc64_for(base, [rel for _, _, rel, _ in candidates], cache)
            except native.NativeError:
                table = {}
            for path, file_path, rel, info in candidates:
                if cancel_event is not None and cancel_event.is_set():
                    break
                got = table.get(rel)
                if got is not None:
                    if str(got) == str(info["md5"]):
                        matched[path] = file_path
                else:
                    try:
                        if hashes.digest(file_path, kind) == str(info["md5"]):
                            matched[path] = file_path
                    except OSError:
                        pass
        else:
            def _verify_cand(item: tuple[str, Path, str, dict]) -> tuple[str, Path] | None:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                path, file_path, _rel, info = item
                try:
                    if hashes.digest(file_path, kind) == info["md5"]:
                        return path, file_path
                except OSError:
                    return None
                return None

            max_workers = min(8, max(1, workers), len(candidates))
            if max_workers > 1:
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    for hit in executor.map(_verify_cand, candidates):
                        if hit is not None:
                            matched[hit[0]] = hit[1]
            else:
                for item in candidates:
                    hit = _verify_cand(item)
                    if hit is not None:
                        matched[hit[0]] = hit[1]

    to_link: list[tuple[str, Path]] = []
    to_fetch: list[str] = []
    for path in broken:
        if path in matched:
            to_link.append((path, matched[path]))
        else:
            to_fetch.append(path)
    return to_link, to_fetch


def run(target: Path, manifest: dict, base: Path | None = None, workers: int = 16,
        sample: int = 20, full: bool = False, dry: bool = False,
        cache: Path | None = None, journal: Entry | None = None,
        max_bps: int = 0, cancel_event: threading.Event | None = None,
        on_progress=None, on_rate=None) -> dict:
    files = manifest.get("files") or {}
    kind = hashes.kind_of(manifest)
    map_path, _prefixes = plan.path_mapper(manifest)

    def _notify(phase: str, done_f: int, total_f: int, done_b: int, total_b: int, msg: str) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, done_f, total_f, done_b, total_b, msg)
            except Exception:  # noqa: BLE001
                pass

    found = scan(
        target, manifest, sample=sample, full=full, cache=cache,
        cancel_event=cancel_event, on_progress=on_progress,
    )
    if found.get("cancelled"):
        return {"linked": 0, "downloaded": 0, "failed": [], "bytes": 0, "cancelled": True}
    broken = found["missing"] + found["wrong"] + found["bad"]
    print(f"  清单 {len(files):,} 个文件")
    print(f"  缺失 {len(found['missing']):,} 个，大小不符 {len(found['wrong']):,} 个，"
          f"{hashes.label(kind)} 不符 {len(found['bad']):,} 个（核对 {found['checked']:,} 个）")
    for label, paths in (("缺失", found["missing"]), ("大小不符", found["wrong"]),
                         (f"{hashes.label(kind)} 不符", found["bad"])):
        for path in paths[:3]:
            print(f"    {label} {path}")
        if len(paths) > 3:
            print(f"    …共 {len(paths)} 个{label}")
    if found["blocked"]:
        print(f"  读不到 {len(found['blocked']):,} 个（占用或没权限），跳过不修")
        for path in found["blocked"][:3]:
            print(f"    读不到 {path}")
    if not broken:
        print("  没有需要修的")
        return {"linked": 0, "downloaded": 0, "failed": [], "bytes": 0}

    to_link, to_fetch = _partition_broken(
        broken, base, files, kind, map_path, cache, workers, cancel_event=cancel_event
    )
    if cancel_event is not None and cancel_event.is_set():
        return {"linked": 0, "downloaded": 0, "failed": [], "bytes": 0, "cancelled": True}
    link_bytes_total = sum(files[p]["size"] for p, _ in to_link)
    need = sum(files[p]["size"] for p in to_fetch)
    print(f"  可重建硬链接 {len(to_link):,} 个{'' if base else '（没给 --base，全部走下载）'}")
    print(f"  需要下载 {len(to_fetch):,} 个 / {need / 2**30:.2f} GiB")

    if dry:
        print("试运行结束，未改动任何文件。")
        return {"linked": 0, "downloaded": 0, "failed": [], "bytes": need}

    linked = 0
    done_link_bytes = 0
    link_failed: list[tuple[str, str]] = []
    link_save_every = max(100, len(to_link) // 10) if to_link else 100
    pool = fetch.Connections()
    try:
        if to_link:
            _notify("重建硬链接", 0, len(to_link), 0, link_bytes_total,
                    f"重建硬链接 0/{len(to_link):,}")
        for idx, (path, src) in enumerate(to_link, 1):
            if cancel_event is not None and cancel_event.is_set():
                break
            dst = target / path
            sz = files[path]["size"]
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if journal is not None:
                    journal.backup(dst)
                if dst.exists():
                    tmp = dst.with_name(f".{dst.name}.azprepair.{uuid.uuid4().hex[:8]}")
                    os.link(src, tmp)
                    try:
                        hardlinks.replace_file(tmp, dst)
                    except Exception:
                        try:
                            tmp.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise
                else:
                    os.link(src, dst)
                linked += 1
                if journal is not None:
                    journal.add_created(dst, sz)
                    if idx % link_save_every == 0:
                        journal.save()
            except OSError as exc:
                link_failed.append((path, str(exc)))
            done_link_bytes += sz
            if idx % 20 == 0 or idx == len(to_link):
                _notify("重建硬链接", idx, len(to_link), done_link_bytes, link_bytes_total,
                        f"重建硬链接 {idx:,}/{len(to_link):,}")

        limiter = fetch.RateLimiter(max_bps) if max_bps and max_bps > 0 else None
        done = 0
        dl_done_bytes = 0
        inflight_bytes = 0
        resumed_total = 0
        last_emit = 0.0
        counter = threading.Lock()
        failed: list[tuple[str, str]] = list(link_failed)
        fetch_save_every = max(100, len(to_fetch) // 10) if to_fetch else 100

        def one(path: str) -> None:
            nonlocal done, dl_done_bytes, inflight_bytes, resumed_total, last_emit
            if cancel_event is not None and cancel_event.is_set():
                return
            info = files[path]
            dest = target / path
            local_reported = 0
            local_resumed = 0

            def _on_chunk(delta: int) -> None:
                nonlocal inflight_bytes, last_emit, local_reported
                if not delta:
                    return
                snap = None
                with counter:
                    local_reported = max(0, local_reported + delta)
                    inflight_bytes = max(0, inflight_bytes + delta)
                    now = time.monotonic()
                    if delta > 0 and (now - last_emit) >= 0.2:
                        last_emit = now
                        cur_b = min(dl_done_bytes + inflight_bytes, need)
                        net_b = max(dl_done_bytes + inflight_bytes - resumed_total, 0)
                        snap = (done, cur_b, net_b, max(need - cur_b, 0))
                if snap is not None:
                    _notify("下载修复", snap[0], len(to_fetch), snap[1], need,
                            f"下载 {snap[0]:,}/{len(to_fetch):,}")
                    if on_rate is not None:
                        on_rate(snap[2], need, snap[3])

            def _on_resume(delta: int) -> None:
                nonlocal resumed_total, local_resumed
                if not delta:
                    return
                with counter:
                    local_resumed = max(0, local_resumed + delta)
                    resumed_total = max(0, resumed_total + delta)

            orig_url = _url(manifest, info)
            dl_url = (
                network.rewrite_url_host(orig_url, cand_set, best_cdn)
                if best_cdn else orig_url
            )
            ok, msg = fetch.download_one(
                pool, dl_url, dest,
                info["size"], info["md5"], kind, journal=journal,
                cancel_event=cancel_event, on_progress=_on_chunk,
                on_resume=_on_resume,
                limiter=limiter, release_progress=False,
            )
            hit_save = False
            if ok and msg == "ok" and journal is not None:
                journal.add_created(dest, info["size"])
            with counter:  # done += 1 不是原子操作，多线程下会丢计数
                if local_reported:
                    inflight_bytes = max(0, inflight_bytes - local_reported)
                done += 1
                if ok:
                    dl_done_bytes += info["size"]
                    if msg == "skip":
                        resumed_total += info["size"]
                else:
                    if local_resumed:
                        resumed_total = max(0, resumed_total - local_resumed)
                current = done
                if not ok:
                    failed.append((path, msg))
                elif journal is not None and current % fetch_save_every == 0:
                    hit_save = True
                last_emit = time.monotonic()
                cur_b = min(dl_done_bytes + inflight_bytes, need)
                net_b = max(dl_done_bytes + inflight_bytes - resumed_total, 0)
                snap = (current, cur_b, net_b, max(need - cur_b, 0))
            _notify("下载修复", snap[0], len(to_fetch), snap[1], need,
                    f"下载 {snap[0]:,}/{len(to_fetch):,}")
            if on_rate is not None:
                on_rate(snap[2], need, snap[3])
            if hit_save and journal is not None:
                journal.save()
            if ok and (current % 20 == 0 or current == len(to_fetch)):
                print(f"  下载 {current}/{len(to_fetch)}", flush=True)

        best_cdn = ""
        cand_set: set[str] = set()
        if to_fetch and not (cancel_event is not None and cancel_event.is_set()):
            cand_hosts = network.cdn_candidates(manifest)
            if len(cand_hosts) >= 2 and network.get_config().get("auto_cdn", True):
                best_cdn, _ = network.select_fastest_cdn(manifest, sample_url=_url(manifest, files[to_fetch[0]]))
                cand_set = {h.lower() for h in cand_hosts}
            _notify("下载修复", 0, len(to_fetch), 0, need,
                    f"开始下载 {len(to_fetch):,} 个文件")
            with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
                list(executor.map(one, to_fetch))
    finally:
        if hasattr(pool, "close_all"):
            pool.close_all()
        if journal is not None and (journal.created or journal.backups):
            journal.save()

    fetch_set = set(to_fetch)
    downloaded = len(to_fetch) - len([f for f in failed if f[0] in fetch_set])
    print(f"  完成：重建链接 {linked:,} 个，下载 {downloaded:,} 个 / {need / 2**30:.2f} GiB，"
          f"失败 {len(failed)} 个")
    for path, msg in failed[:10]:
        print(f"    ! {path}: {msg}")
    return {"linked": linked, "downloaded": downloaded, "failed": failed, "bytes": need}
