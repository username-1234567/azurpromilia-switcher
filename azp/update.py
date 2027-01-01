from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from . import __version__, network

API_URL = "https://api.github.com/repos/username-1234567/azurpromilia-switcher/releases/latest"
RELEASE_URL = "https://github.com/username-1234567/azurpromilia-switcher/releases/latest"
ASSET_EXE_NAME = "azp.exe"
ASSET_SHA256_NAME = "azp.exe.sha256"
ALLOWED_DOWNLOAD_HOSTS = (
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
)
TIMEOUT = 5
DOWNLOAD_TIMEOUT = 30.0
VERIFY_TIMEOUT = 25.0
HANDOFF_TIMEOUT = 25.0
MAX_REDIRECTS = 6
MAX_EXE_BYTES = 512 * 1024 * 1024
MAX_SHA256_BYTES = 16 * 1024

_PYI_INTERNAL_ENV_KEYS = (
    "_MEIPASS2",
    "_PYI_APPLICATION_HOME_DIR",
    "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_ARCHIVE_FILE",
)
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_VERSION_IN_OUTPUT_RE = re.compile(r"\bv?(\d+(?:\.\d+)+(?:-[0-9A-Za-z.-]+)?)(?:\+[0-9A-Za-z.-]+)?\b")
_ACTIVE_APPLY_STATUSES = {"preparing", "downloading", "verifying", "replacing", "restarting"}

_state_lock = threading.Lock()
_check_lock = threading.Lock()
_state: dict = {"status": "idle", "current": __version__}
_last_release: dict | None = None
_auto_started = False

_apply_lock = threading.Lock()
_apply_cancel = threading.Event()
_apply_state: dict = {
    "status": "idle",
    "phase": "",
    "current": __version__,
    "latest": "",
    "downloaded": 0,
    "total": 0,
    "pct": 0.0,
    "speed": 0.0,
    "error": "",
    "url": RELEASE_URL,
    "handoff_url": "",
    "reopen_browser": False,
}


class UpdateCancelled(Exception):
    """用户取消了程序自更新。"""


def _version(text: str) -> tuple[tuple[int, ...], int, tuple[tuple[int, int | str], ...]]:
    match = re.fullmatch(r"\s*v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*", text)
    if not match:
        raise ValueError("版本号格式不认识")
    nums = tuple(int(part) for part in match.group(1).split("."))
    pre_raw = match.group(2)
    if not pre_raw:
        return (nums, 1, ())
    pre_parts = tuple(
        (0, int(seg)) if seg.isdigit() else (1, seg.lower())
        for seg in pre_raw.split(".")
        if seg
    )
    return (nums, 0, pre_parts)


def validate_download_url(url: str) -> str:
    """仅允许从 GitHub 官方 Release 相关 HTTPS 域名下载，防止重定向或配置劫持。"""
    text = str(url or "").strip()
    if not text:
        raise ValueError("下载地址为空")
    parts = urllib.parse.urlsplit(text)
    if parts.scheme.lower() != "https":
        raise ValueError(f"拒绝使用非 HTTPS 下载地址：{text}")
    host = (parts.hostname or "").lower()
    if not host or not any(host == h or host.endswith("." + h) for h in ALLOWED_DOWNLOAD_HOSTS):
        raise ValueError(f"拒绝从不受信任的域名下载：{host or text}")
    return text


def _safe_release_page_url(url: str | None) -> str:
    text = str(url or "").strip()
    if not text:
        return RELEASE_URL
    try:
        parts = urllib.parse.urlsplit(text)
        host = (parts.hostname or "").lower()
        if parts.scheme.lower() == "https" and (host == "github.com" or host.endswith(".github.com")):
            return text
    except ValueError:
        pass
    return RELEASE_URL


