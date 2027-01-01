"""硬链接体检与安全解绑（复制为独立副本）。

- audit：只读遍历已安装的客户端目录，按文件索引去重，计算逻辑占用、物理占用与实际节省空间。
- detach：把指定目录中 st_nlink > 1 的共享文件原子复制为独立副本（先检查目标卷剩余空间），
  源区文件保持只读不被修改，适合在用官方启动器大版本更新前主动解绑。
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import preflight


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


def _atomic_detach_file(path: Path) -> bool:
    """把单个硬链接文件原地原子复制为独立副本；若已独立则返回 False。"""
    st = path.stat()
    if st.st_nlink <= 1:
        return False
    orig_mode = stat.S_IMODE(st.st_mode)
    tmp = path.with_name(f".{path.name}.azpdetach.{uuid.uuid4().hex[:8]}")
    try:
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
    for idx, (fp, sz) in enumerate(linked_entries, 1):
        if cancel_event is not None and cancel_event.is_set():
            res.cancelled = True
            break
        try:
            if _atomic_detach_file(fp):
                res.detached_files += 1
                res.detached_bytes += sz
        except OSError as exc:
            rel = fp.relative_to(root).as_posix()
            res.failed.append((rel, str(exc)))
        done_files += 1
        done_bytes += sz
        if on_progress is not None and (idx % 20 == 0 or idx == total_files):
            try:
                on_progress(done_files, total_files, done_bytes, need_bytes)
            except Exception:  # noqa: BLE001
                pass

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
