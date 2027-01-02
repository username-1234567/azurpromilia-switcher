"""操作账本与回退。

每次往目标目录写东西之前记一笔：新建了哪些文件、覆盖了哪些文件（覆盖前先备份到
out/backup/）。出问题就用 `python -m azp rollback` 按账本撤销。

能退的：本次新建的文件、本次覆盖前已备份的文件。
退不了的：被删掉的文件、被别的程序（比如启动器更新）改写的文件——那种情况只能靠
启动器自带的「校验修复」重新下回来。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

ROOT = paths.default_data_dir()
JOURNAL_DIR = ROOT / "journal"
BACKUP_DIR = ROOT / "backup"


@dataclass
class Entry:
    cmd: str
    target: Path
    created: list[dict] = field(default_factory=list)
    backups: list[dict] = field(default_factory=list)
    journal_dir: Path | None = None
    backup_dir: Path | None = None
    _path: Path | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _journal_root(self) -> Path:
        return JOURNAL_DIR if self.journal_dir is None else self.journal_dir

    def _backup_root(self) -> Path:
        return BACKUP_DIR if self.backup_dir is None else self.backup_dir

    def add_created(self, path: Path, size: int) -> None:
        with self._lock:
            self.created.append({"path": str(path.absolute()), "size": size})

    def backup(self, path: Path) -> None:
        """覆盖前留一份。文件不存在就不用备。"""
        if not path.exists():
            return
        with self._lock:
            self._backup_locked(path)

    def _backup_locked(self, path: Path) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest_dir = self._backup_root() / stamp
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{path.parent.name}_{path.name}"
        n = 1
        while dest.exists():
            dest = dest_dir / f"{path.parent.name}_{path.name}.{n}"
            n += 1
        shutil.copy2(path, dest)
        self.backups.append({"orig": str(path.absolute()), "saved": str(dest.resolve())})

    def save(self) -> Path | None:
        """写账本。同一个 Entry 多次调用会覆盖同一个文件，方便中断后保住记录。"""
        with self._lock:
            if not self.created and not self.backups:
                return None
            if self._path is None:
                jroot = self._journal_root()
                jroot.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                path = jroot / f"{stamp}-{self.cmd}.json"
                n = 1
                while path.exists():
                    # 同一秒里跑两笔要能分开，否则后一笔的第一次保存会把前一笔的账本覆盖掉
                    path = jroot / f"{stamp}-{self.cmd}.{n}.json"
                    n += 1
                self._path = path
            payload = {
                "cmd": self.cmd,
                "target": str(self.target.absolute()),
                "time": time.time(),
                "created": list(self.created),
                "backups": list(self.backups),
            }
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
            os.replace(tmp, self._path)
            return self._path


def load(path: Path) -> dict:
    return json.loads(path.read_text("utf-8"))


def available(target: Path | None = None, journal_dir: Path | None = None) -> list[Path]:
    root = JOURNAL_DIR if journal_dir is None else journal_dir
    if not root.exists():
        return []
    files = sorted(root.glob("*.json"))
    if target is None:
        return files
    keep = []
    for path in files:
        try:
            data = load(path)
        except (OSError, ValueError):
            continue
        try:
            # 账本里写的是 absolute()，这里也要按同一基准比，否则相对路径永远对不上
            same = (os.path.normcase(str(Path(data["target"]).resolve()))
                    == os.path.normcase(str(target.absolute().resolve())))
        except (KeyError, OSError, TypeError, ValueError):
            same = False
        if same:
            keep.append(path)
    return keep


def find(target: Path | None, ident: str | None,
         journal_dir: Path | None = None) -> Path | None:
    root = JOURNAL_DIR if journal_dir is None else journal_dir
    if ident:
        name = str(ident)
        # --id 只认账本文件名。直接拼路径的话，`--id ../../x.json` 能读到任意 JSON，
        # 里面的 created/backups 又会被 rollback 当成删除与覆盖的依据
        if name != Path(name).name or name in (".", ".."):
            return None
        path = root / name
        return path if path.exists() else None
    files = available(target, journal_dir=root)
    return files[-1] if files else None


def rollback(path: Path, dry: bool = False) -> tuple[int, int, int, list[str]]:
    """按账本撤销。返回 (删掉的文件数, 还原的备份数, 保留未动数, 说明)。"""
    data = load(path)
    root = Path(data["target"])
    try:
        root_resolved = root.resolve()
    except OSError:
        root_resolved = root
    cutoff = float(data["time"]) + 120  # 给时钟误差留点余量

    removed = skipped = 0
    notes: list[str] = []
    parents: set[Path] = set()
    protected: set[Path] = set()

    for item in reversed(data["created"]):
        file_path = Path(item["path"])
        try:
            resolved = file_path.resolve()
        except OSError:
            continue
        if root_resolved not in resolved.parents:
            notes.append(f"不在目标目录内，跳过 {file_path}")
            skipped += 1
            continue
        if not file_path.exists():
            continue
        try:
            stat = file_path.stat()
        except OSError:
            continue
        if "size" in item and stat.st_size != item["size"]:
            notes.append(f"大小已变，保留 {file_path.name}")
            protected.add(resolved)
            skipped += 1
            continue
        if stat.st_mtime > cutoff:
            notes.append(f"操作之后被改过，保留 {file_path.name}")
            protected.add(resolved)
            skipped += 1
            continue
        if not dry:
            try:
                file_path.unlink()
            except OSError as exc:
                notes.append(f"删不掉 {file_path}: {exc}")
                protected.add(resolved)
                skipped += 1
                continue
        removed += 1
        parents.add(file_path.parent)

    restored = 0
    for item in data["backups"]:
        saved, orig = Path(item["saved"]), Path(item["orig"])
        # 账本是磁盘上可编辑的 JSON：还原目标和 created 一样必须限制在目标目录内，
        # 否则一条 `"orig": "C:/Windows/..."` 就会变成任意文件覆盖
        try:
            orig_resolved = orig.resolve()
        except OSError:
            notes.append(f"备份目标解析不了，跳过 {orig}")
            skipped += 1
            continue
        if orig_resolved != root_resolved and root_resolved not in orig_resolved.parents:
            notes.append(f"备份目标不在目标目录内，跳过 {orig}")
            skipped += 1
            continue
        if orig_resolved in protected:
            notes.append(f"目标文件已保留，不再覆盖旧备份 {orig.name}")
            continue
        if not saved.exists():
            notes.append(f"备份缺失 {saved}")
            continue
        if not dry:
            orig.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(saved, orig)
        restored += 1

    if not dry:
        for parent in sorted(parents, key=lambda p: len(p.parts), reverse=True):
            cur = parent
            while cur != root_resolved and cur.exists():
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent

    return removed, restored, skipped, notes


CLEAN_SCOPES = ("invalid", "id", "target", "all")
_BACKUP_STAMP_RE = re.compile(r"^\d{8}-\d{6}$")
_CHANNEL_SERVERS = ("official", "bilibili")


def _norm_path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _journal_backup_paths(path: Path) -> list[Path]:
    """读取一条账本里记录的所有覆盖备份路径。"""
    try:
        data = load(path)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    backups = data.get("backups")
    if not isinstance(backups, list):
        return []
    result: list[Path] = []
    for item in backups:
        if not isinstance(item, dict):
            continue
        raw = item.get("saved")
        if isinstance(raw, str) and raw.strip():
            result.append(Path(raw))
    return result


def _safe_backup_file(path: Path, backup_root: Path, channel_root: Path) -> Path | None:
    """仅允许清理位于 backup_root 内且不在 backup/channel/ 下的常规备份文件。"""
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if backup_root not in resolved.parents:
        return None
    if resolved == channel_root or channel_root in resolved.parents:
        return None
    try:
        if not resolved.is_file():
            return None
    except OSError:
        return None
    return resolved


def is_invalid(path: Path) -> bool:
    """判断一条账本是否已失效（JSON 损坏、缺目标目录或目标目录已不存在）。"""
    try:
        data = load(path)
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True
    raw_target = data.get("target")
    if not isinstance(raw_target, str) or not raw_target.strip():
        return True
    try:
        return not Path(raw_target).exists()
    except OSError:
        return True


def _stale_channel_backup_dirs(channel_root: Path, keep: int) -> list[Path]:
    """列出 backup/channel/<server>/ 下超出保留数量 keep 的历史渠道备份目录。"""
    if not channel_root.is_dir():
        return []
    keep_n = max(0, int(keep))
    stale: list[Path] = []
    for srv in _CHANNEL_SERVERS:
        sroot = channel_root / srv
        if not sroot.is_dir():
            continue
        try:
            dirs = sorted((p for p in sroot.iterdir() if p.is_dir()), key=lambda p: p.name)
        except OSError:
            continue
        if keep_n == 0:
            stale.extend(dirs)
        elif len(dirs) > keep_n:
            stale.extend(dirs[:-keep_n])
    return stale


def _dir_total_bytes(root: Path) -> int:
    total = 0
    try:
        for sub in root.rglob("*"):
            if sub.is_file():
                try:
                    total += sub.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def prune_cmd(
    cmd: str,
    target: Path,
    *,
    keep: int = 1,
    journal_dir: Path | None = None,
    backup_dir: Path | None = None,
) -> dict:
    """收敛同一目标目录、同一 cmd 的旧账本及无引用覆盖备份（默认仅保留最新 keep 条）。"""
    root = JOURNAL_DIR if journal_dir is None else journal_dir
    if backup_dir is not None:
        broot = backup_dir
    elif journal_dir is not None:
        broot = journal_dir.parent / "backup"
    else:
        broot = BACKUP_DIR

    keep_n = max(0, int(keep))
    same_target = available(target, journal_dir=root)
    cmd_entries: list[Path] = []
    for path in same_target:
        try:
            data = load(path)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and str(data.get("cmd") or "") == cmd:
            cmd_entries.append(path)

    stale = cmd_entries if keep_n == 0 else (cmd_entries[:-keep_n] if len(cmd_entries) > keep_n else [])
    removed = 0
    backups_removed = 0
    for path in stale:
        try:
            res = clean("id", ident=path.name, journal_dir=root, backup_dir=broot, dry=False)
            removed += res["removed"]
            backups_removed += res["backups_removed"]
        except ValueError:
            continue
    return {"removed": removed, "backups_removed": backups_removed}


def clean(
    scope: str = "invalid",
    *,
    target: Path | None = None,
    ident: str | None = None,
    journal_dir: Path | None = None,
    backup_dir: Path | None = None,
    dry: bool = False,
) -> dict:
    """按范围预览或清理写入账本及其不再被引用的覆盖备份。

    仅删除 journal/*.json 与 backup/ 下对应的覆盖备份（不动客户端文件，也不动
    backup/channel/ 渠道切换备份）。

    scope 取值：
    - invalid：目标目录已不存在或内容损坏的失效账本（含无主覆盖备份）
    - id：指定文件名的单条账本及其独占覆盖备份
    - target：指定目标目录的全部账本及其独占覆盖备份
    - all：数据目录中的全部账本及所有非渠道覆盖备份
    """
    mode = str(scope or "invalid").strip().lower()
    if mode not in CLEAN_SCOPES:
        raise ValueError(f"不支持的账本清理范围：{scope}")

    root = JOURNAL_DIR if journal_dir is None else journal_dir
    if backup_dir is not None:
        broot = backup_dir
    elif journal_dir is not None:
        broot = journal_dir.parent / "backup"
    else:
        broot = BACKUP_DIR

    all_journals = available(None, journal_dir=root)
    matched: list[Path] = []

    if mode == "invalid":
        matched = [p for p in all_journals if is_invalid(p)]
    elif mode == "id":
        name = str(ident or "").strip()
        if not name:
            raise ValueError("请先指定要清理的账本文件名")
        found = find(None, name, journal_dir=root)
        if found is None or found.suffix.lower() != ".json" or not found.is_file():
            raise ValueError(f"找不到指定账本：{name}")
        matched = [found]
    elif mode == "target":
        if target is None or not str(target).strip():
            raise ValueError("请先指定要清理账本的目标目录")
        matched = available(target, journal_dir=root)
    elif mode == "all":
        matched = list(all_journals)

    matched_keys = {_norm_path_key(p) for p in matched}
    matched_backup_map: dict[str, list[Path]] = {
        _norm_path_key(p): _journal_backup_paths(p) for p in matched
    }

    retained_backup_keys: set[str] = set()
    for p in all_journals:
        if _norm_path_key(p) in matched_keys:
            continue
        for bp in _journal_backup_paths(p):
            try:
                retained_backup_keys.add(_norm_path_key(bp))
            except OSError:
                continue

    journal_bytes = 0
    names: list[str] = []
    errors: list[str] = []
    removed = 0
    deleted_journals: list[Path] = []

    for path in matched:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if dry:
            journal_bytes += size
            names.append(path.name)
            removed += 1
            deleted_journals.append(path)
            continue
        try:
            path.unlink()
            journal_bytes += size
            names.append(path.name)
            removed += 1
            deleted_journals.append(path)
        except FileNotFoundError:
            deleted_journals.append(path)
            continue
        except OSError as exc:
            errors.append(f"删不掉 {path.name}：{exc}")
            # 账本未能删掉时保留它引用的备份，避免破坏可回滚性
            for bp in matched_backup_map.get(_norm_path_key(path), ()):
                try:
                    retained_backup_keys.add(_norm_path_key(bp))
                except OSError:
                    continue

    backup_candidates: dict[str, Path] = {}
    broot_resolved: Path | None = None
    channel_resolved: Path | None = None
    if broot.exists():
        try:
            broot_resolved = broot.resolve()
            channel_resolved = (broot / "channel").resolve()
        except OSError:
            broot_resolved = None

    if broot_resolved is not None and channel_resolved is not None:
        for jp in deleted_journals:
            for bp in matched_backup_map.get(_norm_path_key(jp), ()):
                safe = _safe_backup_file(bp, broot_resolved, channel_resolved)
                if safe is None:
                    continue
                bkey = _norm_path_key(safe)
                if bkey not in retained_backup_keys:
                    backup_candidates[bkey] = safe

        if mode in ("invalid", "all"):
            try:
                children = sorted(broot.iterdir())
            except OSError:
                children = []
            for child in children:
                if not child.is_dir() or not _BACKUP_STAMP_RE.match(child.name):
                    continue
                try:
                    subfiles = list(child.rglob("*"))
                except OSError:
                    continue
                for sub in subfiles:
                    safe = _safe_backup_file(sub, broot_resolved, channel_resolved)
                    if safe is None:
                        continue
                    bkey = _norm_path_key(safe)
                    if bkey not in retained_backup_keys:
                        backup_candidates[bkey] = safe

    backup_bytes = 0
    backups_removed = 0
    backup_parents: set[Path] = set()
    for bp in sorted(backup_candidates.values()):
        try:
            size = bp.stat().st_size
        except OSError:
            size = 0
        if dry:
            backup_bytes += size
            backups_removed += 1
            continue
        try:
            bp.unlink()
            backup_bytes += size
            backups_removed += 1
            backup_parents.add(bp.parent)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"删不掉备份 {bp.name}：{exc}")

    if not dry and broot_resolved is not None and channel_resolved is not None:
        for parent in sorted(backup_parents, key=lambda p: len(p.parts), reverse=True):
            cur = parent
            while cur != broot_resolved and broot_resolved in cur.parents:
                if cur == channel_resolved or channel_resolved in cur.parents:
                    break
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent
        if mode in ("invalid", "all"):
            try:
                children = list(broot.iterdir())
            except OSError:
                children = []
            for child in children:
                if child.is_dir() and _BACKUP_STAMP_RE.match(child.name):
                    try:
                        child.rmdir()
                    except OSError:
                        pass

    channel_backups_matched = 0
    channel_backups_removed = 0
    channel_backup_bytes = 0
    if channel_resolved is not None and mode in ("invalid", "all"):
        # invalid 仅清多余旧渠道备份（每渠道保留最新 1 份）；all 清空全部渠道切换备份（不动 cn_sources/）
        keep_channel = 1 if mode == "invalid" else 0
        stale_ch_dirs = _stale_channel_backup_dirs(channel_resolved, keep=keep_channel)
        channel_backups_matched = len(stale_ch_dirs)
        for ch_dir in stale_ch_dirs:
            size = _dir_total_bytes(ch_dir)
            if dry:
                channel_backup_bytes += size
                channel_backups_removed += 1
                continue
            try:
                shutil.rmtree(ch_dir)
                channel_backup_bytes += size
                channel_backups_removed += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                errors.append(f"删不掉渠道备份 {ch_dir.parent.name}/{ch_dir.name}：{exc}")
        if not dry:
            for srv in _CHANNEL_SERVERS:
                sroot = channel_resolved / srv
                if sroot.is_dir():
                    try:
                        sroot.rmdir()
                    except OSError:
                        pass
            if channel_resolved.is_dir():
                try:
                    channel_resolved.rmdir()
                except OSError:
                    pass

    return {
        "scope": mode,
        "dry": dry,
        "matched": len(matched),
        "removed": removed,
        "backups_matched": len(backup_candidates),
        "backups_removed": backups_removed,
        "channel_backups_matched": channel_backups_matched,
        "channel_backups_removed": channel_backups_removed,
        "failed": len(errors),
        "journal_bytes": journal_bytes,
        "backup_bytes": backup_bytes + channel_backup_bytes,
        "bytes": journal_bytes + backup_bytes + channel_backup_bytes,
        "names": names,
        "errors": errors,
    }
