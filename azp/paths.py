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
        if cand.is_file():
            return True
        if cand.is_dir():
            try:
                if any(cand.iterdir()):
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
    if not legacy.is_dir():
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
    moved_map: dict[str, Path] = {}
    migrated_journals: list[tuple[Path, Path, Path]] = []

    for dirpath, _dirs, names in os.walk(src_root):
        for name in names:
            file_path = Path(dirpath) / name
            try:
                rel = file_path.relative_to(src_root)
            except ValueError:
                continue
            target = (dst_root / rel).resolve()
            if target.exists():
                skipped += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                src_resolved = file_path.resolve()
                shutil.move(str(file_path), str(target))
                moved += 1
                moved_map[_norm_path_key(src_resolved)] = target
                if len(rel.parts) == 2 and rel.parts[0].lower() == "journal" and target.suffix.lower() == ".json":
                    migrated_journals.append((rel, src_resolved, target))
            except OSError as exc:
                errors.append(f"{rel.as_posix()}: {exc}")

    for rel, orig_jfile, new_jfile in migrated_journals:
        err, referenced_moves = _rewrite_journal_backups(new_jfile, moved_map)
        if err:
            errors.append(f"{rel.as_posix()}: {err}")
            # 尽力把该账本及其关联备份迁回旧目录，保持可重试与历史回滚可用
            for old_bak, new_bak in referenced_moves:
                if new_bak.exists() and not old_bak.exists():
                    try:
                        old_bak.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(new_bak), str(old_bak))
                        moved = max(0, moved - 1)
                    except OSError:
                        pass
            if new_jfile.exists() and not orig_jfile.exists():
                try:
                    orig_jfile.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(new_jfile), str(orig_jfile))
                    moved = max(0, moved - 1)
                except OSError:
                    pass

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
