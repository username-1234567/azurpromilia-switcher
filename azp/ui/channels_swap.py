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
import threading
import time
import uuid
from pathlib import Path, PurePosixPath

from .. import fetch, hashes, paths, preflight

SERVERS = ("official", "bilibili")
LABELS = {"official": "官服", "bilibili": "哔哩哔哩服"}
SERVER_TO_REGION = {"official": "cn", "bilibili": "bili"}
REGION_TO_SERVER = {"cn": "official", "bili": "bilibili"}
SOURCE_DIR = paths.default_data_dir() / "cn_sources"
BACKUP_DIR = paths.default_data_dir() / "backup" / "channel"
MAX_BACKUPS_PER_SERVER = 1
_CEF_DIR_NAME = "CefView"
_SWITCH_MARKER = ".azp_switching"
_CONFIG_MANIFEST_PATH = "mj_sdk/res/app_config.dat"
_SDK_MANIFEST_PREFIX = "azurpromilia_data/plugins/mj_sdk/"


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


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _dir_files_map(root: Path) -> dict[str, tuple[int, Path]]:
    entries: dict[str, tuple[int, Path]] = {}
    for dirpath, _, filenames in os.walk(root):
        base = Path(dirpath)
        for name in filenames:
            fp = base / name
            rel = fp.relative_to(root).as_posix().lower()
            entries[rel] = (fp.stat().st_size, fp)
    return entries


def _dir_subdirs_set(root: Path) -> set[str]:
    dirs: set[str] = set()
    for dirpath, dirnames, _ in os.walk(root):
        base = Path(dirpath)
        for name in dirnames:
            rel = (base / name).relative_to(root).as_posix().lower()
            dirs.add(rel)
    return dirs


def _dir_tree_matches(src_dir: Path, dst_dir: Path) -> bool:
    """比较两个目录的完整结构与内容（含空子目录、文件路径、大小与 SHA-256）。"""
    if not src_dir.is_dir() or not dst_dir.is_dir():
        return False
    try:
        if _dir_subdirs_set(src_dir) != _dir_subdirs_set(dst_dir):
            return False
        src_map = _dir_files_map(src_dir)
        dst_map = _dir_files_map(dst_dir)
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


def _snapshot_matches(cfg: Path, sdk: Path, backup: Path) -> bool:
    """检查已有渠道备份快照是否与当前客户端的 app_config.dat + Plugins/mj_sdk 完全一致。"""
    bak_cfg = backup / "app_config.dat"
    bak_sdk = backup / "Plugins_mj_sdk"
    if not bak_cfg.is_file() or not bak_sdk.is_dir():
        return False
    try:
        if cfg.stat().st_size != bak_cfg.stat().st_size:
            return False
        if _file_sha256(cfg) != _file_sha256(bak_cfg):
            return False
    except OSError:
        return False
    return _dir_tree_matches(sdk, bak_sdk)


def list_backups(server: str, backup_dir: Path = BACKUP_DIR) -> list[Path]:
    """按从旧到新列出指定渠道的已有备份快照目录。"""
    sroot = backup_dir / server
    if not sroot.is_dir():
        return []
    try:
        dirs = [p for p in sroot.iterdir() if p.is_dir()]
    except OSError:
        return []
    return sorted(dirs, key=lambda p: p.name)


def prune_backups(
    backup_dir: Path = BACKUP_DIR,
    *,
    server: str | None = None,
    keep: int = MAX_BACKUPS_PER_SERVER,
    dry: bool = False,
) -> dict:
    """清理多余的历史渠道备份，每个渠道仅保留最新 keep 份。"""
    targets = (server,) if server else SERVERS
    keep_n = max(0, int(keep))
    stale: list[Path] = []
    for srv in targets:
        existing = list_backups(srv, backup_dir)
        if keep_n == 0:
            stale.extend(existing)
        elif len(existing) > keep_n:
            stale.extend(existing[:-keep_n])

    removed = 0
    total_bytes = 0
    errors: list[str] = []
    for path in stale:
        dir_bytes = 0
        try:
            for sub in path.rglob("*"):
                if sub.is_file():
                    try:
                        dir_bytes += sub.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
        if dry:
            total_bytes += dir_bytes
            removed += 1
            continue
        try:
            shutil.rmtree(path)
            total_bytes += dir_bytes
            removed += 1
        except OSError as exc:
            errors.append(f"删不掉渠道备份 {path.name}：{exc}")

    if not dry:
        for srv in targets:
            sroot = backup_dir / srv
            if sroot.is_dir():
                try:
                    sroot.rmdir()
                except OSError:
                    pass
    return {
        "matched": len(stale),
        "removed": removed,
        "bytes": total_bytes,
        "errors": errors,
    }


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


