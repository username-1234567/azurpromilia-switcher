"""局域网快传（发送端只读 HTTP 分享 + 接收端同盘硬链接复用与差异拉取）。

安全与边界：
- 发送端严格只暴露目标客户端启动器清单内的游戏文件与启动器索引（_index / manifest.json），
  绝不暴露热更新、配置快照或客户端目录外的任何文件；
- 访问需携带 6 位随机口令（X-Azp-Pin，常数时间校验 + 连续错误限流）；
- 接收端强制直连内网（绕过代理）、逐路径做 safe_rel 校验、支持同盘已有区硬链接复用、
  断点续传、逐文件哈希校验与账本记录。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import hardlinks, hashes, manifest as manifest_mod, native, network, plan, preflight, yostar
from .journal import Entry

CHUNK = 1 << 20
DEFAULT_LAN_WORKERS = 8
_MAX_PIN_FAILS = 10
_PIN_LOCK_SECONDS = 60.0


def local_lan_ips() -> list[str]:
    """发现本机局域网 IPv4 地址（优先默认出口网卡，排除回环与 169.254 链路本地）。"""
    ips: list[str] = []
    seen: set[str] = set()

    def _add(ip: str) -> None:
        text = str(ip or "").strip()
        if not text or text in seen:
            return
        if text.startswith("127.") or text.startswith("169.254.") or text == "0.0.0.0":
            return
        seen.add(text)
        ips.append(text)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            _add(s.getsockname()[0])
    except OSError:
        pass
    if not ips:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                _add(info[4][0])
        except OSError:
            pass
    return ips or ["127.0.0.1"]


def _read_share_inventory(root: Path) -> tuple[str, str, dict[str, dict], list[str]]:
    """读取客户端自带启动器清单，返回 (hash_kind, version, files_map, index_rels)。"""
    root = root.resolve()
    # 1) Manjuu / Jimi: _index/version + _index/<ver>
    ver_path = root / "_index" / "version"
    if ver_path.is_file():
        try:
            vdoc = json.loads(ver_path.read_text("utf-8"))
            ver = str(vdoc.get("version") or "")
            if ver:
                safe_ver = plan.safe_rel(ver)
                idx_file = root / "_index" / safe_ver
                if "/" not in safe_ver and idx_file.is_file():
                    blob = idx_file.read_bytes()
                    text = blob.decode("utf-8", "ignore")
                    if "\x00" in text[:64] or "," not in text[:2000]:
                        text = manifest_mod.decrypt_index(blob)
                    parsed = manifest_mod.parse_index(text, 2)
                    files: dict[str, dict] = {}
                    for rel, info in (parsed.get("files") or {}).items():
                        files[rel] = {
                            "size": int(info["size"]),
                            "hash": str(info["md5"]).lower(),
                        }
                    if files:
                        idx_rels = ["_index/version", f"_index/{safe_ver}"]
                        if (root / "_index" / "paths").is_file():
                            idx_rels.append("_index/paths")
                        return hashes.MD5, ver, files, idx_rels
        except Exception:  # noqa: BLE001
            pass

    # 2) Yostar JP: manifest.json
    yostar_man = root / "manifest.json"
    if yostar_man.is_file():
        try:
            doc = json.loads(yostar_man.read_text("utf-8"))
            raw_files = doc.get("files")
            ver = str(doc.get("version") or "")
            if isinstance(raw_files, list):
                files = {}
                for item in raw_files:
                    if not isinstance(item, dict):
                        continue
                    raw_path = str(item.get("path") or "").lstrip("/")
                    if not raw_path:
                        continue
                    try:
                        rel = plan.safe_rel(raw_path)
                        size = int(item.get("size"))
                    except (TypeError, ValueError):
                        continue
                    files[rel] = {"size": size, "hash": str(item.get("hash") or "").strip()}
                if files:
                    idx_rels = ["manifest.json"]
                    if (root / "game-launcher-config.json").is_file():
                        idx_rels.append("game-launcher-config.json")
                    return hashes.CRC64, ver, files, idx_rels
        except (OSError, ValueError):
            pass

    raise ValueError(f"在 {root} 下未找到可读的启动器清单（_index 或 manifest.json），无法开启局域网分享")


class _LanHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class LanShareServer:
    """只读局域网文件分享服务。"""

    def __init__(self, source_dir: Path, *, region: str = "", port: int = 0, bind_host: str = "0.0.0.0") -> None:
        self.root = Path(source_dir).resolve()
        if not self.root.is_dir():
            raise FileNotFoundError(f"要分享的客户端目录不存在：{self.root}")

        hash_kind, version, files_map, index_rels = _read_share_inventory(self.root)
        self.region = str(region or "")
        self.folder = self.root.name
        self.hash_kind = hash_kind
        self.version = version
        self.pin = f"{secrets.randbelow(1_000_000):06d}"

        # 启动阶段不遍历数万个文件做 resolve/stat，直接以启动器清单建立白名单（毫秒级启动）；
        # 具体文件在收到 /lan/file 请求时再按路径逐个校验边界、重解析点与文件状态。
        self.files_meta: dict[str, dict] = dict(files_map)
        self.index_meta: dict[str, dict] = {}
        total_bytes = sum(int(info.get("size") or 0) for info in self.files_meta.values())

        for rel in index_rels:
            safe = plan.safe_rel(rel)
            fp = (self.root / safe).resolve()
            if not fp.is_relative_to(self.root) or not fp.is_file() or hardlinks._is_reparse_point(fp):
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            self.index_meta[safe] = {"size": st.st_size, "hash": hashes.md5_of(fp)}

        if not self.files_meta:
            raise ValueError(f"目录 {self.root} 中没有与启动器清单匹配的可分享文件")

        self.total_bytes = total_bytes
        self.started_at = time.time()
        self._lock = threading.Lock()
        self._bytes_sent = 0
        self._files_sent = 0
        self._active = 0
        self._pin_fails: dict[str, tuple[int, float]] = {}

        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args) -> None:
                pass

            def _send_json(self, code: int, obj: dict) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                    pass

            def _check_pin(self) -> bool:
                ip = self.client_address[0] if self.client_address else ""
                now = time.monotonic()
                with outer._lock:
                    fails, until = outer._pin_fails.get(ip, (0, 0.0))
                    if until > now:
                        self._send_json(429, {"ok": False, "error": "口令错误次数过多，请稍后再试"})
                        return False
                got = (self.headers.get("X-Azp-Pin") or "").strip()
                if secrets.compare_digest(got, outer.pin):
                    with outer._lock:
                        outer._pin_fails.pop(ip, None)
                    return True
                with outer._lock:
                    fails = fails + 1 if until <= now else 1
                    lock_until = (now + _PIN_LOCK_SECONDS) if fails >= _MAX_PIN_FAILS else 0.0
                    outer._pin_fails[ip] = (fails, lock_until)
                self._send_json(403, {"ok": False, "error": "口令不正确"})
                return False

            def do_GET(self) -> None:  # noqa: N802
                if not self._check_pin():
                    return
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/lan/info":
                    self._send_json(200, {
                        "ok": True,
                        "region": outer.region,
                        "folder": outer.folder,
                        "version": outer.version,
                        "hash_kind": outer.hash_kind,
                        "file_count": len(outer.files_meta),
                        "total_bytes": outer.total_bytes,
                        "files": outer.files_meta,
                        "index_files": outer.index_meta,
                    })
                    return
                if parsed.path == "/lan/file":
                    qs = urllib.parse.parse_qs(parsed.query)
                    raw_rel = (qs.get("path") or [""])[0]
                    try:
                        rel = plan.safe_rel(raw_rel)
                    except ValueError:
                        self._send_json(400, {"ok": False, "error": "非法路径"})
                        return
                    if rel not in outer.files_meta and rel not in outer.index_meta:
                        self._send_json(404, {"ok": False, "error": "文件不存在"})
                        return
                    try:
                        fp = (outer.root / rel).resolve()
                    except OSError:
                        self._send_json(404, {"ok": False, "error": "文件不存在"})
                        return
                    if not fp.is_relative_to(outer.root) or hardlinks._is_reparse_point(fp) or not fp.is_file():
                        self._send_json(404, {"ok": False, "error": "文件不存在"})
                        return
                    self._stream_file(fp)
                    return
                self._send_json(404, {"ok": False, "error": "not found"})

            def _stream_file(self, fp: Path) -> None:
                try:
                    total = fp.stat().st_size
                except OSError:
                    self._send_json(404, {"ok": False, "error": "无法读取文件"})
                    return
                start = 0
                end = total - 1
                status = 200
                rng = (self.headers.get("Range") or "").strip()
                if rng.startswith("bytes=") and total > 0:
                    spec = rng[6:].split(",", 1)[0].strip()
                    if "-" in spec:
                        s_part, e_part = spec.split("-", 1)
                        try:
                            if s_part:
                                start = int(s_part)
                                end = int(e_part) if e_part else (total - 1)
                            else:
                                suffix = int(e_part)
                                start = max(0, total - suffix)
                                end = total - 1
                        except ValueError:
                            start, end = 0, total - 1
                        if start < 0 or start >= total or end < start:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{total}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        end = min(end, total - 1)
                        status = 206

                length = 0 if total == 0 else (end - start + 1)
                with outer._lock:
                    outer._active += 1
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", "no-store")
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.end_headers()
                    if length > 0:
                        sent_here = 0
                        with fp.open("rb") as fh:
                            if start:
                                fh.seek(start)
                            remain = length
                            while remain > 0:
                                chunk = fh.read(min(CHUNK, remain))
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                                remain -= len(chunk)
                                sent_here += len(chunk)
                                with outer._lock:
                                    outer._bytes_sent += len(chunk)
                        if sent_here == length:
                            with outer._lock:
                                outer._files_sent += 1
                    else:
                        with outer._lock:
                            outer._files_sent += 1
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                    pass
                finally:
                    with outer._lock:
                        outer._active = max(0, outer._active - 1)

        self._httpd = _LanHTTPServer((bind_host, int(port)), _Handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="azp-lan-share", daemon=True)
        self._thread.start()

    def status(self) -> dict:
        ips = local_lan_ips()
        urls = [f"http://{ip}:{self.port}" for ip in ips]
        with self._lock:
            bytes_sent = self._bytes_sent
            files_sent = self._files_sent
            active = self._active
        return {
            "running": True,
            "source": str(self.root),
            "region": self.region,
            "folder": self.folder,
            "version": self.version,
            "hash_kind": self.hash_kind,
            "port": self.port,
            "pin": self.pin,
            "url": urls[0],
            "urls": urls,
            "file_count": len(self.files_meta),
            "total_bytes": self.total_bytes,
            "bytes_sent": bytes_sent,
            "files_sent": files_sent,
            "active_transfers": active,
            "started_at": self.started_at,
        }

    def close(self) -> None:
        try:
            self._httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._httpd.server_close()
        except Exception:  # noqa: BLE001
            pass


_SHARE_LOCK = threading.Lock()
_ACTIVE_SHARE: LanShareServer | None = None


def start_share(source_dir: Path | str, *, region: str = "", port: int = 0) -> dict:
    global _ACTIVE_SHARE
    with _SHARE_LOCK:
        if _ACTIVE_SHARE is not None:
            _ACTIVE_SHARE.close()
            _ACTIVE_SHARE = None
        srv = LanShareServer(Path(source_dir), region=region, port=port)
        _ACTIVE_SHARE = srv
        return srv.status()


def stop_share() -> dict:
    global _ACTIVE_SHARE
    with _SHARE_LOCK:
        if _ACTIVE_SHARE is not None:
            _ACTIVE_SHARE.close()
            _ACTIVE_SHARE = None
    return {"running": False}


def share_status() -> dict:
    with _SHARE_LOCK:
        if _ACTIVE_SHARE is None:
            return {"running": False}
        return _ACTIVE_SHARE.status()


def normalize_lan_url(raw: str) -> str:
    text = str(raw or "").strip().rstrip("/")
    if not text:
        raise ValueError("请输入发送端的局域网地址（如 http://192.168.1.25:54321）")
    if "://" not in text:
        text = f"http://{text}"
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("局域网地址格式无效，请检查 IP 和端口")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("局域网地址端口无效") from None
    if port is None:
        raise ValueError("局域网地址缺少端口号（如 192.168.1.25:54321）")
    return f"{parsed.scheme.lower()}://{parsed.netloc}"


def fetch_lan_info(base_url: str, pin: str, *, timeout: float = 10.0) -> dict:
    url = normalize_lan_url(base_url) + "/lan/info"
    clean_pin = str(pin or "").strip()
    if not clean_pin:
        raise ValueError("请输入 6 位连接口令")
    req = urllib.request.Request(url, headers={"X-Azp-Pin": clean_pin, "Accept": "application/json"})
    try:
        with network.urlopen(req, timeout=timeout, proxy_override=("direct", "")) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8", "replace"))
            detail = str(body.get("error") or "")
        except Exception:  # noqa: BLE001
            detail = f"HTTP {exc.code}"
        raise RuntimeError(detail or f"连接发送端失败（HTTP {exc.code}）") from None
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"无法连接局域网发送端：{exc}") from None

    if not isinstance(data, dict) or not data.get("ok") or not isinstance(data.get("files"), dict):
        raise RuntimeError("发送端返回的清单格式无效")
    # 逐条校验相对路径防越界
    clean_files: dict[str, dict] = {}
    for raw_rel, info in data["files"].items():
        if not isinstance(info, dict):
            continue
        rel = plan.safe_rel(raw_rel)
        clean_files[rel] = {"size": int(info["size"]), "hash": str(info.get("hash") or "")}
    clean_idx: dict[str, dict] = {}
    for raw_rel, info in (data.get("index_files") or {}).items():
        if not isinstance(info, dict):
            continue
        rel = plan.safe_rel(raw_rel)
        clean_idx[rel] = {"size": int(info["size"]), "hash": str(info.get("hash") or "")}
    data["files"] = clean_files
    data["index_files"] = clean_idx
    return data


def _candidates_for_rel(rel: str) -> list[str]:
    out = [rel]
    seen = {rel}
    rules: list[tuple[str, str]] = []
    for jp, cn in yostar.PATH_MAP:
        rules.append((jp, cn))
        rules.append((cn, jp))
    for src, dst in rules:
        cand = ""
        if rel == src:
            cand = dst
        elif src.endswith("/") and rel.startswith(src):
            cand = dst + rel[len(src):]
        if cand and cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def _match_hash(path: Path, expect: str, kind: str) -> bool:
    if not expect:
        return True
    if kind == hashes.CRC64:
        got = native.crc64_file(path)
        if got is not None:
            return str(got) == str(expect)
    return hashes.digest(path, kind).lower() == str(expect).lower()


def _download_lan_one(
    base_url: str,
    pin: str,
    rel: str,
    dest: Path,
    size: int,
    expect_hash: str,
    kind: str,
    *,
    retries: int = 3,
    cancel_event: threading.Event | None = None,
    on_chunk=None,
    on_resume=None,
) -> tuple[bool, str]:
    if cancel_event is not None and cancel_event.is_set():
        return False, "已取消"
    dest.parent.mkdir(parents=True, exist_ok=True)
    parts = urllib.parse.urlsplit(base_url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    req_path = "/lan/file?" + urllib.parse.urlencode({"path": rel})
    part = dest.with_suffix(dest.suffix + ".part")

    last_err = ""
    reported = 0
    resumed_reported = 0
    for attempt in range(retries):
        if cancel_event is not None and cancel_event.is_set():
            return False, "已取消"
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            part.unlink(missing_ok=True)
            offset = 0
        if size > 0 and part.exists() and offset == size:
            if _match_hash(part, expect_hash, kind):
                if on_resume is not None and resumed_reported < size:
                    diff = size - resumed_reported
                    on_resume(diff)
                    resumed_reported += diff
                hardlinks.replace_file(part, dest)
                return True, "ok"
            part.unlink(missing_ok=True)
            offset = 0

        headers = {"X-Azp-Pin": pin, "Accept-Encoding": "identity"}
        if offset > 0:
            headers["Range"] = f"bytes={offset}-"

        conn = None
        try:
            if parts.scheme == "https":
                conn = http.client.HTTPSConnection(host, port, timeout=60)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=60)
            conn.request("GET", req_path, headers=headers)
            resp = conn.getresponse()
            if resp.status not in (200, 206):
                body = resp.read(200)
                if resp.status == 416:
                    part.unlink(missing_ok=True)
                    last_err = "HTTP 416"
                    continue
                raise RuntimeError(f"HTTP {resp.status} {body[:80]!r}")

            if size == 0:
                body = resp.read()
                if body:
                    raise RuntimeError("空文件大小异常")
                dest.write_bytes(b"")
                return True, "ok"

            mode = "ab" if (offset > 0 and resp.status == 206) else "wb"
            if mode == "wb":
                offset = 0
                if on_chunk is not None and reported:
                    on_chunk(-reported)
                    reported = 0
                if on_resume is not None and resumed_reported:
                    on_resume(-resumed_reported)
                    resumed_reported = 0
            elif offset > 0 and reported == 0:
                if on_resume is not None:
                    on_resume(offset)
                    resumed_reported += offset
                if on_chunk is not None:
                    on_chunk(offset)
                    reported += offset
            hasher = hashlib.md5() if (mode == "wb" and kind == hashes.MD5) else None
            with part.open(mode) as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        return False, "已取消"
                    block = resp.read(CHUNK)
                    if not block:
                        break
                    fh.write(block)
                    if hasher is not None:
                        hasher.update(block)
                    if on_chunk is not None:
                        on_chunk(len(block))
                        reported += len(block)
            if part.stat().st_size != size:
                last_err = f"大小不符 {part.stat().st_size}/{size}"
                continue
            matched = (
                (hasher.hexdigest().lower() == expect_hash.lower())
                if (hasher is not None and expect_hash)
                else _match_hash(part, expect_hash, kind)
            )
            if not matched:
                part.unlink(missing_ok=True)
                last_err = f"{hashes.label(kind)} 不符"
                continue
            hardlinks.replace_file(part, dest)
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            if cancel_event is not None:
                if cancel_event.wait(0.8 * (attempt + 1)):
                    return False, "已取消"
            else:
                time.sleep(0.8 * (attempt + 1))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
    return False, last_err


def receive_from_lan(
    base_url: str,
    pin: str,
    target_dir: Path | str,
    *,
    share_dirs: list[Path] | None = None,
    workers: int = DEFAULT_LAN_WORKERS,
    journal: Entry | None = None,
    cache: Path | None = None,
    cancel_event: threading.Event | None = None,
    on_progress=None,
    on_rate=None,
) -> dict:
    """从局域网发送端拉取客户端（优先复用同盘本机硬链接，只传差异文件并补齐索引）。"""
    running = preflight.running_games()
    if running:
        raise RuntimeError(
            f"检测到游戏或启动器正在运行（{'、'.join(running)}），请先完全退出后再接收文件"
        )

    url = normalize_lan_url(base_url)
    clean_pin = str(pin or "").strip()
    target = Path(target_dir).resolve()

    def _notify(phase: str, done_f: int, total_f: int, done_b: int, total_b: int, msg: str) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, done_f, total_f, done_b, total_b, msg)
            except Exception:  # noqa: BLE001
                pass

    _notify("连接局域网发送端", 0, 0, 0, 0, "正在获取发送端文件清单…")
    info = fetch_lan_info(url, clean_pin)
    expected_folder = str(info.get("folder") or "")
    if expected_folder and target.name != expected_folder:
        raise ValueError(f"接收目录名应为 {expected_folder}，当前是 {target.name}")

    target.mkdir(parents=True, exist_ok=True)
    kind = str(info.get("hash_kind") or hashes.MD5)
    files_map: dict[str, dict] = info["files"]
    index_map: dict[str, dict] = info["index_files"]

    # 筛选同卷只读复用目录
    peers: list[Path] = []
    try:
        t_dev = target.stat().st_dev
    except OSError:
        t_dev = None
    seen_peers: set[Path] = {target}
    for raw in share_dirs or []:
        try:
            cand = Path(raw).resolve()
            if cand in seen_peers or not cand.is_dir():
                continue
            plan.validate_dirs(cand, target)
            if t_dev is not None and cand.stat().st_dev != t_dev:
                continue
            seen_peers.add(cand)
            peers.append(cand)
        except (OSError, ValueError):
            continue

    _notify("核对本地可复用文件", 0, len(files_map), 0, 0, "正在比对本地已有文件…")
    skipped_files = 0
    to_link: list[tuple[str, Path, int]] = []
    to_pull: list[str] = []

    last_scan_emit = 0.0
    total_scan = len(files_map)
    for idx, (rel, meta) in enumerate(files_map.items(), 1):
        if cancel_event is not None and cancel_event.is_set():
            break
        sz = int(meta["size"])
        expect = str(meta["hash"])
        dst = target / rel
        already_ok = False
        if dst.is_file():
            try:
                if dst.stat().st_size == sz and _match_hash(dst, expect, kind):
                    skipped_files += 1
                    already_ok = True
            except OSError:
                pass
        if not already_ok:
            linked_src: Path | None = None
            if peers:
                cands = _candidates_for_rel(rel)
                for peer in peers:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    for p_rel in cands:
                        cand = peer / p_rel
                        try:
                            if cand.is_file() and cand.stat().st_size == sz and _match_hash(cand, expect, kind):
                                linked_src = cand
                                break
                        except OSError:
                            continue
                    if linked_src is not None:
                        break
            if linked_src is not None:
                to_link.append((rel, linked_src, sz))
            else:
                to_pull.append(rel)
        now = time.monotonic()
        if idx == total_scan or idx % 200 == 0 or (now - last_scan_emit) >= 0.25:
            last_scan_emit = now
            _notify("核对本地可复用文件", idx, total_scan, 0, 0, f"已比对 {idx:,}/{total_scan:,}")

    if cancel_event is not None and cancel_event.is_set():
        return {"cancelled": True, "linked": 0, "downloaded": 0, "skipped": skipped_files, "failed": 0}

    pull_bytes = sum(int(files_map[r]["size"]) for r in to_pull)
    free_bytes = shutil.disk_usage(target).free
    if pull_bytes > free_bytes:
        raise RuntimeError(
            f"目标盘可用空间不足：局域网接收需要 {pull_bytes / 2**30:.2f} GiB，"
            f"当前仅剩 {free_bytes / 2**30:.2f} GiB"
        )

    print(
        f"局域网接收 → {target}：跳过已有 {skipped_files:,} 个，"
        f"本机硬链接复用 {len(to_link):,} 个，局域网拉取 {len(to_pull):,} 个（{pull_bytes / 2**30:.2f} GiB）"
    )

    linked = 0
    failed: list[tuple[str, str]] = []
    downloaded = 0
    done_bytes = 0
    index_written = 0
    try:
        if to_link:
            _notify("建立硬链接", 0, len(to_link), 0, 0, f"正在复用 {len(to_link):,} 个本地硬链接…")
            for idx, (rel, src, sz) in enumerate(to_link, 1):
                if cancel_event is not None and cancel_event.is_set():
                    break
                dst = target / rel
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if dst.exists():
                        dst.unlink()
                    os.link(src, dst)
                    linked += 1
                    if journal is not None:
                        journal.add_created(dst, sz)
                except OSError:
                    to_pull.append(rel)
                if idx % 50 == 0 or idx == len(to_link):
                    _notify("建立硬链接", idx, len(to_link), 0, 0, f"硬链接 {idx:,}/{len(to_link):,}")

        # 局域网并发拉取差异文件
        pull_total_bytes = sum(int(files_map[r]["size"]) for r in to_pull)
        inflight = 0
        resumed_total = 0
        lock = threading.Lock()
        last_emit = 0.0

        def _emit_pull_locked(force: bool = False) -> tuple[int, int, int, int] | None:
            nonlocal last_emit
            now = time.monotonic()
            if not force and (now - last_emit) < 0.2:
                return None
            last_emit = now
            cur_b = min(done_bytes + inflight, pull_total_bytes)
            net_b = max(done_bytes + inflight - resumed_total, 0)
            return downloaded, cur_b, net_b, max(pull_total_bytes - cur_b, 0)

        def _send_pull(snap: tuple[int, int, int, int] | None) -> None:
            if snap is None:
                return
            _notify(
                "局域网接收",
                snap[0],
                len(to_pull),
                snap[1],
                pull_total_bytes,
                f"已接收 {snap[0]:,}/{len(to_pull):,}",
            )
            if on_rate is not None:
                on_rate(snap[2], pull_total_bytes, snap[3])

        def _pull_one(rel: str) -> None:
            nonlocal downloaded, done_bytes, inflight, resumed_total
            if cancel_event is not None and cancel_event.is_set():
                return
            meta = files_map[rel]
            sz = int(meta["size"])
            dest = target / rel
            existed = dest.exists()
            local_rep = 0
            local_resumed = 0

            def _on_chunk(delta: int) -> None:
                nonlocal inflight, local_rep
                if not delta:
                    return
                snap = None
                with lock:
                    local_rep = max(0, local_rep + delta)
                    inflight = max(0, inflight + delta)
                    if delta > 0:
                        snap = _emit_pull_locked(force=False)
                _send_pull(snap)

            def _on_resume(delta: int) -> None:
                nonlocal resumed_total, local_resumed
                if not delta:
                    return
                with lock:
                    local_resumed = max(0, local_resumed + delta)
                    resumed_total = max(0, resumed_total + delta)

            ok, msg = _download_lan_one(
                url, clean_pin, rel, dest, sz, str(meta["hash"]), kind,
                cancel_event=cancel_event, on_chunk=_on_chunk, on_resume=_on_resume,
            )
            with lock:
                inflight = max(0, inflight - local_rep)
                if ok:
                    downloaded += 1
                    done_bytes += sz
                    if not existed and journal is not None:
                        journal.add_created(dest, sz)
                else:
                    if local_resumed:
                        resumed_total = max(0, resumed_total - local_resumed)
                    failed.append((rel, msg))
                snap = _emit_pull_locked(force=True)
            _send_pull(snap)

        if to_pull and not (cancel_event is not None and cancel_event.is_set()):
            with lock:
                init_snap = _emit_pull_locked(force=True)
            _send_pull(init_snap)
            with ThreadPoolExecutor(max_workers=max(1, min(32, workers))) as pool:
                list(pool.map(_pull_one, to_pull))

        # 全部成功且未取消时拉取启动器索引文件
        if not failed and not (cancel_event is not None and cancel_event.is_set()):
            for rel, meta in index_map.items():
                dest = target / rel
                if journal is not None and dest.exists():
                    journal.backup(dest)
                ok, msg = _download_lan_one(
                    url, clean_pin, rel, dest, int(meta["size"]), str(meta["hash"]), hashes.MD5,
                    cancel_event=cancel_event,
                )
                if ok:
                    index_written += 1
                    if journal is not None:
                        journal.add_created(dest, int(meta["size"]))
                else:
                    failed.append((rel, msg))
    finally:
        if journal is not None and (journal.created or journal.backups):
            journal.save()

    return {
        "target": str(target),
        "folder": expected_folder,
        "version": str(info.get("version") or ""),
        "skipped": skipped_files,
        "linked": linked,
        "downloaded": downloaded,
        "downloaded_bytes": done_bytes,
        "index_written": index_written,
        "failed": len(failed),
        "failed_items": [[p, m] for p, m in failed[:20]],
        "cancelled": bool(cancel_event is not None and cancel_event.is_set()),
    }
