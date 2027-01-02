"""本地界面服务：只绑定 127.0.0.1，静态页 + JSON API。

用系统浏览器打开；装上 pywebview 后可以只替换「打开窗口」这一步，
页面与 API 都不需要改。
"""

from __future__ import annotations

import json
import locale
import os
import secrets
import select
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import __version__, detect, journal, lan, network, paths, update
from . import backend, channels_swap, jobs

STATIC = Path(__file__).resolve().parent / "static"
TOKEN = secrets.token_urlsafe(24)
MAX_BODY_BYTES = 1 << 20
DEFAULT_DISCONNECT_TIMEOUT = 5.0


class _ClientTracker:
    """跟踪通过 /api/events 连接的浏览器页签；全部断开超过阈值后触发自动退出。"""

    def __init__(self, timeout: float = DEFAULT_DISCONNECT_TIMEOUT) -> None:
        self.timeout = max(0.0, float(timeout))
        self._lock = threading.Lock()
        self.active = 0
        self.has_connected = False
        self.disconnected_at: float | None = None
        self.stop_event = threading.Event()
        self._waiting_job_logged = False

    def connect(self) -> None:
        with self._lock:
            self.active += 1
            self.has_connected = True
            self.disconnected_at = None
            self._waiting_job_logged = False

    def disconnect(self) -> None:
        with self._lock:
            self.active = max(0, self.active - 1)
            if self.active == 0 and self.has_connected:
                self.disconnected_at = time.monotonic()

    def should_shutdown(self, *, job_running: bool = False) -> tuple[bool, bool]:
        """返回 (should_shutdown, should_log_waiting_job)。"""
        if self.timeout <= 0:
            return False, False
        with self._lock:
            if not self.has_connected or self.active > 0 or self.disconnected_at is None:
                return False, False
            if job_running:
                self.disconnected_at = time.monotonic()
                if not self._waiting_job_logged:
                    self._waiting_job_logged = True
                    return False, True
                return False, False
            return (time.monotonic() - self.disconnected_at) >= self.timeout, False


class _GuiHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

CONTENT_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}

ROUTES = {
    "/api/detect": backend.detect_all,
    "/api/update-status": lambda payload: update.status(),
    "/api/update-check": lambda payload: update.check(manual=True),
    "/api/update-progress": lambda payload: update.apply_status(),
    "/api/update-cancel": lambda payload: update.cancel_apply(),
    "/api/add-launcher": backend.add_launcher,
    "/api/pick-dir": backend.pick_dir,
    "/api/plan": backend.plan_preview,

    "/api/open": backend.open_path,
    "/api/open-data-dir": backend.open_data_dir,
    "/api/migrate-out": backend.migrate_out,
    "/api/open-url": backend.open_url,
    "/api/open-installer": backend.open_installer,
    "/api/launch-game": backend.launch_game,
    "/api/launch-status": backend.launch_status,
    "/api/stop-game": backend.stop_game,
    "/api/profiles": backend.profiles_list,
    "/api/profile-save": backend.profile_save,
    "/api/profile-apply": backend.profile_apply,
    "/api/profile-delete": backend.profile_delete,
    "/api/network-config": backend.network_config,
    "/api/network-probe": backend.network_probe,
    "/api/create-shortcut": backend.create_shortcut,
    "/api/lan-start": backend.lan_start,
    "/api/lan-stop": backend.lan_stop,
    "/api/lan-status": backend.lan_status,
    "/api/lan-probe": backend.lan_probe,
    "/api/channel-info": backend.channel_info,
    "/api/journals": backend.journal_list,
    "/api/journal-clean-preview": backend.journal_clean_preview,
    "/api/regions": backend.regions_info,
    "/api/run": jobs.start,
    "/api/job": jobs.get,
    "/api/cancel": jobs.cancel,
}


def _normalize_lang_tag(tag: str) -> str:
    low = str(tag or "").strip().lower().replace("_", "-")
    if not low:
        return ""
    if low == "ja" or low.startswith("ja-"):
        return "ja"
    if any(low.startswith(p) for p in ("zh-tw", "zh-hk", "zh-mo", "zh-hant")):
        return "zh-TW"
    if low == "zh" or any(low.startswith(p) for p in ("zh-cn", "zh-sg", "zh-hans")):
        return "zh-CN"
    return ""


