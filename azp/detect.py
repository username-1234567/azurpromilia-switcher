"""定位本机已安装的启动器与游戏目录。

优先读注册表中的启动器位置与对应渠道的游戏路径，再回退到常见盘符扫描。
"""

from __future__ import annotations

import json
import os
import re
import string
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

try:
    import winreg  # type: ignore
except ImportError:  # 非 Windows 平台仅支持手动 --launcher 指定
    winreg = None

UNINSTALL_ROOTS = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
)
MANUAL_FILE = paths.default_data_dir() / "launchers.json"


@dataclass
class Install:
    root: Path
    launcher_exe: Path
    game_dirs: list[Path] = field(default_factory=list)
    kind: str = "manjuu"  # manjuu / yostar

    @property
    def version(self) -> str:
        return self.launcher_exe.parent.name

    @property
    def game_dir(self) -> Path | None:
        return self.game_dirs[0] if self.game_dirs else None


def looks_like_yostar(launcher_exe: Path) -> bool:
    """日服启动器是 Electron 套壳，没有 app_config.dat，靠特征文件认。"""
    if "azupro" in launcher_exe.name.lower():
        return True
    upd = launcher_exe.parent / "resources" / "app-update.yml"
    try:
        text = upd.read_text("utf-8", errors="ignore").lower()
    except OSError:
        return False
    return "azupro" in text or "yo-star" in text


def _registry_path(raw: object) -> Path | None:
    text = os.path.expandvars(str(raw or "")).strip()
    if not text or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text):
        return None
    quoted = re.search(r'"([^"]+)"', text)
    if quoted:
        text = quoted.group(1)
    else:
        executable = re.search(
            r'(?:[A-Za-z]:[\\/]|\\\\).*?\.exe(?=\s|$)', text, re.IGNORECASE)
        if executable:
            text = executable.group(0)
    text = text.strip().strip('"').rstrip(",")
    if not re.match(r'^(?:[A-Za-z]:[\\/]|\\\\)', text):
        return None
    path = Path(text)
    return path.parent if path.suffix.lower() == ".exe" else path


def _registered_game(uninstall_name: str) -> Path | None:
    match = re.fullmatch(r"AzurPromilia_(\d+_C\d+)", uninstall_name, re.IGNORECASE)
    if not match:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            rf"Software\AzurPromilia\{match[1]}") as key:
            raw, _ = winreg.QueryValueEx(key, "Path")
    except OSError:
        return None
    return _registry_path(raw)


def _registry_game_dirs() -> dict[Path, Path | None]:
    """卸载项记录启动器位置，蛮啾同一渠道的用户项另存实际游戏路径。"""
    found: dict[Path, Path | None] = {}
    if winreg is None:
        return found
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in UNINSTALL_ROOTS:
            try:
                key = winreg.OpenKey(hive, sub)
            except OSError:
                continue
            with key:
                for i in range(winreg.QueryInfoKey(key)[0]):
                    try:
                        name = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, name) as item:
                            try:
                                display, _ = winreg.QueryValueEx(item, "DisplayName")
                            except OSError:
                                display = ""
                            if not any(hint in f"{name} {display}".lower() for hint in HINTS):
                                continue
                            game = _registered_game(name)
                            for value in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    raw, _ = winreg.QueryValueEx(item, value)
                                except OSError:
                                    continue
                                path = _registry_path(raw)
                                if path:
                                    if game is not None and value != "UninstallString":
                                        found[path] = game
                                    else:
                                        found.setdefault(path, None)
                    except OSError:
                        continue
    return found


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


def _safe_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _safe_iterdir(path: Path) -> list[Path]:
    try:
        return list(path.iterdir())
    except OSError:
        return []


def _safe_glob(path: Path, pattern: str) -> list[Path]:
    try:
        return sorted(path.glob(pattern))
    except OSError:
        return []


def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def _game_dirs_in(root: Path, kind: str = "manjuu") -> list[Path]:
    out = []
    if not _safe_is_dir(root):
        return out
    if kind == "yostar" and root.name.upper() == "AZUPRO_JP" and _safe_is_dir(
        root / "AzurPromiliaJP_Data"
    ):
        return [root]
    for child in _safe_iterdir(root):
        if kind == "yostar":
            if (
                child.name.upper() == "AZUPRO_JP"
                and _safe_is_dir(child)
                and _safe_is_dir(child / "AzurPromiliaJP_Data")
            ):
                out.append(child)
            continue
        if (
            child.name.lower().endswith("_game")
            and _safe_is_dir(child)
            and any(_safe_exists(child / n) for n in ("AzurPromilia.exe", "AzurPromilia_Data"))
        ):
            out.append(child)
    return sorted(out)


