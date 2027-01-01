"""Windows 桌面快捷方式生成（支持直启游戏、Unity 参数与注册表配置快照联动）。

- 未绑定配置快照时：快捷方式直接指向官方游戏可执行文件与启动参数，使用游戏本体图标。
- 绑定配置快照时：快捷方式指向 `azp.exe launch ...`（源码模式指向 pythonw/python -m azp launch），
  双击后先自动检查防多开并切换对应注册表快照，再拉起游戏本体，图标仍使用游戏本体图标。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from . import paths

_INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_CSIDL_DESKTOPDIRECTORY = 0x0010


def desktop_dir() -> Path:
    """获取当前用户桌面目录（兼容 OneDrive 重定向桌面）。"""
    if os.name == "nt":
        try:
            import ctypes

            buf = ctypes.create_unicode_buffer(32768)
            hr = ctypes.windll.shell32.SHGetFolderPathW(
                0, _CSIDL_DESKTOPDIRECTORY, 0, 0, buf
            )
            if hr == 0 and buf.value:
                cand = Path(buf.value)
                if cand.is_dir():
                    return cand
        except Exception:  # noqa: BLE001
            pass
    return Path.home() / "Desktop"


def sanitize_shortcut_name(name: str) -> str:
    """校验并清理桌面快捷方式名称（不含 .lnk 后缀）。"""
    text = str(name or "").strip()
    if text.lower().endswith(".lnk"):
        text = text[:-4].strip()
    if not text or text in (".", ".."):
        raise ValueError("快捷方式名称不能为空")
    if _INVALID_NAME_RE.search(text):
        raise ValueError("快捷方式名称不能包含 \\ / : * ? \" < > | 或控制字符")
    text = text.rstrip(" .")
    if not text or text in (".", ".."):
        raise ValueError("快捷方式名称无效")
    if len(text) > 64:
        raise ValueError("快捷方式名称最长 64 个字符")
    return text


def default_shortcut_name(region_label: str, profile_name: str = "") -> str:
    base = f"蓝色星原 - {region_label or '游戏'}"
    if profile_name:
        base = f"{base} ({profile_name})"
    return sanitize_shortcut_name(base)


def _launcher_executable() -> tuple[Path, list[str]]:
    """返回快捷方式执行 azp launch 时应调用的可执行文件与前缀参数。"""
    exe = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        return exe, ["launch"]
    # 源码运行时优先使用同目录 pythonw.exe，双击快捷方式不闪黑框
    if os.name == "nt" and exe.name.lower() == "python.exe":
        pyw = exe.with_name("pythonw.exe")
        if pyw.is_file():
            exe = pyw
    return exe, ["-m", "azp", "launch"]


def build_shortcut_spec(
    *,
    game_dir: Path,
    region_key: str,
    region_label: str,
    game_exe: Path,
    base_args: list[str],
    unity_args: list[str] | None = None,
    profile_name: str = "",
    data_dir: Path | None = None,
    name: str = "",
    dest_dir: Path | None = None,
) -> dict:
    """构造桌面 .lnk 快捷方式规格（不落盘）。"""
    clean_name = sanitize_shortcut_name(name) if name else default_shortcut_name(region_label, profile_name)
    folder = (dest_dir or desktop_dir()).resolve()
    lnk_path = (folder / f"{clean_name}.lnk").resolve()
    if lnk_path.parent != folder:
        raise ValueError("快捷方式路径越界")

    extra = list(unity_args or [])
    if profile_name:
        target_exe, prefix = _launcher_executable()
        cli_args = [
            *prefix,
            "--target", str(game_dir.resolve()),
            "--region", region_key,
            "--profile", profile_name,
        ]
        out_dir = Path(data_dir).resolve() if data_dir else paths.default_data_dir().resolve()
        cli_args.extend(["--out", str(out_dir)])
        if extra:
            cli_args.append("--")
            cli_args.extend(extra)
        args_str = subprocess.list2cmdline(cli_args)
        window_style = 7  # Minimized
        desc = f"蓝色星原：{region_label}（配置快照：{profile_name}）"
    else:
        target_exe = game_exe.resolve()
        merged = list(base_args)
        for opt in extra:
            if opt == "-popupwindow" and "-popupwindow" in merged:
                continue
            merged.append(opt)
        args_str = subprocess.list2cmdline(merged) if merged else ""
        window_style = 1  # Normal
        desc = f"蓝色星原：{region_label}"

    return {
        "name": clean_name,
        "lnk_path": str(lnk_path),
        "target_path": str(target_exe),
        "arguments": args_str,
        "working_dir": str(game_dir.resolve()),
        "icon_location": f"{game_exe.resolve()},0",
        "description": desc,
        "window_style": window_style,
        "profile": profile_name,
    }


def create_shortcut(spec: dict) -> Path:
    """在 Windows 上调用 WScript.Shell COM 创建 .lnk 快捷方式（参数经环境变量传递，防注入）。"""
    if os.name != "nt":
        raise RuntimeError("仅 Windows 系统支持生成桌面 .lnk 快捷方式")

    lnk = Path(spec["lnk_path"])
    lnk.parent.mkdir(parents=True, exist_ok=True)

    ps_script = (
        "$ErrorActionPreference = 'Stop';"
        "$ws = New-Object -ComObject WScript.Shell;"
        "$sc = $ws.CreateShortcut($env:AZP_SC_LNK);"
        "$sc.TargetPath = $env:AZP_SC_TARGET;"
        "$sc.Arguments = $env:AZP_SC_ARGS;"
        "$sc.WorkingDirectory = $env:AZP_SC_CWD;"
        "$sc.IconLocation = $env:AZP_SC_ICON;"
        "$sc.Description = $env:AZP_SC_DESC;"
        "$sc.WindowStyle = [int]$env:AZP_SC_STYLE;"
        "$sc.Save();"
    )
    env = dict(os.environ)
    env.update({
        "AZP_SC_LNK": str(lnk),
        "AZP_SC_TARGET": str(spec["target_path"]),
        "AZP_SC_ARGS": str(spec.get("arguments") or ""),
        "AZP_SC_CWD": str(spec.get("working_dir") or ""),
        "AZP_SC_ICON": str(spec.get("icon_location") or ""),
        "AZP_SC_DESC": str(spec.get("description") or ""),
        "AZP_SC_STYLE": str(int(spec.get("window_style") or 1)),
    })
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not lnk.is_file():
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"创建桌面快捷方式失败：{detail or proc.returncode}")
    return lnk