def detect_os_lang() -> str:
    """检测操作系统界面语言，映射为 zh-CN / zh-TW / ja；未匹配返回空串。"""
    if os.name == "nt":
        try:
            import ctypes

            lcid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            primary = lcid & 0x3FF
            if primary == 0x11:  # LANG_JAPANESE
                return "ja"
            if lcid in (0x0404, 0x0C04, 0x1404, 0x7C04):  # TW / HK / MO / Hant
                return "zh-TW"
            if primary == 0x04:  # LANG_CHINESE
                return "zh-CN"
        except Exception:  # noqa: BLE001
            pass
    try:
        loc = locale.getlocale()[0] or ""
        mapped = _normalize_lang_tag(loc)
        if mapped:
            return mapped
    except Exception:  # noqa: BLE001
        pass
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        mapped = _normalize_lang_tag(os.environ.get(env_key, "").split(".", 1)[0])
        if mapped:
            return mapped
    return ""


def detect_request_lang(accept_lang: str = "") -> str:
    """结合 HTTP Accept-Language 与系统语言推导界面语言。"""
    for raw in str(accept_lang or "").split(","):
        part = raw.split(";", 1)[0].strip()
        mapped = _normalize_lang_tag(part)
        if mapped:
            return mapped
    return detect_os_lang()


