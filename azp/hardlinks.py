"""硬链接体检、多端去重与安全解绑（复制为独立副本）。

- audit：只读遍历已安装的客户端目录，按文件索引去重，计算逻辑占用、物理占用与实际节省空间。
- dedupe：纯本地比对同盘多个已安装客户端的启动器清单内文件，将内容完全一致的重复副本
  原地原子替换为硬链接以释放空间（不联网、不下载、不触碰游戏内热更新文件）。
- detach：把指定目录中 st_nlink > 1 的共享文件原子复制为独立副本（先检查目标卷剩余空间），
  源区文件保持只读不被修改，适合在用官方启动器大版本更新前主动解绑。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import hashes, manifest as manifest_mod, plan, preflight, yostar


def _is_reparse_point(path: Path) -> bool:
    try:
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        return stat.S_ISLNK(st.st_mode) or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return False


@dataclass
class AuditDirStat:
    path: str
    total_files: int = 0
    linked_files: int = 0
    logical_bytes: int = 0
    shared_bytes: int = 0

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "total_files": self.total_files,
            "linked_files": self.linked_files,
            "logical_bytes": self.logical_bytes,
            "shared_bytes": self.shared_bytes,
        }


@dataclass
class AuditResult:
    dirs: list[AuditDirStat] = field(default_factory=list)
    total_files: int = 0
    linked_files: int = 0
    logical_bytes: int = 0
    physical_bytes: int = 0

    @property
    def saved_bytes(self) -> int:
        return max(0, self.logical_bytes - self.physical_bytes)

    def to_dict(self) -> dict:
        return {
            "dirs": [d.to_dict() for d in self.dirs],
            "total_files": self.total_files,
            "linked_files": self.linked_files,
            "logical_bytes": self.logical_bytes,
            "physical_bytes": self.physical_bytes,
            "saved_bytes": self.saved_bytes,
        }


@dataclass
class DetachResult:
    target: str
    linked_files: int = 0
    need_bytes: int = 0
    free_bytes: int = 0
    enough_space: bool = True
    detached_files: int = 0
    detached_bytes: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    dry: bool = False
    cancelled: bool = False

    def to_dict(self) -> dict:
        return {
            "target": self.target,
            "linked_files": self.linked_files,
            "need_bytes": self.need_bytes,
            "free_bytes": self.free_bytes,
            "enough_space": self.enough_space,
            "detached_files": self.detached_files,
            "detached_bytes": self.detached_bytes,
            "failed": len(self.failed),
            "failed_items": [[p, msg] for p, msg in self.failed[:20]],
            "dry": self.dry,
            "cancelled": self.cancelled,
        }


def _dedupe_non_overlapping_roots(roots: list[Path | str]) -> list[Path]:
    """去重并折叠互相包含的目录，保证结果与传入顺序无关且不会虚增节省空间。"""
    resolved: list[Path] = []
    for raw in roots:
        try:
            cand = Path(raw).resolve()
        except OSError:
            continue
        if cand.is_dir():
            resolved.append(cand)
    # 按路径层级从浅到深排序，父目录优先保留，子目录自动跳过
    resolved.sort(key=lambda p: (len(p.parts), str(p).lower()))
    selected: list[Path] = []
    for cand in resolved:
        if cand in selected or any(parent in cand.parents for parent in selected):
            continue
        selected.append(cand)
    return selected


def audit(
    roots: list[Path | str],
    *,
    cancel_event: threading.Event | None = None,
) -> AuditResult:
    """只读统计多个客户端目录的硬链接共享与磁盘节省情况。"""
    result = AuditResult()
    seen_inodes: set[tuple] = set()
    clean_roots = _dedupe_non_overlapping_roots(roots)

    for root in clean_roots:
        if cancel_event is not None and cancel_event.is_set():
            break
        dstat = AuditDirStat(path=str(root))
        for dirpath, dirs, names in os.walk(root):
            if cancel_event is not None and cancel_event.is_set():
                break
            dirs[:] = [d for d in dirs if not _is_reparse_point(Path(dirpath) / d)]
            base = Path(dirpath)
            for name in names:
                fp = base / name
                if _is_reparse_point(fp):
                    continue
                try:
                    st = fp.stat()
                except OSError:
                    continue
                size = st.st_size
                dstat.total_files += 1
                dstat.logical_bytes += size
                result.total_files += 1
                result.logical_bytes += size
                if st.st_nlink > 1:
                    dstat.linked_files += 1
                    dstat.shared_bytes += size
                    result.linked_files += 1

                if st.st_ino:
                    key: tuple = (st.st_dev, st.st_ino)
                else:
                    key = ("path", str(fp))
                if key not in seen_inodes:
                    seen_inodes.add(key)
                    result.physical_bytes += size
        result.dirs.append(dstat)
    return result


def _safe_unlink_temp(tmp: Path) -> None:
    try:
        if tmp.exists():
            try:
                tmp.chmod(0o666)
            except OSError:
                pass
            tmp.unlink(missing_ok=True)
    except OSError:
        pass


def _replace_preserving_shared_inode(tmp: Path, path: Path, orig_mode: int) -> None:
    """替换只读目标硬链接时，确保共享原 inode 的权限/属性在成功与失败时均被完整还原。"""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class _FILE_BASIC_INFO(ctypes.Structure):
            _fields_ = [
                ("CreationTime", wintypes.LARGE_INTEGER),
                ("LastAccessTime", wintypes.LARGE_INTEGER),
                ("LastWriteTime", wintypes.LARGE_INTEGER),
                ("ChangeTime", wintypes.LARGE_INTEGER),
                ("FileAttributes", wintypes.DWORD),
            ]

        FILE_READ_ATTRIBUTES = 0x0080
        FILE_WRITE_ATTRIBUTES = 0x0100
        FILE_SHARE_ALL = 0x00000007
        OPEN_EXISTING = 3
        FILE_BASIC_INFO_CLASS = 0
        FILE_ATTRIBUTE_READONLY = 0x0001
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        kernel32 = ctypes.windll.kernel32

        def _is_invalid_handle(h: object) -> bool:
            return h in (None, 0, -1, INVALID_HANDLE_VALUE)

        handle = kernel32.CreateFileW(
            str(path),
            FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if _is_invalid_handle(handle):
            # 无法持有原 inode 句柄，绝不盲改共享 inode 权限
            raise PermissionError(f"无法替换只读共享文件：{path}")

        orig_info = _FILE_BASIC_INFO()
        orig_ref = path.with_name(f".{path.name}.azporig.{uuid.uuid4().hex[:8]}")
        cleared_readonly = False
        created_ref = False
        primary_err: BaseException | None = None
        restore_err: OSError | None = None

        try:
            got_info = bool(kernel32.GetFileInformationByHandleEx(
                handle, FILE_BASIC_INFO_CLASS, ctypes.byref(orig_info), ctypes.sizeof(orig_info),
            ))
            if not got_info:
                raise PermissionError(f"无法读取原文件属性：{path}")

            writable_attrs = (orig_info.FileAttributes & ~FILE_ATTRIBUTE_READONLY) or 0x0080
            writable_info = _FILE_BASIC_INFO(
                CreationTime=0,
                LastAccessTime=0,
                LastWriteTime=0,
                ChangeTime=0,
                FileAttributes=writable_attrs,
            )
            if not kernel32.SetFileInformationByHandle(
                handle, FILE_BASIC_INFO_CLASS, ctypes.byref(writable_info), ctypes.sizeof(writable_info),
            ):
                raise PermissionError(f"无法临时解除只读属性：{path}")
            cleared_readonly = True

            # 为原共享 inode 建立临时硬链接锚点，确保目标路径全程不出现空窗且替换前可先关闭目标句柄
            os.link(path, orig_ref)
            created_ref = True

            kernel32.CloseHandle(handle)
            handle = INVALID_HANDLE_VALUE

            os.replace(tmp, path)
        except BaseException as exc:
            primary_err = exc
            raise
        finally:
            restore_info = _FILE_BASIC_INFO(
                CreationTime=0,
                LastAccessTime=0,
                LastWriteTime=0,
                ChangeTime=0,
                FileAttributes=orig_info.FileAttributes,
            )
            if not _is_invalid_handle(handle):
                try:
                    if created_ref:
                        try:
                            orig_ref.unlink()
                            created_ref = False
                        except OSError as exc:
                            restore_err = exc
                    if cleared_readonly:
                        if not kernel32.SetFileInformationByHandle(
                            handle, FILE_BASIC_INFO_CLASS, ctypes.byref(restore_info), ctypes.sizeof(restore_info),
                        ):
                            if restore_err is None:
                                restore_err = PermissionError(f"无法恢复原共享文件只读属性：{path}")
                finally:
                    kernel32.CloseHandle(handle)
            elif cleared_readonly and created_ref:
                h_restore = kernel32.CreateFileW(
                    str(orig_ref),
                    FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES,
                    FILE_SHARE_ALL,
                    None,
                    OPEN_EXISTING,
                    0,
                    None,
                )
                if _is_invalid_handle(h_restore):
                    restore_err = PermissionError(f"无法打开原共享文件以恢复只读属性：{path}")
                else:
                    try:
                        try:
                            orig_ref.unlink()
                            created_ref = False
                        except OSError as exc:
                            restore_err = exc
                        if not kernel32.SetFileInformationByHandle(
                            h_restore, FILE_BASIC_INFO_CLASS, ctypes.byref(restore_info), ctypes.sizeof(restore_info),
                        ):
                            if restore_err is None:
                                restore_err = PermissionError(f"无法恢复原共享文件只读属性：{path}")
                    finally:
                        kernel32.CloseHandle(h_restore)

            if created_ref:
                try:
                    orig_ref.unlink(missing_ok=True)
                except OSError as exc:
                    if restore_err is None:
                        restore_err = exc

            if primary_err is None and restore_err is not None:
                raise restore_err
        return

    # POSIX：用已打开的 fd 锚定原共享 inode，替换后按原权限恢复原 inode
    orig_fd = os.open(path, os.O_RDONLY)
    primary_err_posix: BaseException | None = None
    restore_err_posix: OSError | None = None
    changed_mode = False
    try:
        os.fchmod(orig_fd, orig_mode | stat.S_IWUSR)
        changed_mode = True
        os.replace(tmp, path)
    except BaseException as exc:
        primary_err_posix = exc
        raise
    finally:
        try:
            if changed_mode:
                try:
                    os.fchmod(orig_fd, orig_mode)
                except OSError as exc:
                    restore_err_posix = exc
        finally:
            os.close(orig_fd)
        if primary_err_posix is None and restore_err_posix is not None:
            raise restore_err_posix


def replace_file(tmp: Path, path: Path) -> None:
    """用 tmp 原子替换 path；遇到只读目标时按是否共享硬链接采取安全替换策略。"""
    try:
        os.replace(tmp, path)
        return
    except PermissionError:
        try:
            st = path.stat()
        except OSError:
            raise
        orig_mode = stat.S_IMODE(st.st_mode)
        if orig_mode & stat.S_IWUSR:
            raise
        if st.st_nlink > 1:
            _replace_preserving_shared_inode(tmp, path, orig_mode)
        else:
            path.chmod(orig_mode | stat.S_IWUSR)
            os.replace(tmp, path)


def _copy_file_cancellable(
    src: Path,
    dst: Path,
    *,
    cancel_event: threading.Event | None = None,
    on_chunk=None,
) -> bool:
    """分块复制文件并在大文件复制期间响应取消与字节进度；返回 False 表示已取消。"""
    chunk_size = 1 << 20
    with src.open("rb") as fin, dst.open("wb") as fout:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return False
            buf = fin.read(chunk_size)
            if not buf:
                break
            fout.write(buf)
            if on_chunk is not None:
                on_chunk(len(buf))
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass
    return True


def _atomic_detach_file(
    path: Path,
    *,
    cancel_event: threading.Event | None = None,
    on_chunk=None,
) -> bool:
    """把单个硬链接文件原地原子复制为独立副本；若已独立或已取消则返回 False。"""
    st = path.stat()
    if st.st_nlink <= 1:
        return False
    orig_mode = stat.S_IMODE(st.st_mode)
    tmp = path.with_name(f".{path.name}.azpdetach.{uuid.uuid4().hex[:8]}")
    try:
        if on_chunk is not None or (cancel_event is not None and st.st_size >= (4 << 20)):
            ok = _copy_file_cancellable(path, tmp, cancel_event=cancel_event, on_chunk=on_chunk)
            if not ok:
                _safe_unlink_temp(tmp)
                return False
        else:
            shutil.copy2(path, tmp)
        try:
            os.replace(tmp, path)
        except PermissionError:
            if orig_mode & stat.S_IWUSR:
                raise
            _replace_preserving_shared_inode(tmp, path, orig_mode)
    except Exception:
        _safe_unlink_temp(tmp)
        raise
    return True


def detach(
    target: Path | str,
    *,
    dry: bool = False,
    cancel_event: threading.Event | None = None,
    on_progress=None,
) -> DetachResult:
    """将 target 目录下的所有硬链接文件安全解除为独立副本（先检查可用空间）。"""
    root = Path(target).resolve()
    if not root.is_dir():
        raise ValueError(f"目标目录不存在：{root}")
    if root.parent == root:
        raise ValueError(f"不能对盘符根执行解除硬链接：{root}")

    if not dry:
        running = preflight.running_games()
        if running:
            raise RuntimeError(
                f"检测到游戏或启动器正在运行（{'、'.join(running)}），请先完全退出后再解除硬链接"
            )

    linked_entries: list[tuple[Path, int]] = []
    scan_errors: list[tuple[str, str]] = []
    walk_cancelled = False

    def _on_walk_error(exc: OSError) -> None:
        raw_path = getattr(exc, "filename", None) or str(root)
        try:
            rel = Path(raw_path).resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            rel = str(raw_path)
        scan_errors.append((rel, str(exc)))

    if cancel_event is not None and cancel_event.is_set():
        walk_cancelled = True
    else:
        for dirpath, dirs, names in os.walk(root, onerror=_on_walk_error):
            if cancel_event is not None and cancel_event.is_set():
                walk_cancelled = True
                break
            dirs[:] = [d for d in dirs if not _is_reparse_point(Path(dirpath) / d)]
            base = Path(dirpath)
            for name in names:
                if cancel_event is not None and cancel_event.is_set():
                    walk_cancelled = True
                    break
                fp = base / name
                if _is_reparse_point(fp):
                    continue
                try:
                    st = fp.stat()
                except OSError as exc:
                    rel = fp.relative_to(root).as_posix()
                    scan_errors.append((rel, str(exc)))
                    continue
                if st.st_nlink > 1:
                    linked_entries.append((fp, st.st_size))
            if walk_cancelled:
                break

    if walk_cancelled:
        res = DetachResult(
            target=str(root),
            failed=list(scan_errors),
            dry=dry,
            cancelled=True,
        )
        print("已取消解除硬链接扫描。")
        return res

    need_bytes = sum(sz for _, sz in linked_entries)
    free_bytes = shutil.disk_usage(root).free
    enough_space = free_bytes >= need_bytes

    res = DetachResult(
        target=str(root),
        linked_files=len(linked_entries),
        need_bytes=need_bytes,
        free_bytes=free_bytes,
        enough_space=enough_space,
        failed=list(scan_errors),
        dry=dry,
    )

    print(
        f"目标 {root}：发现 {res.linked_files:,} 个硬链接文件，"
        f"解绑需新增占用 {need_bytes / 2**30:.2f} GiB（当前可用 {free_bytes / 2**30:.2f} GiB）"
    )
    if scan_errors:
        print(f"  [!] 扫描时有 {len(scan_errors):,} 个目录或文件无法读取，扫描不完整")
        for rel, err in scan_errors[:10]:
            print(f"    ! {rel}: {err}")
    if not enough_space:
        msg = (
            f"目标盘剩余空间不足：解除硬链接需要 {need_bytes / 2**30:.2f} GiB，"
            f"当前仅剩 {free_bytes / 2**30:.2f} GiB"
        )
        if dry:
            print(f"  [!] {msg}")
            return res
        raise RuntimeError(msg)

    if dry:
        print("预览结束，未改动任何文件。")
        return res

    done_files = 0
    done_bytes = 0
    total_files = len(linked_entries)
    last_emit = 0.0

    def _emit_detach(cur_files: int, cur_bytes: int, force: bool = False) -> None:
        nonlocal last_emit
        if on_progress is None:
            return
        now = time.monotonic()
        if not force and (now - last_emit) < 0.2:
            return
        last_emit = now
        try:
            on_progress(cur_files, total_files, min(cur_bytes, need_bytes), need_bytes)
        except Exception:  # noqa: BLE001
            pass

    if total_files:
        _emit_detach(0, 0, force=True)

    for idx, (fp, sz) in enumerate(linked_entries, 1):
        if cancel_event is not None and cancel_event.is_set():
            res.cancelled = True
            break
        copied_here = 0

        def _on_detach_chunk(delta: int) -> None:
            nonlocal copied_here
            copied_here += delta
            _emit_detach(done_files, done_bytes + copied_here, force=False)

        try:
            if _atomic_detach_file(
                fp,
                cancel_event=cancel_event,
                on_chunk=_on_detach_chunk if (on_progress is not None and sz >= (4 << 20)) else None,
            ):
                res.detached_files += 1
                res.detached_bytes += sz
            elif cancel_event is not None and cancel_event.is_set():
                res.cancelled = True
                break
        except OSError as exc:
            rel = fp.relative_to(root).as_posix()
            res.failed.append((rel, str(exc)))
        done_files += 1
        done_bytes += sz
        _emit_detach(done_files, done_bytes, force=(idx == total_files))

    print(
        f"解除完成：已独立化 {res.detached_files:,} 个文件"
        f"（{res.detached_bytes / 2**30:.2f} GiB），失败 {len(res.failed):,} 个"
    )
    for rel, err in res.failed[:10]:
        print(f"  ! {rel}: {err}")
    return res


def confirm_detach(target: Path) -> bool:
    if not sys.stdin.isatty():
        print("当前不是交互终端，确认无误请加 --yes 再执行。")
        return False
    try:
        answer = input(f"确认解除 {target} 的硬链接并复制为独立文件 (y/N): ").strip().lower()
    except EOFError:
        return False
    return answer.startswith("y")


@dataclass
class DedupeDirStat:
    path: str
    manifest_source: str = ""
    manifest_files: int = 0
    already_shared: int = 0
    deduped_files: int = 0
    freed_bytes: int = 0
    skipped_reason: str = ""

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "manifest_source": self.manifest_source,
            "manifest_files": self.manifest_files,
            "already_shared": self.already_shared,
            "deduped_files": self.deduped_files,
            "freed_bytes": self.freed_bytes,
            "skipped_reason": self.skipped_reason,
        }


@dataclass
class DedupeResult:
    dirs: list[DedupeDirStat] = field(default_factory=list)
    scanned_dirs: int = 0
    eligible_dirs: int = 0
    already_shared: int = 0
    candidate_files: int = 0
    deduped_files: int = 0
    freed_bytes: int = 0
    skipped_dirs: list[tuple[str, str]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    dry: bool = False
    cancelled: bool = False

    def to_dict(self) -> dict:
        return {
            "dirs": [d.to_dict() for d in self.dirs],
            "scanned_dirs": self.scanned_dirs,
            "eligible_dirs": self.eligible_dirs,
            "already_shared": self.already_shared,
            "candidate_files": self.candidate_files,
            "deduped_files": self.deduped_files,
            "freed_bytes": self.freed_bytes,
            "skipped_dirs": [[p, msg] for p, msg in self.skipped_dirs],
            "failed": len(self.failed),
            "failed_items": [[p, msg] for p, msg in self.failed[:20]],
            "dry": self.dry,
            "cancelled": self.cancelled,
        }


def _canonical_rel(rel: str) -> str:
    """将各区相对路径归一化到统一命名空间（处理日服目录与可执行文件映射）。"""
    low = rel.replace("\\", "/").lower()
    for jp_prefix, cn_prefix in yostar.PATH_MAP:
        jp_low = jp_prefix.lower()
        cn_low = cn_prefix.lower()
        if low == jp_low:
            return cn_low
        if jp_low.endswith("/") and low.startswith(jp_low):
            return cn_low + low[len(jp_low):]
    return low


def _read_launcher_manifest(
    root: Path,
    cached_manifest: Path | None = None,
) -> tuple[dict[str, int], str]:
    """仅读取客户端的启动器清单（相对路径 -> 文件大小），绝不扫描目录中的热更新文件。

    优先级：
    1. 客户端内自带的 Manjuu/Jimi 启动器索引（_index/version + _index/<version>）
    2. 客户端内自带的 Yostar 日服清单（manifest.json）
    3. 可选的本地缓存清单（data_dir/<region>/manifest.json）
    """
    # 1) Manjuu / Jimi: _index/version + _index/<version>
    ver_path = root / "_index" / "version"
    if ver_path.is_file():
        try:
            vdoc = json.loads(ver_path.read_text("utf-8"))
            ver = str(vdoc.get("version") or "")
            if ver:
                safe_ver = plan.safe_rel(ver)
                idx_file = root / "_index" / safe_ver
                if "/" not in safe_ver and idx_file.is_file():
                    blob = idx_file.read_bytes()
                    text = blob.decode("utf-8", "ignore")
                    if "\x00" in text[:64] or "," not in text[:2000]:
                        text = manifest_mod.decrypt_index(blob)
                    parsed = manifest_mod.parse_index(text, 2)
                    files = {
                        rel: int(info["size"])
                        for rel, info in (parsed.get("files") or {}).items()
                    }
                    if files:
                        return files, "local"
        except Exception:  # noqa: BLE001
            pass

    # 2) Yostar JP: <root>/manifest.json
    yostar_man = root / "manifest.json"
    if yostar_man.is_file():
        try:
            doc = json.loads(yostar_man.read_text("utf-8"))
            raw_files = doc.get("files")
            if isinstance(raw_files, list):
                files = {}
                for item in raw_files:
                    if not isinstance(item, dict):
                        continue
                    raw_path = str(item.get("path") or "").lstrip("/")
                    if not raw_path:
                        continue
                    try:
                        rel = plan.safe_rel(raw_path)
                        size = int(item.get("size"))
                    except (TypeError, ValueError):
                        continue
                    files[rel] = size
                if files:
                    return files, "local"
        except (OSError, ValueError):
            pass

    # 3) 可选回退：数据目录中该区的缓存清单
    if cached_manifest is not None and cached_manifest.is_file():
        cached = manifest_mod.read_cache(cached_manifest)
        if cached and isinstance(cached.get("files"), dict):
            files = {}
            for raw_rel, info in cached["files"].items():
                if not isinstance(info, dict):
                    continue
                try:
                    rel = plan.safe_rel(raw_rel)
                    size = int(info.get("size"))
                except (TypeError, ValueError):
                    continue
                files[rel] = size
            if files:
                return files, "cache"

    return {}, ""


@dataclass
class _DedupeFileEntry:
    dir_idx: int
    root: Path
    rel: str
    path: Path
    st: os.stat_result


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


def _md5_entries(
    entries: list[_DedupeFileEntry],
    cache_path: Path | None,
    *,
    cancel_event: threading.Event | None = None,
    on_progress=None,
) -> dict[tuple[int, int], str]:
    """批量计算候选唯一 inode 的 MD5（复用 cache/md5.json，支持实时进度与取消）。"""
    if not entries:
        return {}

    md5_cache = cache_path.with_name("md5.json") if cache_path is not None else None
    stored: dict[str, list] = {}
    if md5_cache is not None and md5_cache.exists():
        try:
            raw = json.loads(md5_cache.read_text("utf-8"))
            if isinstance(raw, dict):
                stored = raw
        except (OSError, ValueError):
            stored = {}

    # 按 inode 去重：同一物理文件只需哈希一次
    unique: list[tuple[tuple[int, int], _DedupeFileEntry, str]] = []
    seen_ino: set[tuple[int, int]] = set()
    for entry in entries:
        ino_key = (entry.st.st_dev, entry.st.st_ino)
        if ino_key in seen_ino:
            continue
        seen_ino.add(ino_key)
        root_key = os.path.normcase(str(entry.root))
        cache_key = f"{root_key}|{entry.rel.lower()}"
        unique.append((ino_key, entry, cache_key))

    result: dict[tuple[int, int], str] = {}
    todo: list[tuple[tuple[int, int], _DedupeFileEntry, str]] = []
    for ino_key, entry, cache_key in unique:
        hit = stored.get(cache_key)
        if hit and len(hit) == 3 and hit[0] == entry.st.st_size and hit[1] == entry.st.st_mtime_ns:
            result[ino_key] = str(hit[2])
        else:
            todo.append((ino_key, entry, cache_key))

    if not todo:
        return result

    total_files = len(todo)
    total_bytes = sum(e.st.st_size for _, e, _ in todo)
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
        try:
            on_progress(
                "校验文件内容",
                done_files,
                total_files,
                done_bytes,
                total_bytes,
                f"核对内容 {done_files:,}/{total_files:,}",
            )
        except Exception:  # noqa: BLE001
            pass

    _emit(force=True)
    workers = min(8, os.cpu_count() or 4, len(todo))

    def _one(item: tuple[tuple[int, int], _DedupeFileEntry, str]) -> None:
        nonlocal done_files, done_bytes, dirty
        if cancel_event is not None and cancel_event.is_set():
            return
        ino_key, entry, cache_key = item
        digest: str | None = None
        try:
            digest = _md5_file_cancellable(entry.path, cancel_event)
        except OSError:
            digest = None
        with lock:
            if digest is not None:
                result[ino_key] = digest
                stored[cache_key] = [entry.st.st_size, entry.st.st_mtime_ns, digest]
                dirty = True
            done_files += 1
            done_bytes += entry.st.st_size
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


def _atomic_relink_verified(
    src_entry: _DedupeFileEntry,
    dst_entry: _DedupeFileEntry,
) -> bool:
    """校验源/目标未在期间被改动后，将 dst 原地原子替换为指向 src 的硬链接。"""
    src = src_entry.path
    dst = dst_entry.path
    src_st = src.stat()
    dst_st = dst.stat()
    if src_st.st_dev != dst_st.st_dev:
        raise OSError("源与目标不在同一卷，无法建立硬链接")
    if (src_st.st_dev, src_st.st_ino) == (dst_st.st_dev, dst_st.st_ino):
        return False
    if (
        src_st.st_size != src_entry.st.st_size
        or src_st.st_mtime_ns != src_entry.st.st_mtime_ns
    ):
        raise OSError("源文件在去重过程中被修改，已跳过")
    if (
        dst_st.st_size != dst_entry.st.st_size
        or dst_st.st_mtime_ns != dst_entry.st.st_mtime_ns
    ):
        raise OSError("目标文件在去重过程中被修改，已跳过")

    tmp = dst.with_name(f".{dst.name}.azpdedupe.{uuid.uuid4().hex[:8]}")
    os.link(src, tmp)
    try:
        replace_file(tmp, dst)
    except Exception:
        _safe_unlink_temp(tmp)
        raise
    return True


def dedupe(
    roots: list[Path | str],
    *,
    anchor: Path | str | None = None,
    cached_manifests: dict[Path, Path] | None = None,
    cache: Path | None = None,
    dry: bool = False,
    cancel_event: threading.Event | None = None,
    on_progress=None,
) -> DedupeResult:
    """对同卷多个已安装客户端的启动器清单内文件执行纯本地硬链接去重。

    原则：
    - 严格只读取并处理各客户端启动器清单（_index / manifest.json）内的文件，
      绝不扫描或改动游戏内热更新与清单外文件；
    - 仅在同卷（NTFS/ReFS）客户端间去重，每个同卷分组内排在首位的客户端（或指定 anchor）
      保持只读不被写入；
    - 仅在文件大小与实际磁盘内容 MD5 完全一致时，才原地原子替换为硬链接；
    - 精确按物理 inode 链接数归零统计实际释放空间，不重复计算。
    """
    if not dry:
        running = preflight.running_games()
        if running:
            raise RuntimeError(
                f"检测到游戏或启动器正在运行（{'、'.join(running)}），请先完全退出后再执行去重"
            )

    def _notify(phase: str, done_f: int, total_f: int, done_b: int, total_b: int, msg: str) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, done_f, total_f, done_b, total_b, msg)
            except Exception:  # noqa: BLE001
                pass

    raw_roots: list[Path | str] = list(roots)
    anchor_resolved: Path | None = None
    if anchor is not None and str(anchor).strip():
        try:
            cand_anchor = Path(anchor).resolve()
            if cand_anchor.is_dir():
                anchor_resolved = cand_anchor
                raw_roots.insert(0, cand_anchor)
        except OSError:
            pass

    clean_roots = _dedupe_non_overlapping_roots(raw_roots)
    if anchor_resolved is not None and anchor_resolved in clean_roots:
        clean_roots.remove(anchor_resolved)
        clean_roots.insert(0, anchor_resolved)

    norm_cached: dict[Path, Path] = {}
    if cached_manifests:
        for k, v in cached_manifests.items():
            try:
                norm_cached[Path(k).resolve()] = Path(v)
            except OSError:
                continue

    res = DedupeResult(scanned_dirs=len(clean_roots), dry=dry)
    if not clean_roots:
        print("没有找到已安装的客户端目录。")
        return res

    _notify("读取启动器清单", 0, len(clean_roots), 0, 0, "正在读取各区启动器清单…")

    dir_manifests: list[dict[str, int]] = []
    vol_groups: dict[int, list[int]] = {}

    for idx, root in enumerate(clean_roots):
        if cancel_event is not None and cancel_event.is_set():
            res.cancelled = True
            return res
        dstat = DedupeDirStat(path=str(root))
        res.dirs.append(dstat)
        files_map, src_kind = _read_launcher_manifest(root, norm_cached.get(root))
        dir_manifests.append(files_map)
        dstat.manifest_source = src_kind
        dstat.manifest_files = len(files_map)
        if not files_map:
            reason = "未找到本地启动器清单"
            dstat.skipped_reason = reason
            res.skipped_dirs.append((str(root), reason))
            continue
        try:
            dev = root.stat().st_dev
        except OSError as exc:
            reason = f"无法读取目录属性：{exc}"
            dstat.skipped_reason = reason
            res.skipped_dirs.append((str(root), reason))
            continue
        vol_groups.setdefault(dev, []).append(idx)
        _notify(
            "读取启动器清单",
            idx + 1,
            len(clean_roots),
            0,
            0,
            f"读取启动器清单 {idx + 1}/{len(clean_roots)}",
        )

    eligible_groups: list[list[int]] = []
    for _dev, group in vol_groups.items():
        if len(group) < 2:
            dstat = res.dirs[group[0]]
            reason = "同分区仅检测到 1 个可用客户端（硬链接不能跨盘）"
            dstat.skipped_reason = reason
            res.skipped_dirs.append((dstat.path, reason))
            continue
        fs, _serial = preflight.volume_info(clean_roots[group[0]])
        if fs and fs.upper() not in preflight.LINKABLE_FS:
            reason = f"文件系统 {fs} 不支持硬链接"
            for idx in group:
                dstat = res.dirs[idx]
                dstat.skipped_reason = reason
                res.skipped_dirs.append((dstat.path, reason))
            continue
        eligible_groups.append(group)
        res.eligible_dirs += len(group)

    if not eligible_groups:
        print("没有同分区且具备启动器清单的多个客户端可去重。")
        for p, reason in res.skipped_dirs:
            print(f"  - {p}：{reason}")
        return res

    # 1. 仅按启动器清单收集候选同路径、同大小文件
    _notify("扫描清单文件", 0, res.eligible_dirs, 0, 0, "正在比对各区启动器清单文件…")
    candidate_buckets: list[list[_DedupeFileEntry]] = []
    hash_needed: list[_DedupeFileEntry] = []
    scanned_eligible = 0

    for group in eligible_groups:
        if cancel_event is not None and cancel_event.is_set():
            res.cancelled = True
            return res
        buckets: dict[tuple[str, int], list[_DedupeFileEntry]] = {}
        for dir_idx in group:
            if cancel_event is not None and cancel_event.is_set():
                res.cancelled = True
                return res
            root = clean_roots[dir_idx]
            seen_canon: set[str] = set()
            for rel, expected_size in dir_manifests[dir_idx].items():
                if expected_size <= 0:
                    continue
                canon_rel = _canonical_rel(rel)
                if canon_rel in seen_canon:
                    continue
                fp = root / rel
                if _is_reparse_point(fp):
                    continue
                try:
                    st = fp.stat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    res.failed.append((f"{root.name}/{rel}", str(exc)))
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size != expected_size:
                    continue
                seen_canon.add(canon_rel)
                key = (canon_rel, st.st_size)
                buckets.setdefault(key, []).append(
                    _DedupeFileEntry(dir_idx=dir_idx, root=root, rel=rel, path=fp, st=st)
                )
            scanned_eligible += 1
            _notify(
                "扫描清单文件",
                scanned_eligible,
                res.eligible_dirs,
                0,
                0,
                f"已扫描 {scanned_eligible}/{res.eligible_dirs}",
            )

        for entries in buckets.values():
            if len({e.dir_idx for e in entries}) < 2:
                continue
            inodes = {(e.st.st_dev, e.st.st_ino) for e in entries}
            if len(inodes) == 1:
                for extra in entries[1:]:
                    res.dirs[extra.dir_idx].already_shared += 1
                    res.already_shared += 1
                continue
            candidate_buckets.append(entries)
            hash_needed.extend(entries)

    if cancel_event is not None and cancel_event.is_set():
        res.cancelled = True
        return res

    # 2. 对存在不同物理副本的候选文件计算实际磁盘 MD5
    ino_hashes = _md5_entries(
        hash_needed,
        cache,
        cancel_event=cancel_event,
        on_progress=on_progress,
    )
    if cancel_event is not None and cancel_event.is_set():
        res.cancelled = True
        return res

    # 3. 确定需要原子替换为硬链接的对（保持同卷首位客户端只读）
    relink_jobs: list[tuple[_DedupeFileEntry, _DedupeFileEntry]] = []
    for entries in candidate_buckets:
        by_md5: dict[str, list[_DedupeFileEntry]] = {}
        for entry in entries:
            digest = ino_hashes.get((entry.st.st_dev, entry.st.st_ino))
            if not digest:
                continue
            by_md5.setdefault(digest, []).append(entry)
        for group_entries in by_md5.values():
            if len(group_entries) < 2:
                continue
            canon = group_entries[0]
            canon_ino = (canon.st.st_dev, canon.st.st_ino)
            for dst_entry in group_entries[1:]:
                dst_ino = (dst_entry.st.st_dev, dst_entry.st.st_ino)
                if dst_ino == canon_ino:
                    res.dirs[dst_entry.dir_idx].already_shared += 1
                    res.already_shared += 1
                else:
                    relink_jobs.append((dst_entry, canon))

    res.candidate_files = len(relink_jobs)

    # 按物理 inode 链接数归零精确估算释放空间
    def _calc_freed(jobs_list: list[tuple[_DedupeFileEntry, _DedupeFileEntry]]) -> tuple[int, dict[int, int]]:
        removed_by_ino: dict[tuple[int, int], int] = {}
        total_freed = 0
        per_dir_freed: dict[int, int] = {}
        for dst_entry, _src_entry in jobs_list:
            ino_key = (dst_entry.st.st_dev, dst_entry.st.st_ino)
            orig_nlink = max(1, int(dst_entry.st.st_nlink))
            cnt = removed_by_ino.get(ino_key, 0) + 1
            removed_by_ino[ino_key] = cnt
            if cnt == orig_nlink:
                sz = dst_entry.st.st_size
                total_freed += sz
                per_dir_freed[dst_entry.dir_idx] = per_dir_freed.get(dst_entry.dir_idx, 0) + sz
        return total_freed, per_dir_freed

    est_freed, est_per_dir = _calc_freed(relink_jobs)
    print(
        f"共扫描 {res.scanned_dirs} 个客户端（参与去重 {res.eligible_dirs} 个）："
        f"已共享 {res.already_shared:,} 个，可去重 {len(relink_jobs):,} 个，"
        f"预计释放 {est_freed / 2**30:.2f} GiB"
    )
    for p, reason in res.skipped_dirs:
        print(f"  - 跳过 {p}：{reason}")

    if dry:
        res.deduped_files = len(relink_jobs)
        res.freed_bytes = est_freed
        for dst_entry, _src_entry in relink_jobs:
            res.dirs[dst_entry.dir_idx].deduped_files += 1
        for dir_idx, freed in est_per_dir.items():
            res.dirs[dir_idx].freed_bytes = freed
        print("预览结束，未改动任何文件。")
        return res

    # 4. 原地原子替换硬链接
    total_jobs = len(relink_jobs)
    total_job_bytes = sum(dst.st.st_size for dst, _ in relink_jobs)
    done_files = 0
    done_bytes = 0
    succeeded: list[tuple[_DedupeFileEntry, _DedupeFileEntry]] = []

    if relink_jobs:
        _notify("硬链接去重", 0, total_jobs, 0, total_job_bytes, f"硬链接去重 0/{total_jobs:,}")

    for idx, (dst_entry, src_entry) in enumerate(relink_jobs, 1):
        if cancel_event is not None and cancel_event.is_set():
            res.cancelled = True
            break
        try:
            if _atomic_relink_verified(src_entry, dst_entry):
                succeeded.append((dst_entry, src_entry))
                res.dirs[dst_entry.dir_idx].deduped_files += 1
                res.deduped_files += 1
        except OSError as exc:
            res.failed.append((f"{dst_entry.root.name}/{dst_entry.rel}", str(exc)))
        done_files += 1
        done_bytes += dst_entry.st.st_size
        if idx % 20 == 0 or idx == total_jobs:
            _notify(
                "硬链接去重",
                done_files,
                total_jobs,
                done_bytes,
                total_job_bytes,
                f"硬链接去重 {idx:,}/{total_jobs:,}",
            )

    actual_freed, actual_per_dir = _calc_freed(succeeded)
    res.freed_bytes = actual_freed
    for dir_idx, freed in actual_per_dir.items():
        res.dirs[dir_idx].freed_bytes = freed

    print(
        f"去重完成：已替换 {res.deduped_files:,} 个硬链接，"
        f"释放 {res.freed_bytes / 2**30:.2f} GiB，失败 {len(res.failed):,} 个"
    )
    for rel, err in res.failed[:10]:
        print(f"  ! {rel}: {err}")
    return res


def confirm_dedupe(count: int, freed_bytes: int) -> bool:
    if not sys.stdin.isatty():
        print("当前不是交互终端，确认无误请加 --yes 再执行。")
        return False
    try:
        answer = input(
            f"确认将 {count:,} 个重复的启动器清单文件替换为硬链接（预计释放 {freed_bytes / 2**30:.2f} GiB）(y/N): "
        ).strip().lower()
    except EOFError:
        return False
    return answer.startswith("y")
