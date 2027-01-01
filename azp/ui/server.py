"""本地界面服务：只绑定 127.0.0.1，静态页 + JSON API。

用系统浏览器打开；装上 pywebview 后可以只替换「打开窗口」这一步，
页面与 API 都不需要改。
"""

from __future__ import annotations

import json
import locale
import os
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import __version__, detect, journal, paths, update
from . import backend, channels_swap, jobs

STATIC = Path(__file__).resolve().parent / "static"
TOKEN = secrets.token_urlsafe(24)
MAX_BODY_BYTES = 1 << 20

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
    "/api/channel-info": backend.channel_info,
    "/api/journals": backend.journal_list,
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
        if parsed.path.startswith("/static/"):
            file = (STATIC / parsed.path[len("/static/"):]).resolve()
            if STATIC.resolve() not in file.parents or not file.is_file():
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            ctype = CONTENT_TYPES.get(file.suffix.lower(), "application/octet-stream")
            self._send(200, file.read_bytes(), ctype)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        threading.current_thread()._azp_http = True  # type: ignore[attr-defined]
        if not self._token_ok({}):
            self._json(403, {"ok": False, "error": "forbidden"})
            return
        handler = ROUTES.get(urlparse(self.path).path)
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


def serve(out: str | None = None, port: int = 0, open_browser: bool = True) -> int:
    data_dir = Path(out) if out else paths.default_data_dir()
    detect.MANUAL_FILE = data_dir / "launchers.json"
    journal.JOURNAL_DIR = data_dir / "journal"
    journal.BACKUP_DIR = data_dir / "backup"
    channels_swap.SOURCE_DIR = data_dir / "cn_sources"
    channels_swap.BACKUP_DIR = data_dir / "backup" / "channel"

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.default_out = str(data_dir)  # type: ignore[attr-defined]
    update.start_auto()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/?token={TOKEN}"
    print(f"界面地址：{url}", flush=True)
    print(f"数据目录：{data_dir.resolve()}", flush=True)
    print("关闭浏览器不会结束服务；在本窗口按 Ctrl+C 停止。", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
    return 0