def parse_asset_digest(digest: str | None) -> str:
    """解析 GitHub Release asset.digest 字段（如 sha256:<64hex>）。"""
    text = str(digest or "").strip()
    if not text:
        return ""
    if ":" in text:
        algo, value = text.split(":", 1)
        if algo.strip().lower() != "sha256":
            return ""
        text = value.strip()
    return text.lower() if _HEX64_RE.fullmatch(text) else ""


def parse_sha256_text(text: str, filename: str = ASSET_EXE_NAME) -> str:
    """解析标准 sha256sum 文本（`<hex>  azp.exe` / `<hex> *azp.exe` / 纯 `<hex>`）。"""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        raise ValueError("SHA-256 校验文件内容为空")
    target_name = filename.lower()
    fallback = ""
    for line in lines:
        parts = line.split(None, 1)
        digest = parts[0].strip()
        if not _HEX64_RE.fullmatch(digest):
            continue
        digest_low = digest.lower()
        if len(parts) == 1:
            if not fallback:
                fallback = digest_low
            continue
        name = parts[1].strip().lstrip("*").strip()
        base = Path(name.replace("\\", "/")).name.lower()
        if base == target_name:
            return digest_low
        if not fallback:
            fallback = digest_low
    if fallback:
        return fallback
    raise ValueError("SHA-256 校验文件格式无效")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fp:
        while True:
            chunk = fp.read(128 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(path: Path, expected_hex: str) -> str:
    expected = str(expected_hex or "").strip().lower()
    if not _HEX64_RE.fullmatch(expected):
        raise ValueError("预期的 SHA-256 值格式无效")
    actual = file_sha256(path)
    if not hmac.compare_digest(actual, expected):
        raise ValueError(
            f"文件 SHA-256 校验不匹配（预期 {expected[:12]}…，实际 {actual[:12]}…）"
        )
    return actual


def _clean_child_env() -> dict[str, str]:
    """构建启动子 PyInstaller 单文件进程所需的干净环境变量。"""
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    for key in _PYI_INTERNAL_ENV_KEYS:
        env.pop(key, None)
    return env


def self_update_capability(exe_path: Path | None = None) -> dict:
    """检查当前运行环境是否具备就地替换 azp.exe 的条件。"""
    if exe_path is None:
        if sys.platform != "win32":
            return {
                "supported": False,
                "reason": "not_windows",
                "message": "仅 Windows 打包版本支持应用内自动更新",
                "exe_path": "",
            }
        if not getattr(sys, "frozen", False):
            return {
                "supported": False,
                "reason": "not_frozen",
                "message": "当前为源码运行模式，请通过 git 或下载新版 exe 更新",
                "exe_path": "",
            }
        target = Path(sys.executable).resolve()
    else:
        target = Path(exe_path).resolve()

    if target.suffix.lower() != ".exe" or not target.is_file():
        return {
            "supported": False,
            "reason": "invalid_exe",
            "message": "未定位到有效的 azp.exe 文件路径",
            "exe_path": str(target),
        }

    probe = target.parent / f".azp-update-probe-{os.getpid()}-{secrets.token_hex(4)}.tmp"
    try:
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
    except OSError:
        return {
            "supported": False,
            "reason": "not_writable",
            "message": "程序所在目录没有写入权限，请手动下载替换或以管理员身份运行",
            "exe_path": str(target),
        }

    return {
        "supported": True,
        "reason": "",
        "message": "",
        "exe_path": str(target),
    }


def _parse_release_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("更新接口返回格式不正确")
    tag = str(data.get("tag_name") or "").strip()
    _version(tag)
    page_url = _safe_release_page_url(data.get("html_url"))
    exe_url = ""
    exe_size = 0
    exe_digest = ""
    sha256_url = ""
    assets = data.get("assets")
    if isinstance(assets, list):
        for item in assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip().lower()
            raw_url = str(item.get("browser_download_url") or "").strip()
            if not raw_url:
                continue
            try:
                safe_url = validate_download_url(raw_url)
            except ValueError:
                continue
            if name == ASSET_EXE_NAME:
                exe_url = safe_url
                try:
                    exe_size = max(0, int(item.get("size") or 0))
                except (TypeError, ValueError):
                    exe_size = 0
                exe_digest = parse_asset_digest(item.get("digest"))
            elif name == ASSET_SHA256_NAME:
                sha256_url = safe_url
    return {
        "tag": tag,
        "url": page_url,
        "exe_url": exe_url,
        "exe_size": exe_size,
        "exe_digest": exe_digest,
        "sha256_url": sha256_url,
    }


def _fetch_release_info(timeout: float = TIMEOUT) -> dict:
    request = urllib.request.Request(
        API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"azurpromilia-switcher/{__version__}",
        },
    )
    with network.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    info = _parse_release_payload(data)
    with _state_lock:
        global _last_release
        _last_release = dict(info)
    return info