def _game_dirs_for(root: Path, launcher_exe: Path, kind: str,
                   registered: dict[Path, Path | None]) -> list[Path]:
    candidates = [root]
    if kind == "manjuu":
        parent = launcher_exe.absolute().parent
        game = registered.get(parent)
        if game is None and _is_version_dir(parent.name):
            game = registered.get(parent.parent)
        if game and (_safe_is_file(game / "AzurPromilia.exe")
                     or _safe_is_dir(game / "AzurPromilia_Data")):
            return [game]
    elif kind == "yostar":
        candidates.extend((launcher_exe.parent, launcher_exe.parent.parent,
                           root / "YostarGames"))
    out: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        for game in _game_dirs_in(candidate, kind):
            resolved = _safe_resolve(game)
            if resolved not in seen:
                seen.add(resolved)
                out.append(game)
    return sorted(out)


def _launchers_in(root: Path) -> list[Path]:
    if not _safe_is_dir(root):
        return []
    out = [root / "launcher.exe"] if _safe_is_file(root / "launcher.exe") else []
    out += [p for p in _safe_glob(root, "*amelauncher.exe") if _safe_is_file(p)]
    children = [child for child in _safe_iterdir(root) if _safe_is_dir(child)]
    for child in children:
        exe = child / "launcher.exe"
        if _safe_is_file(exe):
            out.append(exe)
        out += [p for p in _safe_glob(child, "*amelauncher.exe") if _safe_is_file(p)]
        grandchildren = [item for item in _safe_iterdir(child) if _safe_is_dir(item)]
        for grandchild in grandchildren:
            out += [p for p in _safe_glob(grandchild, "*amelauncher.exe") if _safe_is_file(p)]
    return out


def _installs_in(root: Path, registered: dict[Path, Path | None] | None = None) -> list[Install]:
    out = []
    for exe in _launchers_in(root):
        kind = "yostar" if looks_like_yostar(exe) else "manjuu"
        out.append(Install(root=root, launcher_exe=exe,
                           game_dirs=_game_dirs_for(root, exe, kind, registered or {}), kind=kind))
    return out


def from_path(raw: str | Path, *, registered: dict[Path, Path | None] | None = None) -> Install:
    """从 launcher.exe、版本目录或安装根手动构造一个 Install。

    装在非标准位置、扫描扫不到时用。认不出启动器就抛 FileNotFoundError。
    """
    p = Path(raw).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"路径不存在：{p}")
    if p.is_dir() and p.name.lower().endswith("_game"):
        p = p.parent
    if p.is_dir() and p.parent == p:
        raise ValueError(f"不要指向盘符根：{p}，给安装根或 launcher.exe")
    if p.is_file():
        exe = p
    else:
        cands = _launchers_in(p)
        if not cands:
            raise FileNotFoundError(f"{p} 下没有 launcher.exe 或 *Gamelauncher.exe")
        exe = max(cands, key=lambda e: _version_key(e.parent.name))

    kind = "yostar" if looks_like_yostar(exe) else "manjuu"
    if kind == "yostar" and exe.parent.name.lower().endswith("gamelauncher"):
        root = exe.parent.parent
    else:
        root = exe.parent.parent if _is_version_dir(exe.parent.name) else exe.parent
    if p.is_dir() and exe.parent != p and not _is_version_dir(exe.parent.name):
        root = p
    if registered is None and kind == "manjuu":
        registered = _registry_game_dirs()
    return Install(root=root, launcher_exe=exe,
                   game_dirs=_game_dirs_for(root, exe, kind, registered or {}), kind=kind)


def _install_root_of(path: Path) -> Path:
    """注册表里可能是游戏目录，也可能直接是安装根；统一成安装根再扫。"""
    p = path
    if p.name.lower().endswith("_game") or any(
        _safe_exists(p / n) for n in ("AzurPromilia.exe", "AzurPromilia_Data", "AzurPromiliaJP_Data")
    ):
        return p.parent
    return p


def _root_from_process_exe(exe_path: Path) -> Path | None:
    """根据正在运行的启动器或游戏可执行文件路径反推安装根。"""
    low_name = exe_path.name.lower()
    low_full = str(exe_path).lower()
    if not any(h in low_full for h in HINTS):
        return None
    if low_name == "launcher.exe" or low_name.endswith("gamelauncher.exe"):
        parent = exe_path.parent
        if parent.name.lower().endswith("gamelauncher") or _is_version_dir(parent.name):
            return parent.parent
        return parent
    if low_name.endswith(".exe") and ("azurpromilia" in low_name or "azupro" in low_name):
        return _install_root_of(exe_path.parent)
    return None


