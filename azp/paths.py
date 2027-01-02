"""数据目录解析与旧版 out/ 目录迁移。

默认使用系统标准应用数据目录（Windows 下为 %LOCALAPPDATA%\\azurpromilia-switcher），
避免在桌面或下载目录双击 exe 时直接生成 out/。也支持通过 AZP_DATA_DIR 或 --out 覆盖。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

APP_DIR_NAME = "azurpromilia-switcher"
ENV_DATA_DIR = "AZP_DATA_DIR"

_LEGACY_MARKERS = (
    "launchers.json",
    "quickstart.json",
    "journal",
    "backup",
    "cn_sources",
    "cache",
    "cn",
    "bili",
    "global",
    "jp",
)


def default_data_dir() -> Path:
    """返回默认数据目录（优先读 AZP_DATA_DIR，否则回落到系统应用数据目录）。"""
    override = os.environ.get(ENV_DATA_DIR, "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        root = Path(base) if base else (Path.home() / "AppData" / "Local")
        return root / APP_DIR_NAME
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    root = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return root / APP_DIR_NAME


def legacy_out_dir() -> Path:
    """旧版默认放在程序目录（打包版为 exe 所在目录，源码版为当前工作目录）旁的 out/。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "out"
    return Path.cwd() / "out"


def _looks_like_azp_out(folder: Path) -> bool:
    for name in _LEGACY_MARKERS:
        cand = folder / name
        try:
            if cand.is_file():
                return True
            if cand.is_dir() and any(cand.iterdir()):
                return True
        except OSError:
            continue
    try:
        if any(folder.glob("plan_*.csv")):
            return True
    except OSError:
        pass
    return False


def find_legacy_out(target_dir: Path | None = None) -> Path | None:
    """检查程序旁是否存在包含有效数据的旧版 out/ 目录；与目标目录相同时返回 None。"""
    legacy = legacy_out_dir()
    try:
        if not legacy.is_dir():
            return None
    except OSError:
        return None
    dest = target_dir if target_dir is not None else default_data_dir()
    try:
        legacy_res = legacy.resolve()
        dest_res = dest.resolve()
    except OSError:
        return None
    if legacy_res == dest_res or legacy_res in dest_res.parents or dest_res in legacy_res.parents:
        return None
    if not _looks_like_azp_out(legacy_res):
        return None
    return legacy_res