def _latest_version() -> str:
    return _fetch_release_info()["tag"]


def status() -> dict:
    with _state_lock:
        return dict(_state)


def check(manual: bool = False) -> dict:
    global _state
    with _check_lock:
        with _state_lock:
            _state = {"status": "checking", "current": __version__}
        try:
            latest = _latest_version()
            available = _version(latest) > _version(__version__)
            with _state_lock:
                rel = dict(_last_release) if (_last_release and _last_release.get("tag") == latest) else None
            cap = self_update_capability()
            has_assets = bool(
                rel and rel.get("exe_url") and (rel.get("sha256_url") or rel.get("exe_digest"))
            )
            can_self_update = bool(available and cap["supported"] and has_assets)
            reason = ""
            if available and not can_self_update:
                if not cap["supported"]:
                    reason = cap["reason"]
                elif not has_assets:
                    reason = "missing_assets"
            result: dict = {
                "status": "update" if available else "current",
                "current": __version__,
                "latest": latest,
                "url": (rel.get("url") if rel else None) or RELEASE_URL,
                "can_self_update": can_self_update,
            }
            if available:
                if rel and rel.get("exe_size"):
                    result["asset_size"] = int(rel["exe_size"])
                if reason:
                    result["self_update_reason"] = reason
        except Exception:
            result = {"status": "error" if manual else "idle", "current": __version__}
            if manual:
                result["error"] = "暂时无法连接更新服务器，请稍后重试"
        with _state_lock:
            _state = result
        return dict(result)


def start_auto() -> None:
    global _auto_started
    with _state_lock:
        if _auto_started:
            return
        _auto_started = True
    threading.Thread(
        target=check,
        kwargs={"manual": False},
        name="azp-update-check",
        daemon=True,
    ).start()


def _http_open_follow(
    url: str,
    *,
    timeout: float = DOWNLOAD_TIMEOUT,
    accept: str = "application/octet-stream",
    max_redirects: int = MAX_REDIRECTS,
):
    """按代理配置发起 GET 并校验每一跳重定向域名，返回 (conn, resp)。"""
    cur = validate_download_url(url)
    for _ in range(max_redirects + 1):
        conn, target = network.make_connection(cur, timeout=timeout)
        try:
            headers = {
                "User-Agent": f"azurpromilia-switcher/{__version__}",
                "Accept": accept,
                "Accept-Encoding": "identity",
            }
            conn.request("GET", target, headers=headers)
            resp = conn.getresponse()
        except Exception:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            raise

        if resp.status in (301, 302, 303, 307, 308):
            location = resp.getheader("Location")
            try:
                resp.read(256)
            except Exception:  # noqa: BLE001
                pass
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            if not location:
                raise RuntimeError(f"下载重定向缺少目标地址（HTTP {resp.status}）")
            cur = validate_download_url(urllib.parse.urljoin(cur, location))
            continue

        if resp.status != 200:
            code = resp.status
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"下载失败（HTTP {code}）")
        return conn, resp

    raise RuntimeError("下载重定向次数过多")


