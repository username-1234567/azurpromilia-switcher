"""官服 ↔ 哔哩哔哩服热切换。

切换客户端内的渠道配置与登录组件，不换目录、也不改游戏大资源：

    <game_root>/mj_sdk/res/app_config.dat
    <game_root>/AzurPromilia_Data/Plugins/mj_sdk

同时核对 app_config.dat 内容、BLPlatform64 目录与切换中断标记以识别当前渠道及异常态；
切换前自动保鲜当前一致且完整的渠道源、备份当前渠道文件，并在 CefView 全部文件内容
校验一致时跳过重复拷贝以提速；切换失败时自动从备份还原，避免污染缓存源。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
import uuid
from pathlib import Path

from .. import paths, preflight

SERVERS = ("official", "bilibili")
LABELS = {"official": "官服", "bilibili": "哔哩哔哩服"}
SOURCE_DIR = paths.default_data_dir() / "cn_sources"
BACKUP_DIR = paths.default_data_dir() / "backup" / "channel"
_CEF_DIR_NAME = "CefView"
_SWITCH_MARKER = ".azp_switching"


class ChannelError(RuntimeError):
    pass


def sdk_dir(game_root: Path) -> Path:
    return game_root / "AzurPromilia_Data" / "Plugins" / "mj_sdk"


def config_path(game_root: Path) -> Path:
    return game_root / "mj_sdk" / "res" / "app_config.dat"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _dir_files_map(root: Path) -> dict[str, tuple[int, Path]]:
    entries: dict[str, tuple[int, Path]] = {}
    for dirpath, _, filenames in os.walk(root):
        base = Path(dirpath)
        for name in filenames:
            fp = base / name
            rel = fp.relative_to(root).as_posix().lower()
            entries[rel] = (fp.stat().st_size, fp)
    return entries


def _cefview_matches(src_cef: Path, dst_cef: Path) -> bool:
    """检查源与目标 CefView 是否完全一致：路径、大小与每个文件的内容哈希均须一致。"""
    if not src_cef.is_dir() or not dst_cef.is_dir():
        return False
    try:
        src_map = _dir_files_map(src_cef)
        dst_map = _dir_files_map(dst_cef)
    except OSError:
        return False
    if src_map.keys() != dst_map.keys():
        return False
    for rel, (src_size, src_fp) in src_map.items():
        dst_size, dst_fp = dst_map[rel]
        if src_size != dst_size:
            return False
        try:
            if _file_sha256(src_fp) != _file_sha256(dst_fp):
                return False
        except OSError:
            return False
    return True


def _copy_entry(entry: Path, target: Path) -> None:
    if entry.is_dir():
        shutil.copytree(entry, target)
    else:
        shutil.copy2(entry, target)


def _sync_sdk(src_sdk: Path, dst_sdk: Path, *, keep_names: set[str] | None = None) -> bool:
    """同步 Plugins/mj_sdk；CefView 全量内容一致时跳过以减少写入。返回是否走了增量模式。"""
    keep = set(keep_names or ())
    src_cef = src_sdk / _CEF_DIR_NAME
    dst_cef = dst_sdk / _CEF_DIR_NAME
    if dst_sdk.is_dir() and _cefview_matches(src_cef, dst_cef):
        for entry in list(dst_sdk.iterdir()):
            if entry.name == _CEF_DIR_NAME or entry.name in keep:
                continue
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        for entry in src_sdk.iterdir():
            if entry.name == _CEF_DIR_NAME or entry.name == _SWITCH_MARKER:
                continue
            _copy_entry(entry, dst_sdk / entry.name)
        return True

    if dst_sdk.is_dir():
        for entry in list(dst_sdk.iterdir()):
            if entry.name in keep:
                continue
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    else:
        dst_sdk.mkdir(parents=True, exist_ok=True)
    for entry in src_sdk.iterdir():
        if entry.name == _SWITCH_MARKER:
            continue
        _copy_entry(entry, dst_sdk / entry.name)
    return False


def _sdk_dll_names(sdk: Path) -> set[str]:
    if not sdk.is_dir():
        return set()
    return {
        p.name.lower()
        for p in sdk.iterdir()
        if p.is_file() and p.suffix.lower() == ".dll"
    }


def _live_sdk_complete_for_refresh(live_sdk: Path, existing_cached_sdk: Path) -> bool:
    """判断实时 SDK 目录是否完整到足以刷新既有渠道源（防止部分拷贝的残缺 SDK 覆盖完好缓存）。"""
    if (live_sdk / _SWITCH_MARKER).exists():
        return False
    if not existing_cached_sdk.is_dir():
        return True
    cached_dlls = _sdk_dll_names(existing_cached_sdk)
    if cached_dlls:
        live_dlls = _sdk_dll_names(live_sdk)
        if not live_dlls:
            return False
        # 若既有缓存包含核心登录 DLL，刷新源时不能缺失全部核心 DLL
        core_dlls = cached_dlls & {"union_pcsdk.dll", "pcgamesdk.dll"}
        if core_dlls and not (live_dlls & core_dlls):
            return False
    if (existing_cached_sdk / _CEF_DIR_NAME).is_dir() and not (live_sdk / _CEF_DIR_NAME).is_dir():
        return False
    return True


def inspect(game_root: Path, source_dir: Path = SOURCE_DIR) -> dict:
    """双特征校验当前国服渠道（app_config.dat + BLPlatform64 + 切换中断标记）。"""
    sdk = sdk_dir(game_root)
    if not sdk.is_dir():
        return {
            "current": None,
            "consistent": False,
            "mismatch": "",
            "config_match": None,
            "has_bl_platform": False,
        }

    has_bl = (sdk / "BLPlatform64").is_dir()
    if (sdk / _SWITCH_MARKER).exists():
        return {
            "current": "bilibili" if has_bl else "official",
            "consistent": False,
            "mismatch": "上次渠道切换中断或未完成，建议重新切换到目标渠道以修复",
            "config_match": None,
            "has_bl_platform": has_bl,
        }

    cfg = config_path(game_root)
    config_match: str | None = None
    off_ref = source_dir / "official" / "app_config.dat"
    bili_ref = source_dir / "bilibili" / "app_config.dat"
    if cfg.is_file() and off_ref.is_file() and bili_ref.is_file():
        try:
            cur_bytes = cfg.read_bytes()
            off_bytes = off_ref.read_bytes()
            bili_bytes = bili_ref.read_bytes()
        except OSError:
            cur_bytes = off_bytes = bili_bytes = None
        if cur_bytes is not None and off_bytes != bili_bytes:
            if cur_bytes == off_bytes:
                config_match = "official"
            elif cur_bytes == bili_bytes:
                config_match = "bilibili"

    if config_match == "official" and has_bl:
        return {
            "current": "official",
            "consistent": False,
            "mismatch": "app_config.dat 为官服，但存在 BLPlatform64，建议重新切换到目标渠道以修复",
            "config_match": config_match,
            "has_bl_platform": has_bl,
        }
    if config_match == "bilibili" and not has_bl:
        return {
            "current": "bilibili",
            "consistent": False,
            "mismatch": "app_config.dat 为哔哩哔哩服，但缺少 BLPlatform64，建议重新切换到目标渠道以修复",
            "config_match": config_match,
            "has_bl_platform": has_bl,
        }

    cur = "bilibili" if has_bl else "official"
    return {
        "current": cur,
        "consistent": True,
        "mismatch": "",
        "config_match": config_match,
        "has_bl_platform": has_bl,
    }


def current(game_root: Path, source_dir: Path = SOURCE_DIR) -> str | None:
    """当前渠道：bilibili / official；不像国服客户端时返回 None。"""
    return inspect(game_root, source_dir=source_dir)["current"]


def source_ready(server: str, source_dir: Path = SOURCE_DIR) -> bool:
    base = source_dir / server
    return (base / "app_config.dat").is_file() and (base / "Plugins_mj_sdk").is_dir()


def sources(source_dir: Path = SOURCE_DIR) -> dict[str, bool]:
    return {server: source_ready(server, source_dir) for server in SERVERS}


def _stage_and_commit_source(cfg: Path, sdk: Path, dest: Path) -> None:
    """在临时目录构建渠道源，全部复制完成后再提交到 dest，避免中途失败破坏已有缓存源。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent / f".{dest.name}.staging.{uuid.uuid4().hex[:8]}"
    staging_sdk = staging / "Plugins_mj_sdk"
    reuse_cef = False
    existing_cef = dest / "Plugins_mj_sdk" / _CEF_DIR_NAME
    live_cef = sdk / _CEF_DIR_NAME
    try:
        staging_sdk.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cfg, staging / "app_config.dat")
        reuse_cef = existing_cef.is_dir() and _cefview_matches(live_cef, existing_cef)
        for entry in sdk.iterdir():
            if entry.name == _SWITCH_MARKER:
                continue
            if reuse_cef and entry.name == _CEF_DIR_NAME:
                continue
            _copy_entry(entry, staging_sdk / entry.name)

        if not dest.exists():
            os.replace(staging, dest)
            return

        # 若可复用既有 CefView，先将旧缓存的 CefView 移入 staging，再原子替换整个源目录
        backup_old = dest.parent / f".{dest.name}.old.{uuid.uuid4().hex[:8]}"
        os.replace(dest, backup_old)
        try:
            if reuse_cef:
                shutil.move(str(backup_old / "Plugins_mj_sdk" / _CEF_DIR_NAME), str(staging_sdk / _CEF_DIR_NAME))
            os.replace(staging, dest)
        except Exception:
            # 尽力恢复原缓存目录
            if reuse_cef and (staging_sdk / _CEF_DIR_NAME).is_dir() and not (backup_old / "Plugins_mj_sdk" / _CEF_DIR_NAME).exists():
                try:
                    shutil.move(str(staging_sdk / _CEF_DIR_NAME), str(backup_old / "Plugins_mj_sdk" / _CEF_DIR_NAME))
                except OSError:
                    pass
            if backup_old.exists() and not dest.exists():
                try:
                    os.replace(backup_old, dest)
                except OSError:
                    pass
            raise
        shutil.rmtree(backup_old, ignore_errors=True)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def extract(game_root: Path, server: str, source_dir: Path = SOURCE_DIR) -> Path:
    """把当前客户端里的渠道配置与登录组件提取成可复用的渠道源。"""
    if server not in SERVERS:
        raise ChannelError("只支持 official / bilibili")
    cfg = config_path(game_root)
    sdk = sdk_dir(game_root)
    if not cfg.is_file() or not sdk.is_dir():
        raise ChannelError("没有找到 mj_sdk 渠道文件，确认这是国服客户端")
    info = inspect(game_root, source_dir=source_dir)
    if not info["consistent"] and info["mismatch"]:
        raise ChannelError(f"当前渠道状态异常，无法提取：{info['mismatch']}")
    detected = info["current"]
    if detected is not None and detected != server:
        raise ChannelError(
            f"当前客户端是{LABELS[detected]}，不能提取成{LABELS[server]}的源；"
            "请在对应渠道的客户端里提取"
        )

    dest = source_dir / server
    _stage_and_commit_source(cfg, sdk, dest)
    return dest