def _running_process_roots() -> list[Path]:
    """从运行中的游戏或启动器进程反推安装目录（仅 Windows，使用 Win32 API 零子进程开销）。"""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        return []
    roots: list[Path] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return []
        buf = ctypes.create_unicode_buffer(1024)
        while True:
            exe_name = entry.szExeFile.lower()
            if (
                exe_name == "launcher.exe"
                or exe_name.endswith("gamelauncher.exe")
                or "azurpromilia" in exe_name
                or "azupro" in exe_name
            ):
                proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID)
                if proc:
                    try:
                        size = wintypes.DWORD(len(buf))
                        if kernel32.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(size)):
                            root = _root_from_process_exe(Path(buf.value))
                            if root is not None:
                                roots.append(root)
                    finally:
                        kernel32.CloseHandle(proc)
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    except OSError:
        return []
    finally:
        kernel32.CloseHandle(snap)
    return roots


HINTS = ("azurpromilia", "azupro", "yostar")
SCAN_PARENTS = ("program files", "program files (x86)", "playstation", "games", "game")


def _scan_roots(base: Path) -> list[Path]:
    """盘符根或 Program Files 下，名字像启动器安装目录的目录。"""
    out: list[Path] = []
    if not _safe_is_dir(base):
        return out
    for child in _safe_iterdir(base):
        low = child.name.lower()
        if low.startswith(HINTS):
            if _safe_is_dir(child):
                out.append(child)
        elif low in SCAN_PARENTS and _safe_is_dir(child):
            for sub in _safe_iterdir(child):
                if sub.name.lower().startswith(HINTS) and _safe_is_dir(sub):
                    out.append(sub)
    return out


def _manual_paths() -> list[Path]:
    try:
        data = json.loads(MANUAL_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("launchers") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [Path(item) for item in items if isinstance(item, str) and item.strip()]


def add_manual(raw: str | Path) -> Install:
    path = Path(raw).expanduser()
    install = from_path(path)
    resolved = str(_safe_resolve(path))
    paths = _manual_paths()
    if all(str(_safe_resolve(item)).lower() != resolved.lower() for item in paths):
        paths.append(path)
    MANUAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = MANUAL_FILE.with_suffix(MANUAL_FILE.suffix + ".tmp")
    temp.write_text(json.dumps({"launchers": [str(p) for p in paths]},
                               ensure_ascii=False, indent=2), "utf-8")
    temp.replace(MANUAL_FILE)
    return install


def find_installs(extra_roots: list[str] | None = None) -> list[Install]:
    roots: list[Path] = []
    registered = _registry_game_dirs()
    for game_dir in registered:
        roots.append(_install_root_of(game_dir))
    roots.extend(_running_process_roots())
    for drive in string.ascii_uppercase:
        base = Path(f"{drive}:/")
        if not _safe_exists(base):
            continue
        roots.extend(_scan_roots(base))
    roots.extend(_manual_paths())
    for extra in extra_roots or []:
        roots.append(Path(extra))

    seen: set[Path] = set()
    installs: list[Install] = []
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if _safe_is_file(root):
            try:
                installs.append(from_path(root, registered=registered))
            except (OSError, ValueError):
                continue
        elif resolved.parent != resolved:
            installs.extend(_installs_in(root, registered))

    # 去重：同 root 只保留版本号最大的启动器
    best: dict[str, Install] = {}
    for inst in installs:
        key = str(_safe_resolve(inst.root)).lower()
        cur = best.get(key)
        if cur is None or _version_key(inst.version) > _version_key(cur.version):
            best[key] = inst
    ordered = sorted(best.values(), key=lambda i: str(i.root).lower())
    unique: dict[str, Install] = {}
    for inst in ordered:
        unique.setdefault(str(_safe_resolve(inst.launcher_exe)).lower(), inst)
    return sorted(unique.values(), key=lambda i: str(i.root).lower())


def _version_key(text: str) -> tuple:
    parts = []
    for chunk in text.replace("-", ".").split("."):
        parts.append(int(chunk) if chunk.isdigit() else 0)
    return tuple(parts)

def _is_version_dir(name: str) -> bool:
    """是不是 `1.0.0` 这种版本目录。

    不能用 `_version_key(name) != (0,)` 判断：`azurpromilia-jp` 这种带横线的普通目录
    会得到 (0, 0)，于是扁平安装的日服启动器会被多往上一层，root 直接算错。
    """
    return bool(re.fullmatch(r"[0-9][0-9.\-]*", name))