def extract_manifest_channel_files(
    manifest_data: dict,
    server: str,
) -> tuple[tuple[str, dict], list[tuple[str, str, dict]]]:
    """从官方清单中筛出渠道配置与 Plugins/mj_sdk 文件条目，并做渠道特征校验。"""
    if server not in SERVERS:
        raise ChannelError("只支持 official / bilibili")
    files = manifest_data.get("files")
    if not isinstance(files, dict) or not files:
        raise ChannelError("清单缺少有效文件列表，无法拉取渠道源")

    cfg_entry: tuple[str, dict] | None = None
    sdk_entries: list[tuple[str, str, dict]] = []
    for raw_path, meta in files.items():
        if not isinstance(raw_path, str) or not isinstance(meta, dict):
            continue
        norm = raw_path.replace("\\", "/").lstrip("/")
        low = norm.lower()
        if low == _CONFIG_MANIFEST_PATH:
            cfg_entry = (norm, meta)
            continue
        if low.startswith(_SDK_MANIFEST_PREFIX):
            sub_rel = norm[len(_SDK_MANIFEST_PREFIX):]
            if not sub_rel:
                continue
            parts = PurePosixPath(sub_rel).parts
            if not parts or any(p in ("", ".", "..") for p in parts) or sub_rel.startswith("/"):
                raise ChannelError(f"清单包含非法渠道文件路径：{raw_path}")
            sdk_entries.append((norm, sub_rel, meta))

    if cfg_entry is None or not sdk_entries:
        raise ChannelError("清单中缺少 mj_sdk 渠道组件，确认该启动器属于国服或 B 服")

    has_bl = any(sub.lower().startswith("blplatform64/") for _, sub, _ in sdk_entries)
    if server == "bilibili" and not has_bl:
        raise ChannelError("该清单不包含 B 服登录组件（BLPlatform64），确认选择了 B 服启动器")
    if server == "official" and has_bl:
        raise ChannelError("该清单包含 B 服登录组件（BLPlatform64），不是官服清单")

    sdk_entries.sort(key=lambda item: item[1].lower())
    return cfg_entry, sdk_entries


