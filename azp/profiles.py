"""本地 Windows 注册表配置快照管理（多账号 / 画质配置隔离）。

快照仅保存在用户本地数据目录（<data_dir>/profiles/<region>/<name>.reg），
绝不上传、不纳入脱敏诊断报告。导入前强制校验游戏未运行，并先自动备份当前注册表项。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from . import paths, preflight

PROFILES_DIR = paths.default_data_dir() / "profiles"

REGION_REG_KEYS: dict[str, str] = {
    "cn": r"HKCU\Software\manjuu\AzurPromilia",
    "bili": r"HKCU\Software\manjuu\AzurPromilia",
    "global": r"HKCU\Software\manjuu\AzurPromilia",
    "jp": r"HKCU\Software\Yostar\AzurPromiliaJP",
}
DEFAULT_REG_KEY = r"HKCU\Software\manjuu\AzurPromilia"
_INTERNAL_BACKUP_NAME = "_before_apply"
_SAFE_NAME_RE = re.compile(r"^[\w.\-\u4e00-\u9fff]{1,48}$")
_SAFE_REGION_RE = re.compile(r"^[a-z0-9_-]{1,24}$")
_SAFE_REG_SEG_RE = re.compile(r"^[^\\/\x00-\x1f]{1,128}$")


def _require_windows() -> None:
    if os.name != "nt":
        raise RuntimeError("仅 Windows 系统支持本地注册表配置快照")


def detect_reg_key(game_dir: Path | str | None) -> str | None:
    """从 Unity 客户端目录的 *_Data/app.info 读取真实的 CompanyName / ProductName 注册表键。"""
    if not game_dir:
        return None
    root = Path(game_dir)
    if not root.is_dir():
        return None
    candidates: list[Path] = []
    for preferred in ("AzurPromilia_Data", "AzurPromiliaJP_Data", "AzurPromilia_TC_Data"):
        p = root / preferred / "app.info"
        if p.is_file():
            candidates.append(p)
    if not candidates:
        try:
            for child in sorted(root.iterdir()):
                if child.is_dir() and child.name.endswith("_Data"):
                    p = child / "app.info"
                    if p.is_file():
                        candidates.append(p)
        except OSError:
            return None
    for info_file in candidates:
        try:
            lines = [ln.strip() for ln in info_file.read_text("utf-8", errors="ignore").splitlines() if ln.strip()]
        except OSError:
            continue
        if len(lines) < 2:
            continue
        company, product = lines[0], lines[1]
        if (
            company not in (".", "..")
            and product not in (".", "..")
            and _SAFE_REG_SEG_RE.fullmatch(company)
            and _SAFE_REG_SEG_RE.fullmatch(product)
        ):
            return rf"HKCU\Software\{company}\{product}"
    return None


def reg_key_for(region: str, game_dir: Path | str | None = None) -> str:
    detected = detect_reg_key(game_dir)
    if detected:
        return detected
    return REGION_REG_KEYS.get(region, DEFAULT_REG_KEY)


def normalize_region(region: str) -> str:
    key = str(region or "").strip().lower()
    if key == "bili":
        key = "cn"
    if not _SAFE_REGION_RE.fullmatch(key):
        raise ValueError("无效的区服代号")
    return key


def normalize_name(name: str) -> str:
    clean = str(name or "").strip()
    if not clean or clean in (".", "..", _INTERNAL_BACKUP_NAME) or clean.startswith("_"):
        raise ValueError("快照名称无效（不能以下划线开头）")
    if not _SAFE_NAME_RE.fullmatch(clean):
        raise ValueError("快照名称仅支持中英文、数字、下划线、连字符和点，最长 48 字符")
    return clean


def _snapshot_path(region: str, name: str, profiles_dir: Path) -> Path:
    r = normalize_region(region)
    n = normalize_name(name)
    folder = (profiles_dir / r).resolve()
    target = (folder / f"{n}.reg").resolve()
    if target.parent != folder:
        raise ValueError("快照路径不合法")
    return target


def _run_reg(args: list[str]) -> subprocess.CompletedProcess[str]:
    _require_windows()
    return subprocess.run(
        ["reg.exe", *args],
        capture_output=True,
        text=True,
        encoding="mbcs",
        errors="replace",
        timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def list_profiles(region: str, profiles_dir: Path = PROFILES_DIR) -> list[dict]:
    r = normalize_region(region)
    folder = profiles_dir / r
    if not folder.is_dir():
        return []
    out: list[dict] = []
    for p in sorted(folder.glob("*.reg")):
        if not p.is_file() or p.stem.startswith("_"):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        out.append({
            "name": p.stem,
            "size": st.st_size,
            "mtime": st.st_mtime,
        })
    return out


def save_profile(region: str, name: str, profiles_dir: Path = PROFILES_DIR,
                 *, game_dir: Path | str | None = None) -> Path:
    target = _snapshot_path(region, name, profiles_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    key = reg_key_for(normalize_region(region), game_dir=game_dir)
    proc = _run_reg(["export", key, str(target), "/y"])
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"导出配置快照失败（确认已启动过该区游戏）：{detail or proc.returncode}")
    return target


def _reg_key_exists(key: str) -> bool:
    proc = _run_reg(["query", key])
    return proc.returncode == 0


def apply_profile(region: str, name: str, profiles_dir: Path = PROFILES_DIR,
                  *, game_dir: Path | str | None = None) -> Path:
    if preflight.running_games():
        raise RuntimeError("检测到游戏正在运行，请先完全退出后再切换配置快照")
    target = _snapshot_path(region, name, profiles_dir)
    if not target.is_file():
        raise FileNotFoundError(f"找不到配置快照：{name}")

    key = reg_key_for(normalize_region(region), game_dir=game_dir)
    bak = target.parent / f"{_INTERNAL_BACKUP_NAME}.reg"
    had_existing = _reg_key_exists(key)

    if had_existing:
        try:
            bak_proc = _run_reg(["export", key, str(bak), "/y"])
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"备份当前注册表配置失败，已中止切换：{exc}") from None
        if bak_proc.returncode != 0 or not bak.is_file():
            detail = (bak_proc.stderr or bak_proc.stdout or "").strip()
            raise RuntimeError(f"备份当前注册表配置失败，已中止切换：{detail or bak_proc.returncode}")

    fail_stage = ""
    fail_detail = ""
    if had_existing:
        # 清理当前键下残留值与子键，保证应用后仅保留目标快照内容
        try:
            del_proc = _run_reg(["delete", key, "/f"])
            if del_proc.returncode != 0:
                fail_stage = "清理旧注册表配置失败"
                fail_detail = (del_proc.stderr or del_proc.stdout or "").strip() or str(del_proc.returncode)
        except (OSError, subprocess.SubprocessError) as exc:
            fail_stage = "清理旧注册表配置失败"
            fail_detail = str(exc)

    if not fail_stage:
        try:
            proc = _run_reg(["import", str(target)])
            if proc.returncode != 0:
                fail_stage = "应用配置快照失败"
                fail_detail = (proc.stderr or proc.stdout or "").strip() or str(proc.returncode)
        except (OSError, subprocess.SubprocessError) as exc:
            fail_stage = "应用配置快照失败"
            fail_detail = str(exc)

    if fail_stage:
        recovered = False
        preserved_bak = bak
        if had_existing and bak.is_file():
            try:
                rec_del = _run_reg(["delete", key, "/f"])
                cleanup_ok = rec_del.returncode == 0 or not _reg_key_exists(key)
                if cleanup_ok:
                    rec = _run_reg(["import", str(bak)])
                    recovered = rec.returncode == 0
            except (OSError, subprocess.SubprocessError):
                recovered = False
            if not recovered:
                # 还原未完成时保留独立备份文件，避免后续重试覆盖原配置备份
                stamp = time.strftime("%Y%m%d-%H%M%S")
                safe_bak = target.parent / f"{_INTERNAL_BACKUP_NAME}_failed_{stamp}_{uuid.uuid4().hex[:6]}.reg"
                try:
                    shutil.copy2(bak, safe_bak)
                    preserved_bak = safe_bak
                except OSError:
                    preserved_bak = bak
        if recovered:
            note = "，已自动还原切换前配置"
        elif had_existing:
            note = f"，未能完整自动还原，原配置备份已保留在 {preserved_bak}"
        else:
            note = ""
        raise RuntimeError(f"{fail_stage}：{fail_detail}{note}")
    return target


def delete_profile(region: str, name: str, profiles_dir: Path = PROFILES_DIR) -> None:
    target = _snapshot_path(region, name, profiles_dir)
    if not target.is_file():
        raise FileNotFoundError(f"找不到配置快照：{name}")
    target.unlink()