class Handler(BaseHTTPRequestHandler):
    server_version = f"azp-ui/{__version__}"

    def log_message(self, fmt, *args) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            # 浏览器刷新、切页或关闭时提前断开连接属于正常现象，不打印冗余堆栈
            pass

    def _json(self, code: int, data: dict) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _token_ok(self, query: dict[str, list[str]]) -> bool:
        token = (query.get("token") or [""])[0] or self.headers.get("X-Azp-Token", "")
        return secrets.compare_digest(token, TOKEN)

    def do_GET(self) -> None:  # noqa: N802
        threading.current_thread()._azp_http = True  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path in ("/", "/index.html"):
            if not self._token_ok(query):
                self._send(403, b"forbidden", "text/plain; charset=utf-8")
                return
            html = (STATIC / "index.html").read_text("utf-8")
            sys_lang = detect_os_lang()
            html = (
                html.replace("__AZP_TOKEN__", TOKEN)
                .replace("__AZP_VERSION__", __version__)
                .replace("__AZP_SYS_LANG__", sys_lang)
            )
            self._send(200, html.encode("utf-8"),
                       "text/html; charset=utf-8")
            return
        if parsed.path == "/api/events":
            if not self._token_ok(query):
                self._send(403, b"forbidden", "text/plain; charset=utf-8")
                return
            self._serve_events()
            return
        if parsed.path.startswith("/static/"):
            file = (STATIC / parsed.path[len("/static/"):]).resolve()
            if STATIC.resolve() not in file.parents or not file.is_file():
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            ctype = CONTENT_TYPES.get(file.suffix.lower(), "application/octet-stream")
            self._send(200, file.read_bytes(), ctype)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def _serve_events(self) -> None:
        tracker: _ClientTracker | None = getattr(self.server, "client_tracker", None)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b"retry: 1000\n: connected\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            return

        if tracker is not None:
            tracker.connect()
        stop_event = tracker.stop_event if tracker is not None else threading.Event()
        last_ping = time.monotonic()
        try:
            while not stop_event.is_set():
                try:
                    readable, _, _ = select.select([self.connection], [], [], 0.25)
                except (OSError, ValueError):
                    break
                if readable:
                    try:
                        peek = self.connection.recv(1, socket.MSG_PEEK)
                    except OSError:
                        break
                    if not peek:
                        break
                    try:
                        if not self.connection.recv(4096):
                            break
                    except OSError:
                        break
                now = time.monotonic()
                if now - last_ping >= 1.5:
                    try:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                        break
                    last_ping = now
        finally:
            if tracker is not None:
                tracker.disconnect()

    def _handle_update_apply(self, payload: dict) -> dict:
        starter = getattr(self.server, "start_self_update", None)
        if callable(starter):
            return starter()
        return update.start_apply(
            data_dir=str(payload.get("out") or getattr(self.server, "default_out", "") or paths.default_data_dir()),
            fixed_port=int(getattr(self.server, "fixed_port", 0) or 0),
            disconnect_timeout=float(getattr(self.server, "disconnect_timeout", DEFAULT_DISCONNECT_TIMEOUT)),
            is_job_running=jobs.is_running,
            on_before_replace=lan.stop_share,
        )

    def do_POST(self) -> None:  # noqa: N802
        threading.current_thread()._azp_http = True  # type: ignore[attr-defined]
        if not self._token_ok({}):
            self._json(403, {"ok": False, "error": "forbidden"})
            return
        route_path = urlparse(self.path).path
        handler = self._handle_update_apply if route_path == "/api/update-apply" else ROUTES.get(route_path)
        if handler is None:
            self._json(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json(400, {"ok": False, "error": "无效的 Content-Length"})
            return
        if length < 0:
            self._json(400, {"ok": False, "error": "无效的 Content-Length"})
            return
        if length > MAX_BODY_BYTES:
            self._json(413, {"ok": False, "error": "请求体过大"})
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是对象")
            default_out = getattr(self.server, "default_out", None)
            if default_out and not payload.get("out"):
                payload["out"] = default_out
            result = handler(payload)
        except Exception as exc:  # noqa: BLE001
            self._json(200, {"ok": False, "error": str(exc)})
            return
        data = {"ok": True}
        data.update(result or {})
        self._json(200, data)


def serve(
    out: str | None = None,
    port: int = 0,
    open_browser: bool = True,
    disconnect_timeout: float = DEFAULT_DISCONNECT_TIMEOUT,
    handoff_file: str | None = None,
    wait_pid: int = 0,
) -> int:
    if wait_pid > 0:
        update.wait_for_pid_exit(wait_pid)
    update.cleanup_stale_files()

    data_dir = Path(out) if out else paths.default_data_dir()
    detect.MANUAL_FILE = data_dir / "launchers.json"
    journal.JOURNAL_DIR = data_dir / "journal"
    journal.BACKUP_DIR = data_dir / "backup"
    channels_swap.SOURCE_DIR = data_dir / "cn_sources"
    channels_swap.BACKUP_DIR = data_dir / "backup" / "channel"
    network.load_config(data_dir)

    tracker = _ClientTracker(timeout=disconnect_timeout)
    httpd = _GuiHTTPServer(("127.0.0.1", port), Handler)
    httpd.default_out = str(data_dir)  # type: ignore[attr-defined]
    httpd.client_tracker = tracker  # type: ignore[attr-defined]
    httpd.fixed_port = int(port or 0)  # type: ignore[attr-defined]
    httpd.disconnect_timeout = float(disconnect_timeout)  # type: ignore[attr-defined]

    def _schedule_shutdown(delay: float = 2.0) -> None:
        def _stop() -> None:
            tracker.stop_event.set()
            httpd.shutdown()
        threading.Timer(max(0.2, float(delay)), _stop).start()

    httpd.start_self_update = lambda: update.start_apply(  # type: ignore[attr-defined]
        data_dir=str(data_dir),
        fixed_port=int(port or 0),
        disconnect_timeout=float(disconnect_timeout),
        is_job_running=jobs.is_running,
        on_before_replace=lan.stop_share,
        on_restarted=lambda: _schedule_shutdown(2.0),
    )

    update.start_auto()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/?token={TOKEN}"
    if handoff_file:
        update.write_handoff_file(handoff_file, url, __version__)
    print(f"界面地址：{url}", flush=True)
    print(f"数据目录：{data_dir.resolve()}", flush=True)
    if tracker.timeout > 0:
        secs = int(tracker.timeout) if tracker.timeout.is_integer() else tracker.timeout
        print(f"浏览器断开连接超过 {secs} 秒将自动退出；也可在本窗口按 Ctrl+C 手动停止。", flush=True)
    else:
        print("关闭浏览器不会结束服务；在本窗口按 Ctrl+C 停止。", flush=True)

    def _watch_clients() -> None:
        while not tracker.stop_event.wait(0.25):
            should_stop, log_wait = tracker.should_shutdown(
                job_running=jobs.is_running() or update.is_updating()
            )
            if log_wait:
                print("浏览器已断开，等待当前后台任务完成后自动退出…", flush=True)
            if should_stop:
                secs = int(tracker.timeout) if tracker.timeout.is_integer() else tracker.timeout
                print(f"检测到浏览器断开连接超过 {secs} 秒，正在关闭服务…", flush=True)
                tracker.stop_event.set()
                httpd.shutdown()
                return

    if tracker.timeout > 0:
        threading.Thread(target=_watch_clients, name="azp-client-watch", daemon=True).start()

    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        tracker.stop_event.set()
        lan.stop_share()
        httpd.server_close()
    return 0