def _manifest_url(manifest_data: dict, meta: dict) -> str:
    raw = str(meta.get("url") or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        return raw
    host = str(manifest_data.get("cdn_host") or "").rstrip("/")
    if not host:
        cdn_hosts = manifest_data.get("cdn_hosts")
        if isinstance(cdn_hosts, list) and cdn_hosts:
            host = str(cdn_hosts[0] or "").rstrip("/")
    return f"{host}/{raw.lstrip('/')}" if host else raw


def _find_reusable_file(
    candidates: list[Path],
    expected_size: int,
    expected_md5: str,
) -> Path | None:
    want_md5 = expected_md5.strip().lower()
    for cand in candidates:
        try:
            if not cand.is_file() or cand.stat().st_size != expected_size:
                continue
            if want_md5 and _file_md5(cand) != want_md5:
                continue
            return cand
        except OSError:
            continue
    return None


def fetch_source_from_manifest(
    manifest_data: dict,
    server: str,
    *,
    source_dir: Path = SOURCE_DIR,
    local_game_dir: Path | None = None,
    workers: int = fetch.DEFAULT_WORKERS,
    max_bps: int = 0,
    on_download_progress=None,
    cancel_event: threading.Event | None = None,
) -> dict:
    """按官方启动器清单拉取渠道源到 source_dir/<server>，MD5 一致文件优先本地复用。"""
    cfg_entry, sdk_entries = extract_manifest_channel_files(manifest_data, server)
    dest = source_dir / server
    other_server = "official" if server == "bilibili" else "bilibili"
    other_dir = source_dir / other_server
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent / f".{dest.name}.fetch.{uuid.uuid4().hex[:8]}"

    items: list[tuple[str, str, dict]] = [(cfg_entry[0], "app_config.dat", cfg_entry[1])]
    for manifest_rel, sub_rel, meta in sdk_entries:
        items.append((manifest_rel, f"Plugins_mj_sdk/{sub_rel}", meta))

    reused_files = 0
    reused_bytes = 0
    dl_rows: list[dict] = []
    try:
        (staging / "Plugins_mj_sdk").mkdir(parents=True, exist_ok=True)
        for manifest_rel, dst_rel, meta in items:
            if cancel_event is not None and cancel_event.is_set():
                raise ChannelError("已取消拉取渠道源")
            size = int(meta.get("size") or 0)
            md5 = str(meta.get("md5") or "").strip().lower()
            url = _manifest_url(manifest_data, meta)
            cands: list[Path] = [dest / dst_rel]
            if local_game_dir is not None and local_game_dir.is_dir():
                cands.append(local_game_dir / manifest_rel)
            cands.append(other_dir / dst_rel)

            reused = _find_reusable_file(cands, size, md5)
            if reused is not None:
                out_path = staging / dst_rel
                out_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(reused, out_path)
                reused_files += 1
                reused_bytes += size
                continue
            if not url:
                raise ChannelError(f"清单条目缺少下载地址：{manifest_rel}")
            dl_rows.append({
                "action": "download",
                "path": dst_rel,
                "size": size,
                "md5": md5,
                "hash_kind": hashes.MD5,
                "src_or_url": url,
            })

        dl_bytes = sum(int(r["size"]) for r in dl_rows)
        if dl_rows:
            stats = fetch.run(
                dl_rows,
                staging,
                workers=workers,
                kind=hashes.MD5,
                on_change=on_download_progress,
                cancel_event=cancel_event,
                max_bps=max_bps,
                cdn_hosts=manifest_data.get("cdn_hosts") if isinstance(manifest_data.get("cdn_hosts"), list) else None,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise ChannelError("已取消拉取渠道源")
            if stats.failed:
                first_path, first_err = stats.failed[0]
                raise ChannelError(f"有 {len(stats.failed)} 个渠道组件下载失败：{first_path}（{first_err}）")

        if not (staging / "app_config.dat").is_file() or not (staging / "Plugins_mj_sdk").is_dir():
            raise ChannelError("拉取结果不完整，缺少必要渠道组件")

        if not dest.exists():
            os.replace(staging, dest)
        else:
            backup_old = dest.parent / f".{dest.name}.old.{uuid.uuid4().hex[:8]}"
            os.replace(dest, backup_old)
            try:
                os.replace(staging, dest)
            except Exception:
                if backup_old.exists() and not dest.exists():
                    try:
                        os.replace(backup_old, dest)
                    except OSError:
                        pass
                raise
            shutil.rmtree(backup_old, ignore_errors=True)

        return {
            "server": server,
            "path": str(dest),
            "reused_files": reused_files,
            "reused_bytes": reused_bytes,
            "download_files": len(dl_rows),
            "download_bytes": dl_bytes,
        }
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

    existing_backups = list_backups(from_server, backup_dir)
    reused_backup = False
    if existing_backups and _snapshot_matches(cfg, sdk, existing_backups[-1]):
        backup = existing_backups[-1]
        reused_backup = True
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = backup_dir / from_server / stamp
        suffix = 1
        while backup.exists():
            backup = backup_dir / from_server / f"{stamp}.{suffix}"
            suffix += 1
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

    # 切换成功后自动收敛同渠道旧备份，避免反复切换堆积重复 CefView 副本
    prune_backups(backup_dir, server=from_server, keep=MAX_BACKUPS_PER_SERVER)

    if details is not None:
        details["incremental"] = incremental
        details["refreshed_source"] = refreshed_source
        details["repaired_mismatch"] = not info["consistent"]
        details["reused_backup"] = reused_backup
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