def _download_text(url: str, *, timeout: float = DOWNLOAD_TIMEOUT, max_bytes: int = MAX_SHA256_BYTES) -> str:
    conn, resp = _http_open_follow(url, timeout=timeout, accept="text/plain, */*")
    try:
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("校验文件体积异常，已中止")
        return raw.decode("utf-8", errors="replace")
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _download_file(
    url: str,
    dest: Path,
    *,
    expected_size: int = 0,
    timeout: float = DOWNLOAD_TIMEOUT,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, float], None] | None = None,
) -> int:
    conn, resp = _http_open_follow(url, timeout=timeout, accept="application/octet-stream")
    downloaded = 0
    started = time.monotonic()
    last_emit = 0.0
    try:
        raw_len = resp.getheader("Content-Length")
        header_len = int(raw_len) if raw_len and raw_len.isdigit() else 0
        total = header_len or max(0, int(expected_size or 0))
        if total > MAX_EXE_BYTES:
            raise ValueError("更新包体积超出允许上限，已中止")
        if expected_size > 0 and header_len > 0 and header_len != expected_size:
            raise ValueError(f"更新包大小与发布信息不一致（预期 {expected_size} 字节，实际 {header_len} 字节）")

        required = max(total, expected_size, 32 * 1024 * 1024)
        try:
            free_bytes = shutil.disk_usage(dest.parent).free
        except OSError:
            free_bytes = required * 2
        if free_bytes < required + 16 * 1024 * 1024:
            raise RuntimeError("程序所在磁盘剩余空间不足，无法下载更新")

        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as fp:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelled("已取消更新下载")
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > MAX_EXE_BYTES:
                    raise ValueError("更新包体积超出允许上限，已中止")
                fp.write(chunk)
                now = time.monotonic()
                if on_progress is not None and (now - last_emit >= 0.1 or (total and downloaded >= total)):
                    elapsed = max(0.05, now - started)
                    on_progress(downloaded, total, downloaded / elapsed)
                    last_emit = now

        if expected_size > 0 and downloaded != expected_size:
            raise ValueError(f"下载不完整（预期 {expected_size} 字节，实际 {downloaded} 字节）")
        if header_len > 0 and downloaded != header_len:
            raise ValueError(f"下载被提前中断（预期 {header_len} 字节，实际 {downloaded} 字节）")
        if on_progress is not None:
            elapsed = max(0.05, time.monotonic() - started)
            on_progress(downloaded, total or downloaded, downloaded / elapsed)
        return downloaded
    except Exception:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _is_retryable_win_lock(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return getattr(exc, "winerror", None) in (5, 32, 33)


def verify_candidate_exe(
    candidate: Path,
    expected_version: str,
    *,
    expected_size: int = 0,
    skip_run_check: bool = False,
    timeout: float = VERIFY_TIMEOUT,
) -> str:
    """校验下载的候选 exe：文件大小、PE 头（MZ）以及 `--version` 冒烟执行。"""
    candidate = Path(candidate)
    if not candidate.is_file():
        raise FileNotFoundError("待校验的更新文件不存在")
    size = candidate.stat().st_size
    if size <= 0:
        raise ValueError("下载的更新文件为空")
    if expected_size > 0 and size != expected_size:
        raise ValueError(f"更新文件大小不一致（预期 {expected_size} 字节，实际 {size} 字节）")
    with candidate.open("rb") as fp:
        magic = fp.read(2)
    if magic != b"MZ":
        raise ValueError("下载的文件不是有效的 Windows 可执行程序")

    if skip_run_check:
        return expected_version

    kwargs: dict = {
        "env": _clean_child_env(),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    proc = None
    last_exc: OSError | None = None
    for attempt in range(4):
        try:
            proc = subprocess.run([str(candidate), "--version"], **kwargs)
            last_exc = None
            break
        except OSError as exc:
            if _is_retryable_win_lock(exc) and attempt < 3:
                last_exc = exc
                time.sleep(0.5 * (attempt + 1))
                continue
            raise RuntimeError(f"新版程序无法启动（可能被安全软件拦截）：{exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("新版程序冒烟校验超时，已中止替换") from exc

    if proc is None:
        raise RuntimeError(f"新版程序被占用，无法完成启动校验：{last_exc}")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:160]
        raise RuntimeError(f"新版程序冒烟校验失败（退出码 {proc.returncode}）" + (f"：{detail}" if detail else ""))

    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    match = _VERSION_IN_OUTPUT_RE.search(combined)
    if not match:
        raise RuntimeError("新版程序未返回有效版本号，已中止替换")
    found = match.group(1)
    if _version(found) != _version(expected_version):
        raise RuntimeError(f"新版程序版本号不匹配（预期 {expected_version}，实际 {found}）")
    return found


def replace_executable(current_exe: Path, candidate_exe: Path) -> Path:
    """在同目录原子改名替换运行中的 exe，失败时立即回滚并返回备份路径。"""
    current_exe = Path(current_exe).resolve()
    candidate_exe = Path(candidate_exe).resolve()
    if not current_exe.is_file():
        raise FileNotFoundError(f"未找到当前程序文件：{current_exe}")
    if not candidate_exe.is_file():
        raise FileNotFoundError(f"未找到待替换文件：{candidate_exe}")

    backup = current_exe.with_name(current_exe.name + ".old")
    if backup.exists():
        try:
            backup.unlink()
        except OSError:
            backup = current_exe.with_name(f"{current_exe.name}.old.{os.getpid()}")

    last_exc: OSError | None = None
    for attempt in range(5):
        try:
            os.rename(current_exe, backup)
            try:
                os.replace(candidate_exe, current_exe)
            except Exception:
                # 第二步失败立即回滚，保证 azp.exe 始终存在
                try:
                    if not current_exe.exists() and backup.exists():
                        os.rename(backup, current_exe)
                except OSError:
                    pass
                raise
            return backup
        except OSError as exc:
            if _is_retryable_win_lock(exc) and attempt < 4:
                last_exc = exc
                time.sleep(0.35 * (attempt + 1))
                continue
            raise RuntimeError(f"替换程序文件失败（可能被安全软件占用或无目录权限）：{exc}") from exc

    raise RuntimeError(f"替换程序文件失败：{last_exc}")


def rollback_executable(current_exe: Path, backup_exe: Path) -> bool:
    """新版启动失败时，将 .old 备份恢复回 azp.exe。"""
    current_exe = Path(current_exe).resolve()
    backup_exe = Path(backup_exe).resolve()
    if not backup_exe.is_file():
        return False
    failed = current_exe.with_name(current_exe.name + ".failed")
    try:
        if current_exe.exists():
            try:
                failed.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                os.replace(current_exe, failed)
            except OSError:
                current_exe.unlink(missing_ok=True)
        os.rename(backup_exe, current_exe)
        try:
            failed.unlink(missing_ok=True)
        except OSError:
            pass
        return True
    except OSError:
        return False


def cleanup_stale_files(exe_path: Path | None = None, *, background: bool = True) -> None:
    """启动时清理上次自更新遗留的 .old / .new / .failed 文件。"""
    if exe_path is None:
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            return
        target = Path(sys.executable).resolve()
    else:
        target = Path(exe_path).resolve()

    if target.suffix.lower() != ".exe" or not target.parent.is_dir():
        return

    base = target.name
    prefixes = (f"{base}.old", f"{base}.new", f"{base}.failed")

    def _sweep() -> list[Path]:
        pending: list[Path] = []
        try:
            entries = list(target.parent.iterdir())
        except OSError:
            return pending
        for entry in entries:
            name_low = entry.name.lower()
            if not any(name_low == p.lower() or name_low.startswith(p.lower() + ".") for p in prefixes):
                continue
            if not entry.is_file():
                continue
            try:
                entry.unlink()
            except OSError:
                pending.append(entry)
        return pending

    remaining = _sweep()
    if not remaining or not background:
        return

    def _retry_loop() -> None:
        for _ in range(20):
            time.sleep(0.5)
            if not _sweep():
                return

    threading.Thread(target=_retry_loop, name="azp-update-cleanup", daemon=True).start()


def write_handoff_file(handoff_path: str | Path, url: str, version: str = __version__) -> None:
    """新版 GUI 服务监听就绪后，将新地址原子写入握手文件供旧进程接管跳转。"""
    dest = Path(handoff_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    payload = json.dumps(
        {"url": str(url), "version": str(version), "pid": os.getpid()},
        ensure_ascii=False,
    )
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, dest)


def wait_for_pid_exit(pid: int, timeout: float = 15.0) -> None:
    """等待指定 PID 进程退出（用于固定端口重启交接）。"""
    pid = int(pid or 0)
    if pid <= 0 or pid == os.getpid():
        return
    if os.name == "nt":
        SYNCHRONIZE = 0x00100000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return
        try:
            kernel32.WaitForSingleObject(handle, max(100, int(timeout * 1000)))
        finally:
            kernel32.CloseHandle(handle)
        return

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.15)


def spawn_updated_gui(
    exe_path: Path,
    *,
    data_dir: str,
    fixed_port: int = 0,
    disconnect_timeout: float = 5.0,
    handoff_timeout: float = HANDOFF_TIMEOUT,
) -> dict:
    """拉起替换后的新版 GUI 进程；随机端口走同标签无缝交接，固定端口走等待旧 PID 后自动打开。"""
    exe_path = Path(exe_path).resolve()
    env = _clean_child_env()
    popen_kwargs: dict = {
        "env": env,
        "cwd": str(exe_path.parent),
        "close_fds": True,
    }
    if os.name == "nt":
        create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        create_new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        popen_kwargs["creationflags"] = create_new_console | create_new_group

    if fixed_port > 0:
        cmd = [
            str(exe_path),
            "gui",
            "--out",
            str(data_dir),
            "--port",
            str(int(fixed_port)),
            "--disconnect-timeout",
            str(disconnect_timeout),
            "--wait-pid",
            str(os.getpid()),
        ]
        proc = subprocess.Popen(cmd, **popen_kwargs)
        time.sleep(0.6)
        if proc.poll() is not None:
            raise RuntimeError(f"新版本启动失败（退出码 {proc.returncode}），已回滚到当前版本")
        return {"handoff_url": "", "reopen_browser": True, "pid": proc.pid}

    fd, handoff_raw = tempfile.mkstemp(prefix="azp-handoff-", suffix=".json")
    os.close(fd)
    handoff_path = Path(handoff_raw)
    try:
        handoff_path.unlink(missing_ok=True)
    except OSError:
        pass

    cmd = [
        str(exe_path),
        "gui",
        "--out",
        str(data_dir),
        "--port",
        "0",
        "--no-browser",
        "--disconnect-timeout",
        str(disconnect_timeout),
        "--handoff-file",
        str(handoff_path),
    ]
    proc = subprocess.Popen(cmd, **popen_kwargs)
    deadline = time.monotonic() + handoff_timeout
    try:
        while time.monotonic() < deadline:
            if handoff_path.is_file():
                try:
                    info = json.loads(handoff_path.read_text("utf-8"))
                    url = str(info.get("url") or "").strip()
                    if url.startswith("http://127.0.0.1:"):
                        return {"handoff_url": url, "reopen_browser": False, "pid": proc.pid}
                except (OSError, ValueError):
                    pass
            if proc.poll() is not None:
                raise RuntimeError(f"新版本启动失败（退出码 {proc.returncode}），已回滚到当前版本")
            time.sleep(0.15)
        try:
            proc.terminate()
        except OSError:
            pass
        raise RuntimeError("新版本启动超时，已回滚到当前版本")
    finally:
        try:
            handoff_path.unlink(missing_ok=True)
        except OSError:
            pass


def _resolve_expected_sha256(release: dict) -> str:
    sha_url = str(release.get("sha256_url") or "").strip()
    api_digest = parse_asset_digest(release.get("exe_digest"))
    file_digest = ""
    if sha_url:
        file_digest = parse_sha256_text(_download_text(sha_url), ASSET_EXE_NAME)
    if file_digest and api_digest and not hmac.compare_digest(file_digest, api_digest):
        raise ValueError("发布页校验文件与资产摘要不一致，已中止更新")
    expected = file_digest or api_digest
    if not expected:
        raise RuntimeError("最新发布缺少 SHA-256 校验文件，无法安全自动更新，请手动下载")
    return expected


def apply_update_sync(
    *,
    force: bool = False,
    skip_run_check: bool = False,
    exe_path: Path | None = None,
    cancel_event: threading.Event | None = None,
    on_stage: Callable[[str, dict], None] | None = None,
) -> dict:
    """下载、校验并原子替换当前 azp.exe（供 CLI 与 GUI 共用）。"""
    def _emit(stage: str, **extra) -> None:
        if on_stage is not None:
            on_stage(stage, extra)

    cap = self_update_capability(exe_path=exe_path)
    if not cap["supported"]:
        raise RuntimeError(cap["message"] or "当前环境不支持自动替换更新")
    current_exe = Path(cap["exe_path"])

    _emit("preparing")
    release = _fetch_release_info(timeout=max(TIMEOUT, 10))
    latest = release["tag"]
    if not force and _version(latest) <= _version(__version__):
        return {
            "updated": False,
            "current": __version__,
            "latest": latest,
            "url": release["url"],
            "exe_path": str(current_exe),
        }
    if not release.get("exe_url"):
        raise RuntimeError("最新发布中未找到 azp.exe，请前往发布页手动下载")

    if cancel_event is not None and cancel_event.is_set():
        raise UpdateCancelled("已取消更新")

    _emit("downloading", latest=latest, total=int(release.get("exe_size") or 0), downloaded=0, speed=0.0, pct=0.0)
    expected_sha256 = _resolve_expected_sha256(release)

    candidate = current_exe.with_name(f"{current_exe.name}.new")
    try:
        candidate.unlink(missing_ok=True)
    except OSError:
        candidate = current_exe.with_name(f"{current_exe.name}.{os.getpid()}.new")

    try:
        _download_file(
            release["exe_url"],
            candidate,
            expected_size=int(release.get("exe_size") or 0),
            cancel_event=cancel_event,
            on_progress=lambda dl, total, spd: _emit(
                "downloading",
                latest=latest,
                downloaded=dl,
                total=total,
                speed=spd,
                pct=round((dl / total) * 100.0, 1) if total > 0 else 0.0,
            ),
        )
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelled("已取消更新")

        _emit("verifying", latest=latest)
        actual_sha256 = verify_sha256(candidate, expected_sha256)
        verify_candidate_exe(
            candidate,
            latest,
            expected_size=int(release.get("exe_size") or 0),
            skip_run_check=skip_run_check,
        )
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelled("已取消更新")

        _emit("replacing", latest=latest)
        backup = replace_executable(current_exe, candidate)
        return {
            "updated": True,
            "current": __version__,
            "latest": latest,
            "url": release["url"],
            "sha256": actual_sha256,
            "exe_path": str(current_exe),
            "backup_path": str(backup),
        }
    except Exception:
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def is_updating() -> bool:
    with _apply_lock:
        return _apply_state.get("status") in _ACTIVE_APPLY_STATUSES


def apply_status() -> dict:
    with _apply_lock:
        return dict(_apply_state)


def cancel_apply() -> dict:
    with _apply_lock:
        st = _apply_state.get("status")
        if st in ("preparing", "downloading", "verifying"):
            _apply_cancel.set()
            return {"cancelled": True, "status": st}
        return {"cancelled": False, "status": st}


def _set_apply_state(**updates) -> dict:
    with _apply_lock:
        _apply_state.update(updates)
        return dict(_apply_state)


def start_apply(
    *,
    data_dir: str,
    fixed_port: int = 0,
    disconnect_timeout: float = 5.0,
    is_job_running: Callable[[], bool] | None = None,
    on_before_replace: Callable[[], None] | None = None,
    on_restarted: Callable[[], None] | None = None,
    exe_path: Path | None = None,
) -> dict:
    """在后台线程执行 GUI 自更新：下载 → 校验 → 替换 → 拉起新版并回传接管 URL。"""
    if is_job_running is not None and is_job_running():
        raise RuntimeError("当前有后台任务正在运行，请等待完成后再更新工具")

    cap = self_update_capability(exe_path=exe_path)
    if not cap["supported"]:
        raise RuntimeError(cap["message"] or "当前环境不支持自动更新")

    with _apply_lock:
        if _apply_state.get("status") in _ACTIVE_APPLY_STATUSES:
            return dict(_apply_state)
        _apply_cancel.clear()
        with _state_lock:
            rel_url = (_last_release or {}).get("url") or _state.get("url") or RELEASE_URL
            known_latest = str(_state.get("latest") or "")
        _apply_state.clear()
        _apply_state.update(
            {
                "status": "preparing",
                "phase": "preparing",
                "current": __version__,
                "latest": known_latest,
                "downloaded": 0,
                "total": 0,
                "pct": 0.0,
                "speed": 0.0,
                "error": "",
                "url": rel_url,
                "handoff_url": "",
                "reopen_browser": False,
            }
        )
        snapshot = dict(_apply_state)

    def _worker() -> None:
        backup_path: Path | None = None
        current_exe = Path(cap["exe_path"])
        try:
            def _on_stage(stage: str, extra: dict) -> None:
                if stage == "replacing":
                    if is_job_running is not None and is_job_running():
                        raise RuntimeError("检测到后台任务正在运行，已暂停替换，请任务完成后重试")
                    if on_before_replace is not None:
                        on_before_replace()
                updates = {"status": stage, "phase": stage}
                for key in ("latest", "downloaded", "total", "speed", "pct"):
                    if key in extra:
                        updates[key] = extra[key]
                _set_apply_state(**updates)

            res = apply_update_sync(
                exe_path=current_exe,
                cancel_event=_apply_cancel,
                on_stage=_on_stage,
            )
            if not res.get("updated"):
                _set_apply_state(
                    status="error",
                    phase="error",
                    latest=res.get("latest", ""),
                    url=res.get("url", RELEASE_URL),
                    error="当前已是最新版本，无需更新",
                )
                return

            backup_path = Path(res["backup_path"])
            _set_apply_state(
                status="restarting",
                phase="restarting",
                latest=res["latest"],
                url=res["url"],
            )
            handoff = spawn_updated_gui(
                current_exe,
                data_dir=data_dir,
                fixed_port=fixed_port,
                disconnect_timeout=disconnect_timeout,
            )
            _set_apply_state(
                status="restarted",
                phase="restarted",
                latest=res["latest"],
                url=res["url"],
                handoff_url=handoff.get("handoff_url", ""),
                reopen_browser=bool(handoff.get("reopen_browser")),
            )
            if on_restarted is not None:
                on_restarted()
        except UpdateCancelled:
            _set_apply_state(status="cancelled", phase="cancelled", error="")
        except Exception as exc:  # noqa: BLE001
            if backup_path is not None:
                rollback_executable(current_exe, backup_path)
            _set_apply_state(
                status="error",
                phase="error",
                error=str(exc) or "自动更新失败，请前往发布页手动下载",
            )

    threading.Thread(target=_worker, name="azp-self-update", daemon=True).start()
    return snapshot