def switch(game_root: Path, from_server: str, to_server: str,
           source_dir: Path = SOURCE_DIR, backup_dir: Path = BACKUP_DIR,
           journal=None, details: dict | None = None) -> Path:
    """把客户端从 from_server 热切换到 to_server，返回本次备份目录。

    切换前在当前渠道一致且完整时自动暂存并刷新当前渠道源缓存，避免大版本更新后切回旧版 SDK；
    同步 Plugins/mj_sdk 时若 CefView 全文件内容一致则跳过重复拷贝；若同步中途失败则自动回滚
    并保留异常标记，防止残缺 SDK 污染已有渠道源。
    """
    if to_server not in SERVERS or from_server not in SERVERS:
        raise ChannelError("只支持 official / bilibili")
    if preflight.running_games():
        raise ChannelError("游戏正在运行，先完全退出再切换")
    if not source_ready(to_server, source_dir):
        raise ChannelError(
            f"还没有{LABELS[to_server]}的渠道源。先在同渠道客户端里提取一次，"
            f"或把已有的 {source_dir / to_server} 放进来"
        )

    cfg = config_path(game_root)
    sdk = sdk_dir(game_root)
    if not cfg.is_file() or not sdk.is_dir():
        raise ChannelError("没找到当前客户端的渠道文件，确认目录正确")

    info = inspect(game_root, source_dir=source_dir)
    if from_server == to_server and info["consistent"]:
        raise ChannelError(f"当前已经是{LABELS[to_server]}")

    refreshed_source = False
    if info["consistent"] and info["current"] == from_server and from_server != to_server:
        existing_cached_sdk = source_dir / from_server / "Plugins_mj_sdk"
        if _live_sdk_complete_for_refresh(sdk, existing_cached_sdk):
            _stage_and_commit_source(cfg, sdk, source_dir / from_server)
            refreshed_source = True

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / from_server / stamp
    backup.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg, backup / "app_config.dat")
    shutil.copytree(sdk, backup / "Plugins_mj_sdk", dirs_exist_ok=True)
    backup_had_marker = (backup / "Plugins_mj_sdk" / _SWITCH_MARKER).exists()
    if journal is not None:
        journal.backup(cfg)

    src = source_dir / to_server
    marker = sdk / _SWITCH_MARKER
    marker.write_text(f"{from_server}->{to_server}", encoding="utf-8")
    try:
        cfg.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "app_config.dat", cfg)
        incremental = _sync_sdk(src / "Plugins_mj_sdk", sdk, keep_names={_SWITCH_MARKER})
        marker.unlink(missing_ok=True)
    except Exception:
        # 切换失败时尽力从本次备份恢复原状；仅当备份本身未带中断标记且恢复完整时才移除标记
        try:
            shutil.copy2(backup / "app_config.dat", cfg)
            _sync_sdk(backup / "Plugins_mj_sdk", sdk, keep_names={_SWITCH_MARKER})
            if not backup_had_marker:
                marker.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        raise

    if details is not None:
        details["incremental"] = incremental
        details["refreshed_source"] = refreshed_source
        details["repaired_mismatch"] = not info["consistent"]
    return backup


def restore(backup: Path, game_root: Path) -> None:
    """把某次渠道备份还原回客户端。"""
    if not (backup / "app_config.dat").is_file():
        raise ChannelError(f"备份不完整：{backup}")
    sdk = sdk_dir(game_root)
    cfg = config_path(game_root)
    saved_sdk = backup / "Plugins_mj_sdk"
    backup_had_marker = (saved_sdk / _SWITCH_MARKER).exists()
    marker = sdk / _SWITCH_MARKER
    if saved_sdk.is_dir():
        sdk.mkdir(parents=True, exist_ok=True)
        marker.write_text("restore", encoding="utf-8")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup / "app_config.dat", cfg)
    if saved_sdk.is_dir():
        _sync_sdk(saved_sdk, sdk, keep_names={_SWITCH_MARKER})
        if not backup_had_marker:
            marker.unlink(missing_ok=True)
