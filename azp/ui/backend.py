"""GUI 后端：把检测、清单、计划、环境检查包成可 JSON 序列化的结果。

计划计算只读，不建链接、不下载、不写客户端目录；执行由后台任务消费已确认的快照。
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

from .. import __version__, channels, detect, fetch, journal, lan, manifest, network, paths, plan, preflight, profiles, regions, shortcuts, yostar
from ..api import Api
from . import channels_swap, plans


def _install_rows() -> list[dict]:
    rows: list[dict] = []
    for inst in detect.find_installs():
        if inst.kind == "yostar":
            region = regions.find("jp")
            rows.append({
                "key": "jp",
                "label": region.label if region else "日服",
                "root": str(inst.root),
                "game": str(inst.game_dirs[0]) if inst.game_dirs else "",
                "installed": bool(inst.game_dirs),
                "kind": "yostar",
                "homepage": region.homepage if region else "",
            })
            continue
        try:
            ch = channels.load(inst.launcher_exe)
            key = regions.key_for(ch.app_id, ch.channel_code)
            region = regions.find(key)
            rows.append({
                "key": key,
                "label": ch.label or (region.label if region else key),
                "root": str(inst.root),
                "game": str(inst.game_dirs[0]) if inst.game_dirs else "",
                "installed": bool(inst.game_dirs),
                "kind": "manjuu",
                "homepage": region.homepage if region else "",
            })
        except Exception as exc:  # noqa: BLE001
            rows.append({
                "key": "",
                "label": "无法识别",
                "root": str(inst.root),
                "game": "",
                "installed": False,
                "kind": "unknown",
                "error": str(exc),
            })
    return rows


GROUP = {"bili": "cn"}


def _group(key: str) -> str:
    """官服与哔哩哔哩服共用同一套安装与目录，按组处理。"""
    return GROUP.get(key, key)


def _game_dir(key: str) -> Path | None:
    rows = _install_rows()
    for row in rows:
        if row["key"] == key and row["installed"]:
            return Path(row["game"])
    if key in ("cn", "bili"):
        other = "bili" if key == "cn" else "cn"
        for row in rows:
            if row["key"] == other and row["installed"]:
                return Path(row["game"])
    return None


def _api_for(key: str) -> Api | None:
    for inst in detect.find_installs():
        if inst.kind == "yostar":
            continue
        try:
            ch = channels.load(inst.launcher_exe)
        except Exception:  # noqa: BLE001
            continue
        if regions.key_for(ch.app_id, ch.channel_code) == key:
            return Api(ch)
    return None


def validate_maintenance_key(target: Path, key: str) -> None:
    if not key:
        raise ValueError("无法识别维护目录的区服，请重新计算计划")
    resolved = target.resolve()
    matching = [
        row for row in _install_rows()
        if row["installed"] and row["game"] and Path(row["game"]).resolve() == resolved
    ]
    if not matching:
        return
    matched_keys = {row["key"] for row in matching}
    if key in matched_keys:
        return
    if any(_group(k) == "cn" for k in matched_keys) and _group(key) == "cn":
        actual = channels_swap.inspect(target)["current"]
        if channels_swap.SERVER_TO_REGION.get(actual or "") == key:
            return
    first = matching[0]
    raise ValueError(f"目录属于 {first['label']}，不能使用 {key} 的清单")


def _manifest_for(key: str, out: Path, force: bool) -> tuple[dict, list[str]]:
    path = out / key / "manifest.json"

    if key == "jp":
        has_launcher = any(inst.kind == "yostar" for inst in detect.find_installs())
        if not has_launcher and not os.environ.get("AZP_YOSTAR_SALT"):
            raise ValueError("日服需要先安装日服启动器，或设置 AZP_YOSTAR_SALT")
        data = yostar.fetch(out / key, force=force)
    else:
        api = _api_for(key)
        if api is None:
            raise ValueError(f"没找到 {key} 的启动器，无法抓清单")
        data = manifest.fetch(api, out / key, force=force)
    return data, [f"清单版本已核对：{path}"]


INSTALLER_PATTERNS = (
    "*Promilia*installer*.exe",
    "*Promilia*setup*.exe",
    "*Azur*installer*.exe",
    "*Azur*setup*.exe",
)

INSTALLER_MIN_BYTES = 50 * 2**20


def _installer_region(name: str) -> str:
    low = name.lower()
    if "jimi" in low or "_tc" in low:
        return "global"
    if "yostar" in low or "_jp" in low:
        return "jp"
    if "bili" in low:
        return "bili"
    return "cn"


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _scan_installers(dirs: list[Path],
                     min_bytes: int = INSTALLER_MIN_BYTES) -> dict[str, str]:
    """在常见位置找启动器安装包，按文件名判断属于哪个区服。"""
    found: dict[str, str] = {}
    for folder in dirs:
        if not _safe_is_dir(folder):
            continue
        for pattern in INSTALLER_PATTERNS:
            try:
                matches = list(folder.glob(pattern))
            except OSError:
                continue
            for path in matches:
                try:
                    if not path.is_file() or path.stat().st_size < min_bytes:
                        continue
                except OSError:
                    continue
                found.setdefault(_installer_region(path.name), str(path))
    return found


def find_installers() -> dict[str, str]:
    home = Path.home()
    return _scan_installers(
        [home / "Downloads", home / "Desktop", home / "Documents", Path.cwd()]
    )


def _variants_for(key: str) -> list[dict]:
    if _group(key) != "cn":
        return []
    return [
        {"key": "cn", "server": "official", "label": "官服"},
        {"key": "bili", "server": "bilibili", "label": "哔哩哔哩服"},
    ]


def add_launcher(payload: dict) -> dict:
    raw = str(payload.get("path") or "").strip()
    if not raw:
        raise ValueError("请填写启动器 exe 或安装目录")
    install = detect.add_manual(raw)
    return {"root": str(install.root), "launcher": str(install.launcher_exe)}


def _read_local_version(game_dir: Path, kind: str) -> str:
    """仅从启动器索引文件读取当前本地版本，不扫描游戏目录。"""
    if kind == "yostar":
        fp = game_dir / "manifest.json"
        if _safe_is_file(fp):
            try:
                doc = json.loads(fp.read_text("utf-8"))
                return str(doc.get("version") or "")
            except (OSError, ValueError):
                return ""
        return ""
    fp = game_dir / "_index" / "version"
    if _safe_is_file(fp):
        try:
            doc = json.loads(fp.read_text("utf-8"))
            return str(doc.get("version") or "")
        except (OSError, ValueError):
            return ""
    return ""


def _quick_dirs_for(game_dir: Path) -> list[dict]:
    """返回客户端常用目录（游戏根目录 + 解析 _index/paths 中的截图与日志目录）。"""
    items: list[dict] = [
        {"id": "game", "label": "游戏目录", "path": str(game_dir), "exists": _safe_is_dir(game_dir)},
    ]
    paths_file = game_dir / "_index" / "paths"
    if not _safe_is_file(paths_file):
        return items
    try:
        raw = json.loads(paths_file.read_text("utf-8"))
    except (OSError, ValueError):
        return items
    if not isinstance(raw, dict):
        return items

    user_home = str(Path.home())
    local_app = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    temp_dir = tempfile.gettempdir()

    def _expand(template: str) -> str:
        out = (
            template.replace("{user}", user_home)
            .replace("{local_appdata}", local_app)
            .replace("{temp}", temp_dir)
            .replace("{game}", str(game_dir))
        )
        return os.path.normpath(out)

    for key, label in (("screenshot", "截图"), ("gameLog", "日志"), ("crashLog", "崩溃日志")):
        entries = raw.get(key)
        if not isinstance(entries, list) or not entries:
            continue
        first = entries[0]
        if not isinstance(first, dict) or not first.get("path"):
            continue
        resolved = _expand(str(first["path"]))
        if not resolved:
            continue
        items.append({
            "id": key,
            "label": label,
            "path": resolved,
            "exists": _safe_is_dir(Path(resolved)),
        })
    return items


def _check_version_changes(rows: list[dict], out: Path) -> list[dict]:
    """对比上次记录的本地版本，返回发生变化（如官方启动器更新过）的区服列表。"""
    ver_file = out / "versions.json"
    prev: dict[str, str] = {}
    try:
        loaded = json.loads(ver_file.read_text("utf-8"))
        if isinstance(loaded, dict):
            prev = {str(k): str(v) for k, v in loaded.items() if isinstance(v, str)}
    except (OSError, ValueError):
        prev = {}

    updated = dict(prev)
    changes: list[dict] = []
    for row in rows:
        if not row.get("installed") or not row.get("game"):
            continue
        ver = str(row.get("local_version") or "").strip()
        if not ver:
            continue
        try:
            key = os.path.normcase(os.path.normpath(str(Path(row["game"]).resolve())))
        except OSError:
            continue
        old = prev.get(key, "")
        if old and old != ver:
            changes.append({
                "key": row.get("key") or "",
                "label": row.get("label") or "",
                "game": row["game"],
                "from": old,
                "to": ver,
            })
        updated[key] = ver

    if updated != prev:
        try:
            out.mkdir(parents=True, exist_ok=True)
            tmp = ver_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(updated, ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(ver_file)
        except OSError:
            pass
    return changes


def _merge_cn_rows(rows: list[dict], source_dir: Path) -> list[dict]:
    """合并共用同一客户端目录（或仅装有启动器）的官服/B 服卡片，保留各自启动器路径。"""
    cn_rows = [row for row in rows if _group(str(row.get("key") or "")) == "cn"]
    if not cn_rows:
        return rows

    def _launcher_entry(row: dict) -> dict:
        k = str(row.get("key") or "")
        return {
            "key": k,
            "server": channels_swap.REGION_TO_SERVER.get(k, ""),
            "label": row.get("label") or k,
            "root": str(row.get("root") or ""),
        }

    def _apply_actual_channel(base_row: dict, game_path: str) -> dict:
        merged = dict(base_row)
        if not game_path:
            return merged
        actual_srv = channels_swap.inspect(Path(game_path), source_dir=source_dir)["current"]
        desired_key = channels_swap.SERVER_TO_REGION.get(actual_srv or "", "")
        if desired_key and desired_key != merged.get("key"):
            reg = regions.find(desired_key)
            merged["key"] = desired_key
            merged["label"] = reg.label if reg else channels_swap.LABELS.get(actual_srv or "", desired_key)
        return merged

    all_launchers = [_launcher_entry(r) for r in cn_rows if r.get("root")]
    if len(cn_rows) == 1:
        single = _apply_actual_channel(
            cn_rows[0],
            str(cn_rows[0]["game"]) if cn_rows[0].get("installed") and cn_rows[0].get("game") else "",
        )
        single["launchers"] = all_launchers
        return [single if row is cn_rows[0] else row for row in rows]

    installed_groups: dict[str, list[dict]] = {}
    for row in cn_rows:
        if row.get("installed") and row.get("game"):
            try:
                norm = os.path.normcase(os.path.normpath(str(Path(row["game"]).resolve())))
            except OSError:
                norm = os.path.normcase(os.path.normpath(str(row["game"])))
            installed_groups.setdefault(norm, []).append(row)

    merged_cn: list[dict] = []
    if len(installed_groups) <= 1:
        if installed_groups:
            inst_list = next(iter(installed_groups.values()))
            game_path = str(inst_list[0]["game"])
            actual_srv = channels_swap.inspect(Path(game_path), source_dir=source_dir)["current"]
            desired_key = channels_swap.SERVER_TO_REGION.get(actual_srv or "", "")
            primary = next((r for r in cn_rows if r["key"] == desired_key), None)
            if primary is None:
                primary = next((r for r in cn_rows if r["key"] == "cn"), inst_list[0])
            merged = _apply_actual_channel(primary, game_path)
            merged["installed"] = True
            merged["game"] = game_path
            merged["launchers"] = all_launchers
            merged_cn.append(merged)
        else:
            primary = next((r for r in cn_rows if r["key"] == "cn"), cn_rows[0])
            merged = dict(primary)
            merged["launchers"] = all_launchers
            merged_cn.append(merged)
    else:
        for group_rows in installed_groups.values():
            game_path = str(group_rows[0]["game"])
            actual_srv = channels_swap.inspect(Path(game_path), source_dir=source_dir)["current"]
            desired_key = channels_swap.SERVER_TO_REGION.get(actual_srv or "", "")
            primary = next((r for r in group_rows if r["key"] == desired_key), group_rows[0])
            merged = _apply_actual_channel(primary, game_path)
            merged["launchers"] = [_launcher_entry(r) for r in group_rows if r.get("root")]
            merged_cn.append(merged)

    out_rows: list[dict] = []
    inserted = False
    for row in rows:
        if _group(str(row.get("key") or "")) == "cn":
            if not inserted:
                out_rows.extend(merged_cn)
                inserted = True
        else:
            out_rows.append(row)
    return out_rows


def detect_all(payload: dict | None = None) -> dict:
    out = Path((payload or {}).get("out") or paths.default_data_dir())
    rows = _merge_cn_rows(_install_rows(), out / "cn_sources")
    installers = find_installers()
    defaults: dict[str, str] = {}
    base = next((row for row in rows if row["installed"]), None)
    if base is not None:
        # 未安装的目标区默认放在源区所在盘的根级目录，和 CLI 的推导保持一致
        root = Path(base["game"]).parent.parent
        for region in regions.load():
            # 国服与哔哩哔哩服用同一个目录名，无法按「源区同级」推导，必须手填
            if region.key in ("cn", "bili") or not region.folder:
                continue
            if region.key != base["key"]:
                defaults[region.key] = str(root / region.folder)

    def decorate(row: dict) -> dict:
        group = _group(row["key"])
        row["installer"] = installers.get(row["key"]) or installers.get(group) or ""
        row["variants"] = _variants_for(row["key"])
        row.setdefault("launchers", [])
        if row.get("installed") and row.get("game"):
            gdir = Path(row["game"])
            row["local_version"] = _read_local_version(gdir, str(row.get("kind") or ""))
            row["quick_dirs"] = _quick_dirs_for(gdir)
        else:
            row["local_version"] = ""
            row["quick_dirs"] = []
        return row

    for row in rows:
        decorate(row)
    for key in ("cn", "global", "jp"):
        if any(_group(row["key"]) == key for row in rows):
            continue
        region = regions.find(key)
        if region is not None:
            rows.append(decorate({
                "key": region.key, "label": region.label, "root": "",
                "game": "", "installed": False, "kind": region.kind,
                "homepage": region.homepage,
            }))
    from . import jobs

    legacy = paths.find_legacy_out(out)
    version_changes = _check_version_changes(rows, out)
    return {
        "version": __version__,
        "user_home": str(Path.home()),
        "data_dir": str(out.resolve()),
        "legacy_out": str(legacy) if legacy else "",
        "active_job": jobs.active_job(),
        "installs": rows,
        "defaults": defaults,
        "installers": installers,
        "version_changes": version_changes,
    }


def prepare(payload: dict) -> dict:
    """校验参数、准备清单并生成计划，返回带 Path 与 rows 的内部结构。"""
    base_key = str(payload.get("base") or "")
    target_key = str(payload.get("target") or "")
    if not base_key or not target_key:
        raise ValueError("先选择源区和目标区")
    if base_key == target_key:
        raise ValueError("源区和目标区不能相同")

    base_region = regions.find(base_key)
    target_region = regions.find(target_key)
    if target_region is None:
        raise ValueError(f"区服表里没有 {target_key}")


    base_dir = _game_dir(base_key)
    if base_dir is None:
        raise ValueError("源区还没有装好的游戏目录")

    out = Path(payload.get("out") or paths.default_data_dir())
    force = bool(payload.get("force"))
    target_dir = Path(payload["target_dir"]) if payload.get("target_dir") else None
    if target_dir is None:
        installed_dir = _game_dir(target_key)
        if installed_dir is not None:
            # 目标区已装好时用它的实际目录，不能按默认路径重新推
            target_dir = installed_dir
        elif target_region.key in ("cn", "bili"):
            # 两者共用 AzurPromilia_Game 目录名，各有独立启动器，不能自动推路径
            raise ValueError(
                f"{target_region.label}需要独立安装它自己的启动器，"
                "并手动填写启动器生成的游戏目录"
            )
        elif target_region.folder:
            target_dir = base_dir.parent.parent / target_region.folder
        else:
            raise ValueError("目标区没有配置目录名，请手动填写目标目录")

    plan.validate_dirs(base_dir, target_dir)

    notes: list[str] = []
    try:
        base_man, lines = _manifest_for(base_key, out, force)
    except ValueError:
        if base_key not in ("cn", "bili"):
            raise
        sibling = "bili" if base_key == "cn" else "cn"
        if _api_for(sibling) is None:
            raise
        base_man, lines = _manifest_for(sibling, out, force)
    notes += lines
    target_man, lines = _manifest_for(target_key, out, force)
    notes += lines
    if target_region.kind == "yostar":
        notes.append("日服需要本机装过日服启动器（读取签名盐），CRC64 校验需要 7-Zip")

    workers = fetch.parse_workers(
        payload.get("workers") if payload.get("workers") not in (None, "") else payload.get("jobs"),
        default=fetch.DEFAULT_WORKERS,
    )
    max_bps = fetch.parse_max_bps(payload.get("limit_mbps"), payload.get("max_bps"))

    reinstall = bool(payload.get("reinstall"))
    # 只按双方启动器清单比对，不传 local_dir，避免扫描或硬链接源区里的热更新/清单外文件
    rows, stats = plan.build(
        base_man, target_man,
        local_dir=None,
        base_dir=base_dir,
        cache=out / "cache" / "crc64.json",
        existing=None if reinstall else (target_dir if target_dir.exists() else None),
    )
    return {
        "base_key": base_key,
        "base_label": base_region.label if base_region else base_key,
        "base_dir": base_dir,
        "target_key": target_key,
        "target_label": target_region.label,
        "target_dir": target_dir,
        "base_man": base_man,
        "target_man": target_man,
        "rows": rows,
        "stats": stats,
        "notes": notes,
        "reinstall": reinstall,
        "out": out,
        "jobs": workers,
        "workers": workers,
        "max_bps": max_bps,
        "sample": int(payload.get("sample") or 20),
    }


def plan_preview(payload: dict) -> dict:
    p = prepare(payload)
    base_dir = p["base_dir"]
    target_dir = p["target_dir"]
    rows = p["rows"]
    target_man = p["target_man"]
    stats = p["stats"]
    notes = list(p["notes"])

    need = stats.download_bytes if p["reinstall"] else preflight.pending_bytes(rows, target_dir)
    env_ok, items = preflight.run(
        base=base_dir, target=target_dir, need_bytes=need,
        manifest=target_man, probe_links=False,
    )


    plan_id = plans.put(p) if env_ok else ""
    return {
        "plan_id": plan_id,
        "base": {"key": p["base_key"], "label": p["base_label"], "game": str(base_dir)},
        "target": {"key": p["target_key"], "label": p["target_label"], "dir": str(target_dir)},
        "target_exists": target_dir.exists(),
        "stats": {
            "link_files": stats.link_files,
            "link_bytes": stats.link_bytes,
            "reuse_files": stats.reuse_files,
            "reuse_bytes": stats.reuse_bytes,
            "ready_files": stats.ready_files,
            "ready_bytes": stats.ready_bytes,
            "download_files": stats.download_files,
            "download_bytes": stats.download_bytes,
            "total_bytes": int(target_man.get("total_size") or 0),
        },
        "need_bytes": need,
        "env_ok": env_ok,
        "env": [{"name": i.name, "status": i.status, "detail": i.detail} for i in items],

        "notes": notes,
    }



_PICK_DIR_SCRIPT = (
    "$ErrorActionPreference = 'Stop';"
    "Add-Type -AssemblyName System.Windows.Forms;"
    "[System.Windows.Forms.Application]::EnableVisualStyles();"
    "$owner = New-Object System.Windows.Forms.Form;"
    "$owner.StartPosition = 'CenterScreen';"
    "$owner.ShowInTaskbar = $true;"
    "$owner.Opacity = 0;"
    "$owner.TopMost = $true;"
    "$owner.Size = New-Object System.Drawing.Size(1, 1);"
    "try {"
    "  $owner.Show();"
    "  $owner.Activate();"
    "  $dlg = New-Object System.Windows.Forms.FolderBrowserDialog;"
    "  $dlg.ShowNewFolderButton = $true;"
    "  if ($env:AZP_PICK_TITLE) { $dlg.Description = $env:AZP_PICK_TITLE };"
    "  if ($env:AZP_PICK_INITIAL -and (Test-Path -LiteralPath $env:AZP_PICK_INITIAL -PathType Container)) {"
    "    $dlg.SelectedPath = $env:AZP_PICK_INITIAL"
    "  };"
    "  $res = $dlg.ShowDialog($owner);"
    "  if ($res -eq [System.Windows.Forms.DialogResult]::OK) {"
    "    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false);"
    "    [Console]::Out.Write($dlg.SelectedPath)"
    "  }"
    "} finally {"
    "  $owner.Dispose()"
    "}"
)

_PICK_LOCK = threading.Lock()
_ACTIVE_PICK_HWND = 0


class _PickDialogBusyError(RuntimeError):
    """已有目录选择弹窗处于打开状态。"""


def _resolve_initial_dir(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    try:
        current = Path(text)
        if current.is_file():
            current = current.parent
        while not current.is_dir():
            parent = current.parent
            if parent == current:
                return ""
            current = parent
        return str(current)
    except OSError:
        return ""


def _raise_win32_window(hwnd: int) -> None:
    if os.name != "nt" or not hwnd:
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    kernel32 = ctypes.WinDLL("kernel32")
    HWND_TOPMOST = ctypes.c_void_p(-1)
    HWND_NOTOPMOST = ctypes.c_void_p(-2)
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_SHOWWINDOW = 0x0040
    SWP_NOACTIVATE = 0x0010
    SW_RESTORE = 9

    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetWindowPos(
            hwnd, HWND_TOPMOST, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
        )
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and cur_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        if user32.GetForegroundWindow() == hwnd:
            user32.SetWindowPos(
                hwnd, HWND_NOTOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
    except OSError:
        pass


def _run_pick_dir_dialog_native(initial: str, title: str, timeout: float = 180.0) -> tuple[bool, str]:
    """通过 Windows 原生 COM IFileOpenDialog (FOS_PICKFOLDERS) 选择目录。"""
    import ctypes
    from ctypes import wintypes

    global _ACTIVE_PICK_HWND

    COINIT_APARTMENTTHREADED = 0x2
    COINIT_DISABLE_OLE1DDE = 0x4
    CLSCTX_INPROC_SERVER = 0x1
    FOS_NOCHANGEDIR = 0x00000008
    FOS_PICKFOLDERS = 0x00000020
    FOS_FORCEFILESYSTEM = 0x00000040
    FOS_PATHMUSTEXIST = 0x00000800
    SIGDN_FILESYSPATH = 0x80058000
    HRESULT_ERROR_CANCELLED = -2147023673  # 0x800704C7
    GW_OWNER = 4
    WM_CLOSE = 0x0010

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    ole32 = ctypes.WinDLL("ole32")
    shell32 = ctypes.WinDLL("shell32")
    user32 = ctypes.WinDLL("user32")
    kernel32 = ctypes.WinDLL("kernel32")

    ole32.CLSIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(GUID)]
    ole32.CLSIDFromString.restype = ctypes.c_long
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumThreadWindows.argtypes = [wintypes.DWORD, enum_proc_type, wintypes.LPARAM]
    user32.EnumThreadWindows.restype = wintypes.BOOL

    def _make_guid(text: str) -> GUID:
        g = GUID()
        hr = ole32.CLSIDFromString(text, ctypes.byref(g))
        if hr < 0:
            raise OSError(f"CLSIDFromString failed: 0x{hr & 0xFFFFFFFF:08X}")
        return g

    def _vcall(ptr: ctypes.c_void_p, index: int, restype, *argtypes):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
        return lambda *args: fn(ptr, *args)

    def _release(ptr: ctypes.c_void_p) -> None:
        if ptr and ptr.value:
            _vcall(ptr, 2, wintypes.ULONG)()
            ptr.value = None

    result_box: dict[str, object] = {}
    stop_focus = threading.Event()
    hwnd_box = [0]

    def _watch_and_focus(tid: int) -> None:
        deadline = time.monotonic() + 4.0
        while not stop_focus.is_set() and time.monotonic() < deadline:
            found = [0]

            def _cb(hwnd, _lparam):
                if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, GW_OWNER):
                    found[0] = int(hwnd)
                    return False
                return True

            user32.EnumThreadWindows(tid, enum_proc_type(_cb), 0)
            if found[0]:
                global _ACTIVE_PICK_HWND
                hwnd_box[0] = found[0]
                _ACTIVE_PICK_HWND = found[0]
                _raise_win32_window(found[0])
                return
            stop_focus.wait(0.03)

    def _worker() -> None:
        hr_init = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE)
        need_uninit = hr_init in (0, 1)
        if hr_init < 0 and hr_init != -2147417850:  # RPC_E_CHANGED_MODE
            result_box["error"] = RuntimeError(f"COM 初始化失败 (0x{hr_init & 0xFFFFFFFF:08X})")
            return
        dlg = ctypes.c_void_p()
        psi_init = ctypes.c_void_p()
        psi_res = ctypes.c_void_p()
        focus_thread: threading.Thread | None = None
        try:
            clsid = _make_guid("{DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7}")
            iid_dlg = _make_guid("{42f85136-db7e-439c-85f1-e4075d135fc8}")
            iid_item = _make_guid("{43826d1e-e718-42ee-bc55-a1e261c37bfe}")

            hr = ole32.CoCreateInstance(
                ctypes.byref(clsid), None, CLSCTX_INPROC_SERVER,
                ctypes.byref(iid_dlg), ctypes.byref(dlg),
            )
            if hr < 0 or not dlg.value:
                raise RuntimeError(f"创建系统目录选择器失败 (0x{hr & 0xFFFFFFFF:08X})")

            opts = wintypes.DWORD(0)
            hr = _vcall(dlg, 10, ctypes.c_long, ctypes.POINTER(wintypes.DWORD))(ctypes.byref(opts))
            if hr < 0:
                raise RuntimeError(f"读取选择器选项失败 (0x{hr & 0xFFFFFFFF:08X})")
            new_opts = (
                opts.value
                | FOS_PICKFOLDERS
                | FOS_FORCEFILESYSTEM
                | FOS_NOCHANGEDIR
                | FOS_PATHMUSTEXIST
            )
            hr = _vcall(dlg, 9, ctypes.c_long, wintypes.DWORD)(new_opts)
            if hr < 0:
                raise RuntimeError(f"设置选择器选项失败 (0x{hr & 0xFFFFFFFF:08X})")

            if title:
                _vcall(dlg, 17, ctypes.c_long, wintypes.LPCWSTR)(title)
            if initial and _safe_is_dir(Path(initial)):
                hr_item = shell32.SHCreateItemFromParsingName(
                    initial, None, ctypes.byref(iid_item), ctypes.byref(psi_init),
                )
                if hr_item >= 0 and psi_init.value:
                    _vcall(dlg, 12, ctypes.c_long, ctypes.c_void_p)(psi_init)
                    _vcall(dlg, 11, ctypes.c_long, ctypes.c_void_p)(psi_init)

            tid = int(kernel32.GetCurrentThreadId())
            focus_thread = threading.Thread(target=_watch_and_focus, args=(tid,), daemon=True)
            focus_thread.start()

            hr = _vcall(dlg, 3, ctypes.c_long, wintypes.HWND)(0)
            if hr == HRESULT_ERROR_CANCELLED:
                result_box["value"] = (True, "")
                return
            if hr < 0:
                raise RuntimeError(f"显示目录选择窗口失败 (0x{hr & 0xFFFFFFFF:08X})")

            hr = _vcall(dlg, 20, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(psi_res))
            if hr < 0 or not psi_res.value:
                result_box["value"] = (True, "")
                return

            psz = ctypes.c_void_p()
            hr = _vcall(
                psi_res, 5, ctypes.c_long, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
            )(SIGDN_FILESYSPATH, ctypes.byref(psz))
            if hr < 0 or not psz.value:
                raise RuntimeError(f"读取选中目录失败 (0x{hr & 0xFFFFFFFF:08X})")
            try:
                picked = ctypes.wstring_at(psz.value).strip()
            finally:
                ole32.CoTaskMemFree(psz)
            result_box["value"] = (False, picked) if picked else (True, "")
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc
        finally:
            stop_focus.set()
            if focus_thread is not None:
                focus_thread.join(timeout=0.5)
            _release(psi_res)
            _release(psi_init)
            _release(dlg)
            if need_uninit:
                ole32.CoUninitialize()

    if not _PICK_LOCK.acquire(blocking=False):
        if _ACTIVE_PICK_HWND:
            _raise_win32_window(_ACTIVE_PICK_HWND)
        raise _PickDialogBusyError("目录选择窗口已打开，请先完成或关闭当前窗口")
    try:
        worker = threading.Thread(target=_worker, name="azp-pick-dir", daemon=True)
        worker.start()
        worker.join(timeout=timeout)
        if worker.is_alive():
            if hwnd_box[0]:
                try:
                    user32.PostMessageW(hwnd_box[0], WM_CLOSE, 0, 0)
                except OSError:
                    pass
            return True, ""
        if "error" in result_box:
            raise result_box["error"]  # type: ignore[misc]
        return result_box.get("value", (True, ""))  # type: ignore[return-value]
    finally:
        _ACTIVE_PICK_HWND = 0
        _PICK_LOCK.release()


def _powershell_exe() -> str:
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    full = Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(full) if _safe_is_file(full) else "powershell.exe"


def _run_pick_dir_dialog_powershell(initial: str, title: str, timeout: float = 180.0) -> tuple[bool, str]:
    env = dict(os.environ)
    for key in ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL", "_PYI_ARCHIVE_FILE"):
        env.pop(key, None)
    env["AZP_PICK_INITIAL"] = initial
    env["AZP_PICK_TITLE"] = title
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [_powershell_exe(), "-NoProfile", "-NonInteractive", "-STA", "-Command", _PICK_DIR_SCRIPT],
            env=env,
            capture_output=True,
            timeout=timeout,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        return True, ""
    except FileNotFoundError as exc:
        raise RuntimeError("未找到 PowerShell，无法打开原生目录选择窗口") from exc
    if proc.returncode != 0:
        raw_err = proc.stderr or b""
        try:
            err = raw_err.decode("utf-8").strip()
        except UnicodeDecodeError:
            err = raw_err.decode("mbcs", errors="replace").strip()
        raise RuntimeError(f"打开目录选择窗口失败：{err or proc.returncode}")
    picked = proc.stdout.decode("utf-8", errors="replace").strip()
    if not picked:
        return True, ""
    return False, picked


def _run_pick_dir_dialog(initial: str, title: str, timeout: float = 180.0) -> tuple[bool, str]:
    if os.name != "nt":
        raise RuntimeError("当前系统不支持原生目录选择弹窗")
    try:
        return _run_pick_dir_dialog_native(initial, title, timeout=timeout)
    except _PickDialogBusyError:
        raise
    except Exception:  # noqa: BLE001
        return _run_pick_dir_dialog_powershell(initial, title, timeout=timeout)


def pick_dir(payload: dict | None = None) -> dict:
    """弹出系统原生文件夹选择框；用户取消时返回 cancelled=True。"""
    data = payload or {}
    initial = _resolve_initial_dir(str(data.get("initial") or ""))
    title = str(data.get("title") or "选择文件夹").strip()[:120] or "选择文件夹"
    cancelled, picked = _run_pick_dir_dialog(initial, title)
    return {"cancelled": cancelled, "path": "" if cancelled else picked}


def open_path(payload: dict) -> dict:
    path = payload.get("path") or ""
    if not path:
        raise ValueError("路径为空")
    target = Path(path)
    if not target.exists():
        raise ValueError(f"目录不存在：{target}")
    if not target.is_dir():
        raise ValueError(f"只能打开目录：{target}")
    os.startfile(str(target))  # type: ignore[attr-defined]
    return {"path": str(target)}


def open_data_dir(payload: dict | None = None) -> dict:
    out = Path((payload or {}).get("out") or paths.default_data_dir())
    out.mkdir(parents=True, exist_ok=True)
    os.startfile(str(out))  # type: ignore[attr-defined]
    return {"path": str(out.resolve())}


def migrate_out(payload: dict | None = None) -> dict:
    """将程序旁检测到的旧版 out/ 目录迁移到新的默认数据目录。"""
    from . import jobs

    with jobs.migration_guard():
        out = Path((payload or {}).get("out") or paths.default_data_dir())
        legacy = paths.find_legacy_out(out)
        if legacy is None:
            return {
                "source": "",
                "dest": str(out.resolve()),
                "moved": 0,
                "skipped": 0,
                "errors": [],
                "removed_source": False,
            }
        return paths.migrate_legacy_out(legacy, out)

OFFICIAL_HOSTS = (
    "azurpromilia.manjuu.com",
    "azurpromilia.jimi-global.com",
    "azurpromilia.jp",
)


def open_url(payload: dict) -> dict:
    url = str(payload.get("url") or "")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in OFFICIAL_HOSTS:
        raise ValueError("只允许打开官方下载页")
    webbrowser.open(url)
    return {"url": url}


def open_installer(payload: dict) -> dict:
    raw = str(payload.get("path") or "")
    allowed = set(find_installers().values())
    if raw not in allowed:
        raise ValueError("只允许打开检测到的启动器安装包")
    os.startfile(raw)  # type: ignore[attr-defined]
    return {"path": raw}


MANJUU_LAUNCH_ARGS = ("-start=azurpromilia_launcher",)
_LAUNCH_LOCK = threading.Lock()
_LAUNCHED_PROC: subprocess.Popen | None = None
_LAUNCHED_NAME = ""
_LAUNCH_COOLDOWN_UNTIL = 0.0


_KNOWN_GAME_EXES = {"azurpromilia.exe", "azurpromiliajp.exe"}


def _detected_game_exes() -> set[str]:
    names = set(_KNOWN_GAME_EXES)
    if _LAUNCHED_NAME:
        names.add(_LAUNCHED_NAME.lower())
    try:
        for row in _install_rows():
            if not row.get("installed") or not row.get("game"):
                continue
            gdir = Path(row["game"])
            if not gdir.is_dir():
                continue
            for cand in ("AzurPromilia.exe", "AzurPromiliaJP.exe"):
                if (gdir / cand).is_file():
                    names.add(cand.lower())
            cfg_path = gdir / "game-launcher-config.json"
            if cfg_path.is_file():
                try:
                    entry = str(json.loads(cfg_path.read_text("utf-8")).get("name") or "").strip()
                    if entry:
                        if not entry.lower().endswith(".exe"):
                            entry += ".exe"
                        names.add(entry.lower())
                except (OSError, ValueError):
                    pass
    except Exception:  # noqa: BLE001
        pass
    return names


def _is_game_exe_name(name: str, known: set[str]) -> bool:
    low = str(name or "").strip().lower()
    if not low.endswith(".exe"):
        return False
    if any(tok in low for tok in ("launcher", "installer", "setup")):
        return False
    return low in known


def _running_game_exes() -> list[str]:
    known = _detected_game_exes()
    return [
        name for name in preflight.running_games()
        if _is_game_exe_name(name, known)
    ]


def _active_game_names() -> list[str]:
    global _LAUNCHED_PROC, _LAUNCHED_NAME
    names: list[str] = []
    seen: set[str] = set()
    if _LAUNCHED_PROC is not None:
        if _LAUNCHED_PROC.poll() is None:
            name = _LAUNCHED_NAME or "game.exe"
            names.append(name)
            seen.add(name.lower())
        else:
            _LAUNCHED_PROC = None
            _LAUNCHED_NAME = ""
    for proc_name in _running_game_exes():
        if proc_name.lower() not in seen:
            names.append(proc_name)
            seen.add(proc_name.lower())
    if not names and time.monotonic() < _LAUNCH_COOLDOWN_UNTIL:
        names.append(_LAUNCHED_NAME or "game.exe")
    return names


def launch_status(payload: dict | None = None) -> dict:
    """查询当前是否已有游戏进程在运行，用于前端逻辑禁用重复/多区启动。"""
    names = _active_game_names()
    return {"running": bool(names), "games": names}


def _taskkill_force(image_names: list[str]) -> tuple[int, str]:
    if os.name != "nt" or not image_names:
        return 0, ""
    cmd = ["taskkill", "/F", "/T"]
    for name in image_names:
        cmd += ["/IM", name]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        err = (proc.stderr or proc.stdout or b"").decode("mbcs", errors="replace").strip()
        return int(proc.returncode), err
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def _taskkill_elevated(image_names: list[str]) -> bool:
    """当普通权限 taskkill 被拒绝时，立即走系统标准 UAC 提权执行 taskkill。"""
    if os.name != "nt" or not image_names:
        return False
    import ctypes

    args = ["/F", "/T"]
    for name in image_names:
        args += ["/IM", name]
    params = subprocess.list2cmdline(args)
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "taskkill.exe", params, None, 0)
    return rc > 32


def _remaining_targets(proc: subprocess.Popen | None, launched_name: str) -> list[str]:
    still: list[str] = []
    seen: set[str] = set()
    if proc is not None and proc.poll() is None:
        name = launched_name or "game.exe"
        still.append(name)
        seen.add(name.lower())
    for name in _running_game_exes():
        if name.lower() not in seen:
            still.append(name)
            seen.add(name.lower())
    return still


def _stop_game_processes(targets: list[str], proc: subprocess.Popen | None,
                         launched_name: str) -> tuple[list[str], str]:
    # 1) 直接尝试普通权限强制结束；成功则无需弹 UAC
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
    code, err = _taskkill_force(targets)
    if code == 0:
        for _ in range(5):
            still = _remaining_targets(proc, launched_name)
            if not still:
                return [], ""
            time.sleep(0.1)

    # 2) 普通权限失败（如游戏为管理员权限）时零等待直接弹 UAC 提权结束
    still = _remaining_targets(proc, launched_name)
    if not still:
        return [], ""
    if not _taskkill_elevated(still):
        return still, "已取消 UAC 授权或权限不足"
    for _ in range(15):
        still = _remaining_targets(proc, launched_name)
        if not still:
            return [], ""
        time.sleep(0.15)
    return _remaining_targets(proc, launched_name), err


def stop_game(payload: dict | None = None) -> dict:
    """结束当前运行中的游戏进程（仅针对已识别的游戏本体进程，不碰其他程序）。"""
    global _LAUNCHED_PROC, _LAUNCHED_NAME, _LAUNCH_COOLDOWN_UNTIL
    if not _LAUNCH_LOCK.acquire(blocking=False):
        raise ValueError("正在启动或停止游戏，请稍候")
    try:
        targets = _remaining_targets(_LAUNCHED_PROC, _LAUNCHED_NAME)
        if not targets:
            _LAUNCHED_PROC = None
            _LAUNCHED_NAME = ""
            _LAUNCH_COOLDOWN_UNTIL = 0.0
            return {"stopped": [], "running": False}
        still, detail = _stop_game_processes(targets, _LAUNCHED_PROC, _LAUNCHED_NAME)
        if still:
            reason = f"（{detail}）" if detail else ""
            raise RuntimeError(
                f"无法结束游戏进程（{', '.join(still)}）{reason}，可能受反作弊/系统保护，请在游戏内退出"
            )
        _LAUNCHED_PROC = None
        _LAUNCHED_NAME = ""
        _LAUNCH_COOLDOWN_UNTIL = 0.0
        return {"stopped": targets, "running": False}
    finally:
        _LAUNCH_LOCK.release()


def _safe_exe_in(game_dir: Path, name: str) -> Path | None:
    text = str(name or "").strip().replace("\\", "/")
    if not text or "/" in text or text in (".", ".."):
        return None
    if not text.lower().endswith(".exe"):
        text += ".exe"
    root = game_dir.resolve()
    cand = (root / text).resolve()
    if cand.parent != root or not cand.is_file():
        return None
    return cand


def _resolve_launch_command(row: dict, game_dir: Path, out: Path) -> tuple[Path, list[str]]:
    key = str(row.get("key") or "")
    kind = str(row.get("kind") or "")
    cached_man = manifest.read_cache(out / key / "manifest.json") if key else None

    if kind == "yostar" or key == "jp":
        exe: Path | None = None
        args: list[str] = []
        cfg_path = game_dir / "game-launcher-config.json"
        if cfg_path.is_file():
            try:
                cfg = json.loads(cfg_path.read_text("utf-8"))
                exe = _safe_exe_in(game_dir, str(cfg.get("name") or ""))
                raw_params = cfg.get("params")
                if isinstance(raw_params, list):
                    args = [str(x) for x in raw_params if str(x).strip()]
            except (OSError, ValueError):
                pass
        if exe is None and cached_man:
            exe = _safe_exe_in(game_dir, str(cached_man.get("launch_entry") or ""))
        if not args and cached_man and isinstance(cached_man.get("launch_params"), list):
            args = [str(x) for x in cached_man["launch_params"] if str(x).strip()]
        if exe is None:
            exe = _safe_exe_in(game_dir, "AzurPromiliaJP.exe")
        if exe is None:
            raise ValueError(f"在 {game_dir} 下找不到日服游戏可执行文件")
        return exe, args

    exe = None
    if cached_man:
        exe = _safe_exe_in(game_dir, str(cached_man.get("launch_entry") or ""))
    if exe is None:
        exe = _safe_exe_in(game_dir, "AzurPromilia.exe")
    if exe is None:
        raise ValueError(f"在 {game_dir} 下找不到游戏可执行文件 AzurPromilia.exe")
    return exe, list(MANJUU_LAUNCH_ARGS)


def _spawn_detached(exe: Path, args: list[str], cwd: Path) -> tuple[int, subprocess.Popen | None]:
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        proc = subprocess.Popen(
            [str(exe), *args],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        return int(proc.pid), proc
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 740:
            import ctypes

            params = subprocess.list2cmdline(args) if args else None
            rc = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", str(exe), params, str(cwd), 1
            )
            if rc <= 32:
                raise RuntimeError("已取消启动或管理员权限不足") from None
            return 0, None
        raise


def parse_launch_options(raw: object) -> list[str]:
    """解析并校验 Unity 启动参数（无边框、分辨率、自定义附加参数）。"""
    if not isinstance(raw, dict):
        return []
    extra: list[str] = []
    if raw.get("popupwindow"):
        extra.append("-popupwindow")
    if raw.get("custom_resolution"):
        try:
            width = int(raw.get("width") or 0)
            height = int(raw.get("height") or 0)
        except (TypeError, ValueError):
            raise ValueError("自定义分辨率必须是整数") from None
        if not (640 <= width <= 7680 and 480 <= height <= 4320):
            raise ValueError("分辨率需在 640×480 到 7680×4320 之间")
        extra.extend(["-screen-width", str(width), "-screen-height", str(height)])
    raw_extra = str(raw.get("extra_args") or "").strip()
    if raw_extra:
        if any(ch in raw_extra for ch in ("\r", "\n", "\x00")):
            raise ValueError("附加参数不能包含换行或控制字符")
        try:
            tokens = shlex.split(raw_extra, posix=False)
        except ValueError as exc:
            raise ValueError(f"附加参数引号不匹配：{exc}") from None
        if len(tokens) > 12:
            raise ValueError("附加参数最多 12 项")
        for tok in tokens:
            cleaned = tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] == '"' else tok
            if len(cleaned) > 128:
                raise ValueError("单项附加参数不能超过 128 个字符")
            if cleaned:
                extra.append(cleaned)
    return extra


def launch_game(payload: dict) -> dict:
    """免启动器直接启动已安装的游戏客户端（仅拉起官方 exe 与参数，不注入进程）。"""
    global _LAUNCHED_PROC, _LAUNCHED_NAME, _LAUNCH_COOLDOWN_UNTIL
    from . import jobs

    if not _LAUNCH_LOCK.acquire(blocking=False):
        raise ValueError("正在启动游戏，请勿重复点击")
    try:
        if jobs.is_running():
            raise ValueError("当前有任务正在运行，请等待完成后再启动游戏")
        raw = str(payload.get("target") or "").strip()
        if not raw:
            raise ValueError("请先选择要启动的游戏目录")
        target = Path(raw).resolve()
        matched = None
        for row in _install_rows():
            if row.get("installed") and row.get("game"):
                try:
                    if Path(row["game"]).resolve() == target:
                        matched = row
                        break
                except OSError:
                    continue
        if matched is None:
            raise ValueError("只允许启动检测到的已安装客户端目录")

        running = _active_game_names()
        if running:
            raise ValueError(f"检测到游戏正在运行（{', '.join(running)}），不能同时启动多个区")

        out = Path(payload.get("out") or paths.default_data_dir())
        exe, args = _resolve_launch_command(matched, target, out)
        for opt in parse_launch_options(payload.get("launch_options")):
            if opt == "-popupwindow" and "-popupwindow" in args:
                continue
            args.append(opt)
        pid, proc = _spawn_detached(exe, args, target)
        _LAUNCHED_PROC = proc
        _LAUNCHED_NAME = exe.name
        _LAUNCH_COOLDOWN_UNTIL = time.monotonic() + (5.0 if proc is None else 2.0)
        return {
            "key": matched.get("key") or "",
            "label": matched.get("label") or "",
            "exe": str(exe),
            "args": args,
            "pid": pid,
            "running": True,
        }
    finally:
        _LAUNCH_LOCK.release()


def channel_info(payload: dict) -> dict:
    """当前客户端的渠道（官服 / B 服）、一致性校验结果、已有渠道源与已装启动器状态。"""
    raw = str(payload.get("target") or "").strip()
    if not raw:
        raise ValueError("没有指定目录")
    root = Path(raw)
    source_dir = Path(payload["out"]) / "cn_sources" if payload.get("out") else channels_swap.SOURCE_DIR
    info = channels_swap.inspect(root, source_dir=source_dir)
    current = info["current"]
    launchers = {
        "official": _api_for("cn") is not None,
        "bilibili": _api_for("bili") is not None,
    }
    return {
        "target": raw,
        "current": current,
        "current_label": channels_swap.LABELS.get(current or "", ""),
        "consistent": info["consistent"],
        "mismatch": info["mismatch"],
        "sources": channels_swap.sources(source_dir),
        "launchers": launchers,
        "labels": channels_swap.LABELS,
    }


def _profiles_dir(payload: dict | None) -> Path:
    out = Path((payload or {}).get("out") or paths.default_data_dir())
    return out / "profiles"


def _profile_game_dir(region: str, payload: dict) -> Path | None:
    raw = str(payload.get("target") or "").strip()
    if raw:
        cand = Path(raw)
        if cand.is_dir():
            return cand
    found = _game_dir(region)
    if found is not None:
        return found
    if region == "cn":
        return _game_dir("bili")
    return None


def profiles_list(payload: dict) -> dict:
    region = profiles.normalize_region(str(payload.get("region") or "cn"))
    game_dir = _profile_game_dir(region, payload)
    items = profiles.list_profiles(region, _profiles_dir(payload))
    return {
        "region": region,
        "reg_key": profiles.reg_key_for(region, game_dir=game_dir),
        "profiles": items,
    }


def profile_save(payload: dict) -> dict:
    region = profiles.normalize_region(str(payload.get("region") or "cn"))
    name = str(payload.get("name") or "").strip()
    pdir = _profiles_dir(payload)
    game_dir = _profile_game_dir(region, payload)
    saved = profiles.save_profile(region, name, pdir, game_dir=game_dir)
    return {
        "region": region,
        "name": saved.stem,
        "profiles": profiles.list_profiles(region, pdir),
    }


def profile_apply(payload: dict) -> dict:
    from . import jobs

    if not _LAUNCH_LOCK.acquire(blocking=False):
        raise ValueError("正在启动游戏，请勿重复点击")
    try:
        if jobs.is_running():
            raise ValueError("当前有任务正在运行，请等待完成后再切换配置快照")
        running = _active_game_names()
        if running:
            raise ValueError(f"检测到游戏正在运行（{', '.join(running)}），请先停止游戏后再切换配置快照")
        region = profiles.normalize_region(str(payload.get("region") or "cn"))
        name = str(payload.get("name") or "").strip()
        pdir = _profiles_dir(payload)
        game_dir = _profile_game_dir(region, payload)
        applied = profiles.apply_profile(region, name, pdir, game_dir=game_dir)
        return {
            "region": region,
            "name": applied.stem,
        }
    finally:
        _LAUNCH_LOCK.release()


def profile_delete(payload: dict) -> dict:
    region = profiles.normalize_region(str(payload.get("region") or "cn"))
    name = str(payload.get("name") or "").strip()
    pdir = _profiles_dir(payload)
    profiles.delete_profile(region, name, pdir)
    return {
        "region": region,
        "name": name,
        "profiles": profiles.list_profiles(region, pdir),
    }

def regions_info(payload: dict | None = None) -> dict:
    return {"regions": [
        {"key": r.key, "label": r.label, "app_id": r.app_id, "folder": r.folder,
         "homepage": r.homepage, "ready": r.ready, "source": r.source}
        for r in regions.load()
    ]}


def journal_list(payload: dict) -> dict:
    raw = str(payload.get("target") or "").strip()
    if not raw:
        raise ValueError("没有指定目录")
    target = Path(raw)
    if not target.exists():
        return {"target": raw, "entries": []}
    jdir = Path(payload["out"]) / "journal" if payload.get("out") else None
    entries = []
    for path in reversed(journal.available(target, journal_dir=jdir)):
        try:
            data = journal.load(path)
        except (OSError, ValueError):
            continue
        created = data.get("created") or []
        backups = data.get("backups") or []
        entries.append({
            "id": path.name,
            "cmd": str(data.get("cmd") or ""),
            "time": float(data.get("time") or 0),
            "created_files": len(created),
            "created_bytes": sum(int(i.get("size") or 0) for i in created),
            "backup_files": len(backups),
        })
        if len(entries) >= 50:
            break
    return {"target": raw, "entries": entries}


def journal_clean_preview(payload: dict) -> dict:
    """预览按范围将要清理的账本与关联覆盖备份数量（只读，不删文件）。"""
    scope = str(payload.get("scope") or "invalid").strip().lower()
    raw_target = str(payload.get("target") or "").strip()
    ident = str(payload.get("id") or "").strip() or None
    jdir = Path(payload["out"]) / "journal" if payload.get("out") else None
    bdir = Path(payload["out"]) / "backup" if payload.get("out") else None
    res = journal.clean(
        scope,
        target=Path(raw_target) if (scope == "target" and raw_target) else None,
        ident=ident if scope == "id" else None,
        journal_dir=jdir,
        backup_dir=bdir,
        dry=True,
    )
    return {
        "scope": res["scope"],
        "matched": res["matched"],
        "backups_matched": res["backups_matched"],
        "channel_backups_matched": res["channel_backups_matched"],
        "bytes": res["bytes"],
        "names": res["names"][:30],
    }


def network_config(payload: dict) -> dict:
    """读取或保存代理与 CDN 自动择优配置。"""
    out = Path(payload.get("out") or paths.default_data_dir())
    if payload.get("save") or "mode" in payload or "url" in payload or "auto_cdn" in payload:
        cur = network.load_config(out)
        mode = str(payload.get("mode") if "mode" in payload else cur["mode"])
        url = str(payload.get("url") if "url" in payload else cur["url"])
        auto_cdn = bool(payload.get("auto_cdn") if "auto_cdn" in payload else cur["auto_cdn"])
        cfg = network.save_config(out, mode=mode, url=url, auto_cdn=auto_cdn)
    else:
        cfg = network.load_config(out)
    return {
        "mode": cfg["mode"],
        "url": cfg["url"],
        "auto_cdn": cfg["auto_cdn"],
        "display_url": network.redact_proxy(str(cfg["url"])),
    }


def network_probe(payload: dict) -> dict:
    """测试当前（或临时传入的）代理连通性与各区候选 CDN 延迟。"""
    out = Path(payload.get("out") or paths.default_data_dir())
    if "mode" in payload or "url" in payload:
        mode, url = network.parse_proxy(
            str(payload.get("mode") or ""),
            str(payload.get("url") or ""),
        )
    else:
        cfg = network.load_config(out)
        mode, url = str(cfg["mode"]), str(cfg["url"])

    hosts: list[str] = []
    host_labels: dict[str, str] = {}
    region_filter = str(payload.get("region") or "").strip().lower()
    keys_to_check = [region_filter] if region_filter else ["cn", "global", "jp", "bili"]
    for key in keys_to_check:
        rdir = out / key
        man = manifest.read_cache(rdir / "manifest.json")
        for h in network.cdn_candidates(man, region_dir=rdir):
            if h not in hosts:
                hosts.append(h)
                host_labels[h] = key
    if not hosts:
        for reg in regions.load():
            for dom in reg.domains or []:
                for h in network.extract_cdn_hosts([dom]):
                    if h not in hosts:
                        hosts.append(h)
                        host_labels[h] = reg.key
        for h in network.extract_cdn_hosts([yostar.API]):
            if h not in hosts:
                hosts.append(h)
                host_labels[h] = "jp"

    results = network.probe_cdns(hosts[:8], timeout=5.0, proxy_override=(mode, url))
    for item in results:
        item["region"] = host_labels.get(item["host"], "")
    return {
        "mode": mode,
        "display_url": network.redact_proxy(url),
        "results": results,
    }


def create_shortcut(payload: dict) -> dict:
    """在桌面生成直启游戏快捷方式（可选联动注册表配置快照与 Unity 参数）。"""
    raw = str(payload.get("target") or "").strip()
    if not raw:
        raise ValueError("请先选择已安装的客户端目录")
    target = Path(raw).resolve()
    matched = None
    for row in _install_rows():
        if row.get("installed") and row.get("game"):
            try:
                if Path(row["game"]).resolve() == target:
                    matched = row
                    break
            except OSError:
                continue
    if matched is None:
        raise ValueError("只允许为已检测到的客户端生成桌面快捷方式")

    out = Path(payload.get("out") or paths.default_data_dir())
    key = str(matched.get("key") or "cn")
    label = str(matched.get("label") or key)
    profile_name = str(payload.get("profile") or "").strip()
    if profile_name:
        norm_region = profiles.normalize_region(key)
        clean_prof = profiles.normalize_name(profile_name)
        pfile = (out / "profiles" / norm_region / f"{clean_prof}.reg").resolve()
        if not pfile.is_file():
            raise ValueError(f"找不到配置快照：{clean_prof}")
        profile_name = clean_prof

    exe, base_args = _resolve_launch_command(matched, target, out)
    unity_args = parse_launch_options(payload.get("launch_options"))
    spec = shortcuts.build_shortcut_spec(
        game_dir=target,
        region_key=key,
        region_label=label,
        game_exe=exe,
        base_args=base_args,
        unity_args=unity_args,
        profile_name=profile_name,
        data_dir=out,
        name=str(payload.get("name") or "").strip(),
    )
    lnk = shortcuts.create_shortcut(spec)
    return {
        "name": spec["name"],
        "path": str(lnk),
        "profile": profile_name,
    }


def lan_start(payload: dict) -> dict:
    raw = str(payload.get("target") or "").strip()
    if not raw:
        raise ValueError("请先在「维护目录」中选择要分享的已安装客户端")
    target = Path(raw).resolve()
    matched = None
    for row in _install_rows():
        if row.get("installed") and row.get("game"):
            try:
                if Path(row["game"]).resolve() == target:
                    matched = row
                    break
            except OSError:
                continue
    if matched is None:
        raise ValueError("只允许分享已检测到的客户端目录")
    return lan.start_share(target, region=str(matched.get("key") or ""))


def lan_stop(payload: dict | None = None) -> dict:
    return lan.stop_share()


def lan_status(payload: dict | None = None) -> dict:
    return lan.share_status()


def lan_probe(payload: dict) -> dict:
    url = str(payload.get("url") or "").strip()
    pin = str(payload.get("pin") or "").strip()
    info = lan.fetch_lan_info(url, pin)
    return {
        "url": lan.normalize_lan_url(url),
        "region": info.get("region") or "",
        "folder": info.get("folder") or "",
        "version": info.get("version") or "",
        "hash_kind": info.get("hash_kind") or "md5",
        "file_count": int(info.get("file_count") or len(info.get("files") or {})),
        "total_bytes": int(info.get("total_bytes") or 0),
    }