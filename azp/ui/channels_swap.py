"""官服 ↔ 哔哩哔哩服热切换。

切换客户端内的渠道配置与登录组件，不换目录、也不改游戏大资源：

    <game_root>/mj_sdk/res/app_config.dat
    <game_root>/AzurPromilia_Data/Plugins/mj_sdk

同时核对 app_config.dat 内容与 BLPlatform64 目录以识别当前渠道及异常混合态；
切换前自动保鲜当前一致的渠道源、备份当前渠道文件，并在 CefView 指纹一致时
执行极速差异同步以跳过 ~250MB 的重复拷贝。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path

from .. import paths, preflight

SERVERS = ("official", "bilibili")
LABELS = {"official": "官服", "bilibili": "哔哩哔哩服"}
SOURCE_DIR = paths.default_data_dir() / "cn_sources"
BACKUP_DIR = paths.default_data_dir() / "backup" / "channel"
_CEF_DIR_NAME = "CefView"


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


def _dir_size_map(root: Path) -> dict[str, int]:
    entries: dict[str, int] = {}
    for dirpath, _, filenames in os.walk(root):
        base = Path(dirpath)
        for name in filenames:
            fp = base / name
            rel = fp.relative_to(root).as_posix().lower()
            entries[rel] = fp.stat().st_size
    return entries


def _cefview_matches(src_cef: Path, dst_cef: Path) -> bool:
    """检查源与目标 CefView 是否一致：全量路径+大小一致，且核心文件哈希一致。"""
    if not src_cef.is_dir() or not dst_cef.is_dir():
        return False
    try:
        src_map = _dir_size_map(src_cef)
        dst_map = _dir_size_map(dst_cef)
    except OSError:
        return False
    if src_map != dst_map:
        return False
    if not src_map:
        return True

    # 选出关键校验文件：优先 libcef.dll 以及最大文件；小目录则全部校验
    total_size = sum(src_map.values())
    if total_size <= 4 * 1024 * 1024:
        check_rels = list(src_map.keys())
    else:
        check_rels = [k for k in src_map if Path(k).name == "libcef.dll"]
        largest = max(src_map, key=lambda k: src_map[k])
        if largest not in check_rels:
            check_rels.append(largest)

    src_lookup = {
        p.relative_to(src_cef).as_posix().lower(): p
        for p in src_cef.rglob("*") if p.is_file()
    }
    dst_lookup = {
        p.relative_to(dst_cef).as_posix().lower(): p
        for p in dst_cef.rglob("*") if p.is_file()
    }
    try:
        for rel in check_rels:
            if _file_sha256(src_lookup[rel]) != _file_sha256(dst_lookup[rel]):
                return False
    except (OSError, KeyError):
        return False
    return True


def _sync_sdk(src_sdk: Path, dst_sdk: Path) -> bool:
    """同步 Plugins/mj_sdk；CefView 一致时跳过以加速。返回是否走了增量模式。"""
    src_cef = src_sdk / _CEF_DIR_NAME
    dst_cef = dst_sdk / _CEF_DIR_NAME
    if dst_sdk.is_dir() and _cefview_matches(src_cef, dst_cef):
        for entry in list(dst_sdk.iterdir()):
            if entry.name == _CEF_DIR_NAME:
                continue
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        for entry in src_sdk.iterdir():
            if entry.name == _CEF_DIR_NAME:
                continue
            target = dst_sdk / entry.name
            if entry.is_dir():
                shutil.copytree(entry, target)
            else:
                shutil.copy2(entry, target)
        return True

    if dst_sdk.exists():
        shutil.rmtree(dst_sdk)
    shutil.copytree(src_sdk, dst_sdk)
    return False


def inspect(game_root: Path, source_dir: Path = SOURCE_DIR) -> dict:
    """双特征校验当前国服渠道（app_config.dat + BLPlatform64）。"""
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
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg, dest / "app_config.dat")
    _sync_sdk(sdk, dest / "Plugins_mj_sdk")
    return dest


def switch(game_root: Path, from_server: str, to_server: str,
           source_dir: Path = SOURCE_DIR, backup_dir: Path = BACKUP_DIR,
           journal=None, details: dict | None = None) -> Path:
    """把客户端从 from_server 热切换到 to_server，返回本次备份目录。

    切换前在当前渠道一致时自动刷新当前渠道源缓存，避免大版本更新后切回旧版 SDK；
    同步 Plugins/mj_sdk 时若 CefView 指纹一致则走极速差异同步。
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
        extract(game_root, from_server, source_dir=source_dir)
        refreshed_source = True

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / from_server / stamp
    backup.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg, backup / "app_config.dat")
    shutil.copytree(sdk, backup / "Plugins_mj_sdk", dirs_exist_ok=True)
    if journal is not None:
        journal.backup(cfg)

    src = source_dir / to_server
    cfg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / "app_config.dat", cfg)
    incremental = _sync_sdk(src / "Plugins_mj_sdk", sdk)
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
    cfg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup / "app_config.dat", cfg)
    saved_sdk = backup / "Plugins_mj_sdk"
    if saved_sdk.is_dir():
        _sync_sdk(saved_sdk, sdk)