def _norm_path_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _rewrite_journal_backups(
    journal_file: Path,
    moved_map: dict[str, Path],
) -> tuple[str | None, list[tuple[Path, Path]]]:
    """仅修正实际已迁移的备份路径；写回失败时返回错误信息与关联的已迁移备份列表。"""
    try:
        data = json.loads(journal_file.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        return f"读取账本失败：{exc}", []
    backups = data.get("backups")
    if not isinstance(backups, list) or not backups:
        return None, []
    changed = False
    referenced_moves: list[tuple[Path, Path]] = []
    for item in backups:
        if not isinstance(item, dict) or not item.get("saved"):
            continue
        try:
            old_saved = Path(str(item["saved"])).resolve()
        except OSError:
            continue
        new_saved = moved_map.get(_norm_path_key(old_saved))
        if new_saved is None:
            continue
        referenced_moves.append((old_saved, new_saved))
        item["saved"] = str(new_saved)
        changed = True
    if not changed:
        return None, []
    tmp = journal_file.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        os.replace(tmp, journal_file)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return f"更新账本备份路径失败：{exc}", referenced_moves
    return None, referenced_moves


def _journal_referenced_backups(
    journal_file: Path,
    src_root: Path,
) -> tuple[list[Path] | None, str | None]:
    """读取账本中位于 src_root 内的备份文件路径列表。"""
    try:
        data = json.loads(journal_file.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"读取账本失败：{exc}"
    backups = data.get("backups")
    if not isinstance(backups, list) or not backups:
        return [], None
    refs: list[Path] = []
    seen: set[str] = set()
    for item in backups:
        if not isinstance(item, dict) or not item.get("saved"):
            continue
        try:
            old_saved = Path(str(item["saved"])).resolve()
        except OSError:
            continue
        if src_root not in old_saved.parents:
            continue
        key = _norm_path_key(old_saved)
        if key not in seen:
            seen.add(key)
            refs.append(old_saved)
    return refs, None


def migrate_legacy_out(src: Path, dst: Path) -> dict:
    """将旧版 out/ 目录中的文件迁移到新的数据目录（不覆盖新目录已有文件）。"""
    src_root = src.resolve()
    dst_root = dst.resolve()
    if not src_root.is_dir():
        raise ValueError(f"旧版数据目录不存在：{src_root}")
    if src_root == dst_root or src_root in dst_root.parents or dst_root in src_root.parents:
        raise ValueError("旧版目录与目标目录不能相同或互相包含")

    dst_root.mkdir(parents=True, exist_ok=True)
    moved = 0
    skipped = 0
    errors: list[str] = []
    handled_src_keys: set[str] = set()
    retained_backup_keys: set[str] = set()
    committed_moved_map: dict[str, Path] = {}
    movable_units: list[tuple[Path, Path, Path, list[Path]]] = []

    # 先按“账本 + 关联备份”整体单元处理，避免账本冲突或失败时把其备份孤立搬走
    journal_dir = src_root / "journal"
    if journal_dir.is_dir():
        for jfile in sorted(journal_dir.iterdir()):
            if not jfile.is_file() or jfile.suffix.lower() != ".json":
                continue
            try:
                src_j = jfile.resolve()
                j_rel = src_j.relative_to(src_root)
            except (OSError, ValueError):
                continue
            handled_src_keys.add(_norm_path_key(src_j))
            dst_j = (dst_root / j_rel).resolve()
            refs, read_err = _journal_referenced_backups(src_j, src_root)
            if dst_j.exists():
                skipped += 1
                if refs:
                    for old_bak in refs:
                        if old_bak.is_file():
                            bkey = _norm_path_key(old_bak)
                            if bkey not in retained_backup_keys:
                                retained_backup_keys.add(bkey)
                                handled_src_keys.add(bkey)
                                skipped += 1
                continue
            if read_err is not None or refs is None:
                errors.append(f"{j_rel.as_posix()}: {read_err}")
                continue
            movable_units.append((j_rel, src_j, dst_j, refs))

    for j_rel, src_j, dst_j, refs in movable_units:
        dst_j.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(src_j), str(dst_j))
        except OSError as exc:
            errors.append(f"{j_rel.as_posix()}: {exc}")
            for old_bak in refs:
                bkey = _norm_path_key(old_bak)
                retained_backup_keys.add(bkey)
                handled_src_keys.add(bkey)
            continue

        unit_moved_backups: list[tuple[Path, Path]] = []
        unit_moved_map: dict[str, Path] = {}
        unit_skipped_backups = 0
        unit_error: str | None = None

        for old_bak in refs:
            bkey = _norm_path_key(old_bak)
            if bkey in committed_moved_map:
                unit_moved_map[bkey] = committed_moved_map[bkey]
                continue
            if bkey in retained_backup_keys:
                continue
            if not old_bak.is_file():
                continue
            try:
                bak_rel = old_bak.relative_to(src_root)
            except ValueError:
                continue
            dst_bak = (dst_root / bak_rel).resolve()
            if dst_bak.exists():
                unit_skipped_backups += 1
                handled_src_keys.add(bkey)
                continue
            dst_bak.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(old_bak), str(dst_bak))
                unit_moved_backups.append((old_bak, dst_bak))
                unit_moved_map[bkey] = dst_bak
                handled_src_keys.add(bkey)
            except OSError as exc:
                unit_error = f"{bak_rel.as_posix()}: {exc}"
                break

        if unit_error is None and unit_moved_map:
            rw_err, _ = _rewrite_journal_backups(dst_j, unit_moved_map)
            if rw_err:
                unit_error = f"{j_rel.as_posix()}: {rw_err}"

        if unit_error is not None:
            errors.append(unit_error)
            # 尽力把该账本及其关联备份迁回旧目录，保持可重试与历史回滚可用
            for old_bak, new_bak in unit_moved_backups:
                if new_bak.exists() and not old_bak.exists():
                    try:
                        old_bak.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(new_bak), str(old_bak))
                    except OSError:
                        pass
            if dst_j.exists() and not src_j.exists():
                try:
                    src_j.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst_j), str(src_j))
                except OSError:
                    pass
            for old_bak in refs:
                bkey = _norm_path_key(old_bak)
                retained_backup_keys.add(bkey)
                handled_src_keys.add(bkey)
            continue

        moved += 1 + len(unit_moved_backups)
        skipped += unit_skipped_backups
        committed_moved_map.update(unit_moved_map)

    for dirpath, _dirs, names in os.walk(src_root):
        for name in names:
            file_path = Path(dirpath) / name
            try:
                src_resolved = file_path.resolve()
                rel = src_resolved.relative_to(src_root)
            except (OSError, ValueError):
                continue
            skey = _norm_path_key(src_resolved)
            if skey in handled_src_keys or skey in retained_backup_keys:
                continue
            target = (dst_root / rel).resolve()
            if target.exists():
                skipped += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(file_path), str(target))
                moved += 1
            except OSError as exc:
                errors.append(f"{rel.as_posix()}: {exc}")

    # 仅在没有迁移或账本更新错误时清理已搬空的旧目录
    if not errors:
        for dirpath, _dirs, _names in os.walk(src_root, topdown=False):
            folder = Path(dirpath)
            try:
                folder.rmdir()
            except OSError:
                pass

    return {
        "source": str(src_root),
        "dest": str(dst_root),
        "moved": moved,
        "skipped": skipped,
        "errors": errors,
        "removed_source": not src_root.exists(),
    }
