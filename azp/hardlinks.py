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
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return path.is_symlink() or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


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


def audit(
    roots: list[Path | str],
    *,
    cancel_event: threading.Event | None = None,
) -> AuditResult:
    """只读统计多个客户端目录的硬链接共享与磁盘节省情况。"""
    result = AuditResult()
    seen_roots: set[Path] = set()
    seen_inodes: set[tuple] = set()

    for raw in roots:
        if cancel_event is not None and cancel_event.is_set():
            break
        try:
            root = Path(raw).resolve()
        except OSError:
            continue
        if root in seen_roots or not root.is_dir():
            continue
        seen_roots.add(root)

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


def _atomic_detach_file(path: Path) -> bool:
    """把单个硬链接文件原地原子复制为独立副本；若已独立则返回 False。"""
    st = path.stat()
    if st.st_nlink <= 1:
        return False
    tmp = path.with_name(f".{path.name}.azpdetach.{uuid.uuid4().hex[:8]}")
    try:
        shutil.copy2(path, tmp)
        try:
            os.replace(tmp, path)
        except PermissionError:
            path.chmod(0o666)
            os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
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
            if st.st_nlink > 1:
                linked_entries.append((fp, st.st_size))

    need_bytes = sum(sz for _, sz in linked_entries)
    free_bytes = shutil.disk_usage(root).free
    enough_space = free_bytes >= need_bytes

    res = DetachResult(
        target=str(root),
        linked_files=len(linked_entries),
        need_bytes=need_bytes,
        free_bytes=free_bytes,
        enough_space=enough_space,
        dry=dry,
    )

    print(
        f"目标 {root}：发现 {res.linked_files:,} 个硬链接文件，"
        f"解绑需新增占用 {need_bytes / 2**30:.2f} GiB（当前可用 {free_bytes / 2**30:.2f} GiB）"
    )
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
