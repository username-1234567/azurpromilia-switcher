"""网络代理配置（系统代理 / 直连 / HTTP / SOCKS5）与 CDN 节点测速择优。

纯 Python 标准库实现（零额外三方依赖），同时覆盖：
- `urllib.request`（api.py / yostar.py / manifest.py 接口与清单请求）
- `http.client` 长连接池（fetch.py / game_update.py / repair.py 多线程大文件下载）
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROXY_ENV = "AZP_PROXY"
VALID_MODES = ("system", "direct", "custom")
_SUPPORTED_PROXY_SCHEMES = {"http", "https", "socks5", "socks5h"}

_LOCK = threading.Lock()
_ORIG_URLOPEN = urllib.request.urlopen
_CONFIG: dict[str, object] = {
    "mode": "system",
    "url": "",
    "auto_cdn": True,
    "configured": False,
}


def redact_proxy(url: str) -> str:
    """隐藏代理地址里的用户名和密码，避免写入日志或诊断报告。"""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return "<invalid-proxy>"
    if not parsed.username and not parsed.password:
        return text
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    return urllib.parse.urlunsplit((parsed.scheme, f"***@{host}{port}", parsed.path, parsed.query, ""))


def parse_proxy(mode: str | None = None, url: str | None = None) -> tuple[str, str]:
    """解析并校验代理配置，返回 (mode, normalized_url)。"""
    raw_mode = str(mode or "").strip().lower()
    raw_url = str(url or "").strip()

    if not raw_mode:
        low_url = raw_url.lower()
        if not low_url or low_url == "system":
            return "system", ""
        if low_url in ("direct", "none", "off"):
            return "direct", ""
        raw_mode = "custom"

    if raw_mode in ("none", "off"):
        raw_mode = "direct"
    if raw_mode not in VALID_MODES:
        raise ValueError(f"不支持的代理模式：{mode}（仅支持 system / direct / custom）")
    if raw_mode in ("system", "direct"):
        return raw_mode, ""

    if not raw_url:
        raise ValueError("选择自定义代理时请填写代理地址（如 http://127.0.0.1:7890 或 socks5://127.0.0.1:1080）")
    if any(ch in raw_url for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise ValueError("代理地址不能包含空格或控制字符")

    candidate = raw_url if "://" in raw_url else f"http://{raw_url}"
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError as exc:
        raise ValueError(f"代理地址格式无效：{exc}") from None

    scheme = parsed.scheme.lower()
    if scheme not in _SUPPORTED_PROXY_SCHEMES:
        raise ValueError(f"不支持的代理协议 {scheme}://（支持 http / https / socks5 / socks5h）")
    if not parsed.hostname:
        raise ValueError("代理地址缺少主机名或 IP")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("代理端口无效（需为 1–65535 之间的整数）") from None
    if port is None or not (1 <= port <= 65535):
        raise ValueError("代理地址缺少有效端口（1–65535），例如 127.0.0.1:7890")

    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    auth = ""
    if parsed.username is not None:
        user = urllib.parse.quote(urllib.parse.unquote(parsed.username), safe="")
        if parsed.password is not None:
            pwd = urllib.parse.quote(urllib.parse.unquote(parsed.password), safe="")
            auth = f"{user}:{pwd}@"
        else:
            auth = f"{user}@"
    normalized = f"{scheme}://{auth}{host}:{port}"
    return "custom", normalized


def configure(
    *,
    mode: str | None = None,
    url: str | None = None,
    auto_cdn: bool | None = None,
) -> dict:
    """更新运行时全局网络配置。"""
    with _LOCK:
        cur_mode = str(_CONFIG["mode"])
        cur_url = str(_CONFIG["url"])
        cur_cdn = bool(_CONFIG["auto_cdn"])
    if mode is not None or url is not None:
        cur_mode, cur_url = parse_proxy(mode, url)
    if auto_cdn is not None:
        cur_cdn = bool(auto_cdn)
    with _LOCK:
        _CONFIG["mode"] = cur_mode
        _CONFIG["url"] = cur_url
        _CONFIG["auto_cdn"] = cur_cdn
        _CONFIG["configured"] = True
    return get_config()


def get_config() -> dict:
    """读取当前生效的网络配置；未显式设置时优先回退 AZP_PROXY 环境变量。"""
    with _LOCK:
        configured = bool(_CONFIG["configured"])
        mode = str(_CONFIG["mode"])
        url = str(_CONFIG["url"])
        auto_cdn = bool(_CONFIG["auto_cdn"])
    if not configured:
        env_raw = os.environ.get(PROXY_ENV, "").strip()
        if env_raw:
            try:
                mode, url = parse_proxy(None, env_raw)
            except ValueError:
                pass
    return {"mode": mode, "url": url, "auto_cdn": auto_cdn}


def config_path(data_dir: Path) -> Path:
    return Path(data_dir) / "network.json"


def load_config(data_dir: Path) -> dict:
    fp = config_path(data_dir)
    if fp.is_file():
        try:
            raw = json.loads(fp.read_text("utf-8"))
            if isinstance(raw, dict):
                return configure(
                    mode=str(raw.get("mode") or "system"),
                    url=str(raw.get("url") or ""),
                    auto_cdn=bool(raw.get("auto_cdn", True)),
                )
        except (OSError, ValueError):
            pass
    return get_config()


def save_config(data_dir: Path, *, mode: str, url: str = "", auto_cdn: bool = True) -> dict:
    cfg = configure(mode=mode, url=url, auto_cdn=auto_cdn)
    fp = config_path(data_dir)
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, fp)
    return cfg


def _resolve_proxy_url(target_scheme: str, target_host: str,
                       proxy_override: tuple[str, str] | None = None) -> str:
    """根据当前代理配置与目标主机，返回本次连接应使用的代理 URL（空串表示直连）。"""
    if proxy_override is not None:
        mode, url = proxy_override
    else:
        cfg = get_config()
        mode, url = str(cfg["mode"]), str(cfg["url"])

    if mode == "direct":
        return ""
    # 本机回环永不走代理
    low_host = (target_host or "").strip().lower().strip("[]")
    if low_host in ("127.0.0.1", "localhost", "::1"):
        return ""
    if mode == "custom":
        return url

    # system 模式：读取系统代理（Windows 注册表 WinINET + 环境变量）
    if urllib.request.proxy_bypass(target_host):
        return ""
    proxies = urllib.request.getproxies()
    cand = (
        proxies.get(target_scheme.lower())
        or proxies.get("https")
        or proxies.get("http")
        or proxies.get("all")
        or ""
    ).strip()
    if not cand:
        return ""
    if "://" not in cand:
        cand = f"http://{cand}"
    try:
        _, norm = parse_proxy("custom", cand)
        return norm
    except ValueError:
        return ""


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("SOCKS5 代理连接提前关闭")
        buf.extend(chunk)
    return bytes(buf)


def _socks5_connect(
    proxy_host: str,
    proxy_port: int,
    target_host: str,
    target_port: int,
    timeout: float = 30.0,
    username: str | None = None,
    password: str | None = None,
) -> socket.socket:
    """纯标准库 RFC 1928 / RFC 1929 SOCKS5 握手（代理侧域名解析 ATYP=0x03）。"""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        if username is not None:
            methods = b"\x00\x02"
        else:
            methods = b"\x00"
        sock.sendall(bytes([0x05, len(methods)]) + methods)
        ver, chosen = _recv_exact(sock, 2)
        if ver != 0x05:
            raise OSError(f"SOCKS5 握手响应版本异常：{ver}")
        if chosen == 0xFF:
            raise OSError("SOCKS5 代理拒绝了认证方式")
        if chosen == 0x02:
            if username is None:
                raise OSError("SOCKS5 代理需要用户名和密码")
            u_bytes = username.encode("utf-8")
            p_bytes = (password or "").encode("utf-8")
            if len(u_bytes) > 255 or len(p_bytes) > 255:
                raise OSError("SOCKS5 凭据长度超过 255 字节")
            sock.sendall(bytes([0x01, len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes)
            auth_ver, status = _recv_exact(sock, 2)
            if auth_ver != 0x01 or status != 0x00:
                raise OSError("SOCKS5 代理认证失败")
        elif chosen != 0x00:
            raise OSError(f"不支持的 SOCKS5 认证方式：{chosen}")

        host_bytes = target_host.encode("idna")
        if len(host_bytes) > 255:
            raise OSError("目标主机名过长")
        req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", target_port)
        sock.sendall(req)

        rep = _recv_exact(sock, 4)
        if rep[0] != 0x05 or rep[1] != 0x00:
            raise OSError(f"SOCKS5 连接目标失败（错误码 {rep[1]}）")
        atyp = rep[3]
        if atyp == 0x01:
            _recv_exact(sock, 4 + 2)
        elif atyp == 0x03:
            dlen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, dlen + 2)
        elif atyp == 0x04:
            _recv_exact(sock, 16 + 2)
        else:
            raise OSError(f"未知的 SOCKS5 地址类型：{atyp}")
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _proxy_auth_headers(parsed_proxy: urllib.parse.SplitResult) -> dict[str, str]:
    if parsed_proxy.username is None:
        return {}
    user = urllib.parse.unquote(parsed_proxy.username)
    pwd = urllib.parse.unquote(parsed_proxy.password or "")
    token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
    return {"Proxy-Authorization": f"Basic {token}"}


class _SocksHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port=None, *, proxy_url: str, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs):
        super().__init__(host, port, timeout=timeout, **kwargs)
        self._proxy_parsed = urllib.parse.urlsplit(proxy_url)

    def connect(self) -> None:
        p = self._proxy_parsed
        user = urllib.parse.unquote(p.username) if p.username is not None else None
        pwd = urllib.parse.unquote(p.password or "") if p.username is not None else None
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else 30.0
        self.sock = _socks5_connect(
            p.hostname or "127.0.0.1",
            int(p.port or 1080),
            self.host,
            int(self.port or 80),
            timeout=timeout,
            username=user,
            password=pwd,
        )


class _SocksHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port=None, *, proxy_url: str, timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
                 context=None, **kwargs):
        super().__init__(host, port, timeout=timeout, context=context, **kwargs)
        self._proxy_parsed = urllib.parse.urlsplit(proxy_url)

    def connect(self) -> None:
        p = self._proxy_parsed
        user = urllib.parse.unquote(p.username) if p.username is not None else None
        pwd = urllib.parse.unquote(p.password or "") if p.username is not None else None
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else 30.0
        raw_sock = _socks5_connect(
            p.hostname or "127.0.0.1",
            int(p.port or 1080),
            self.host,
            int(self.port or 443),
            timeout=timeout,
            username=user,
            password=pwd,
        )
        ctx = self._context or ssl.create_default_context()
        self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)


def make_connection(
    url: str,
    *,
    timeout: float = 60.0,
    proxy_override: tuple[str, str] | None = None,
) -> tuple[http.client.HTTPConnection, str]:
    """按当前代理配置创建 HTTP(S)Connection，并返回 (conn, request_target)。"""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"不支持的协议：{url}")
    host = parts.hostname or ""
    if not host:
        raise ValueError(f"URL 缺少主机名：{url}")
    port = parts.port or (443 if scheme == "https" else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

    proxy_url = _resolve_proxy_url(scheme, host, proxy_override=proxy_override)
    if not proxy_url:
        if scheme == "https":
            return http.client.HTTPSConnection(parts.netloc, timeout=timeout), path
        return http.client.HTTPConnection(parts.netloc, timeout=timeout), path

    p = urllib.parse.urlsplit(proxy_url)
    pscheme = p.scheme.lower()
    if pscheme in ("socks5", "socks5h"):
        if scheme == "https":
            return _SocksHTTPSConnection(host, port, proxy_url=proxy_url, timeout=timeout), path
        return _SocksHTTPConnection(host, port, proxy_url=proxy_url, timeout=timeout), path

    # HTTP / HTTPS 代理
    phost = p.hostname or "127.0.0.1"
    pport = int(p.port or 8080)
    pheaders = _proxy_auth_headers(p)
    if scheme == "https":
        conn = http.client.HTTPSConnection(phost, pport, timeout=timeout)
        conn.set_tunnel(host, port, headers=pheaders or None)
        return conn, path
    conn = http.client.HTTPConnection(phost, pport, timeout=timeout)
    return conn, url


class _SocksHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, proxy_url: str):
        super().__init__()
        self._proxy_url = proxy_url

    def http_open(self, req):
        return self.do_open(
            lambda host, **kw: _SocksHTTPConnection(host, proxy_url=self._proxy_url, **kw),
            req,
        )


class _SocksHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, proxy_url: str):
        super().__init__()
        self._proxy_url = proxy_url

    def https_open(self, req):
        return self.do_open(
            lambda host, **kw: _SocksHTTPSConnection(host, proxy_url=self._proxy_url, **kw),
            req,
        )


def urlopen(
    req_or_url: str | urllib.request.Request,
    *,
    timeout: float = 30.0,
    proxy_override: tuple[str, str] | None = None,
):
    """支持系统代理 / 直连 / HTTP / SOCKS5 的 urllib.request.urlopen 封装。"""
    full_url = req_or_url.full_url if isinstance(req_or_url, urllib.request.Request) else str(req_or_url)
    parts = urllib.parse.urlsplit(full_url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"不支持的请求协议：{full_url[:80]}")

    if proxy_override is None and urllib.request.urlopen is not _ORIG_URLOPEN:
        cfg = get_config()
        if cfg["mode"] == "system":
            return urllib.request.urlopen(req_or_url, timeout=timeout)

    proxy_url = _resolve_proxy_url(scheme, parts.hostname or "", proxy_override=proxy_override)
    if not proxy_url:
        if proxy_override is None and get_config()["mode"] == "system":
            return urllib.request.urlopen(req_or_url, timeout=timeout)
        # 显式使用空 ProxyHandler，避免直连模式仍被系统环境变量劫持
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req_or_url, timeout=timeout)

    pscheme = urllib.parse.urlsplit(proxy_url).scheme.lower()
    if pscheme in ("socks5", "socks5h"):
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _SocksHTTPHandler(proxy_url),
            _SocksHTTPSHandler(proxy_url),
        )
        return opener.open(req_or_url, timeout=timeout)

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    return opener.open(req_or_url, timeout=timeout)


def extract_cdn_hosts(items: list[str]) -> list[str]:
    """从 CDN URL 或主机列表中提取去重后的 https://host 列表。"""
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        text = str(raw or "").strip()
        if not text:
            continue
        if "://" not in text:
            text = f"https://{text}"
        try:
            parts = urllib.parse.urlsplit(text)
        except ValueError:
            continue
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            continue
        origin = f"{parts.scheme.lower()}://{parts.netloc}"
        key = origin.lower()
        if key not in seen:
            seen.add(key)
            out.append(origin)
    return out


def cdn_candidates(manifest: dict | None, region_dir: Path | None = None) -> list[str]:
    """从清单与同目录的 packageconfig.json 收集所有候选 CDN 节点。"""
    raw: list[str] = []
    if isinstance(manifest, dict):
        if manifest.get("cdn_host"):
            raw.append(str(manifest["cdn_host"]))
        for item in manifest.get("cdn_hosts") or []:
            raw.append(str(item))
    if region_dir is not None:
        pkg_cfg = Path(region_dir) / "packageconfig.json"
        if pkg_cfg.is_file():
            try:
                doc = json.loads(pkg_cfg.read_text("utf-8"))
                rel = (doc.get("data") or {}).get("released") or {}
                for pkg in rel.get("gamePackageList") or []:
                    for base in pkg.get("cdnBaseUrls") or []:
                        raw.append(str(base))
                for dom in rel.get("domainList") or []:
                    raw.append(str(dom))
            except (OSError, ValueError):
                pass
    return extract_cdn_hosts(raw)


def probe_cdns(
    hosts: list[str],
    *,
    sample_path: str = "",
    timeout: float = 4.0,
    proxy_override: tuple[str, str] | None = None,
) -> list[dict]:
    """并发测速候选 CDN 节点，按延迟从低到高排序返回。"""
    unique = extract_cdn_hosts(hosts)
    if not unique:
        return []

    req_path = "/" + sample_path.lstrip("/") if sample_path else "/"

    def _probe_one(origin: str) -> dict:
        url = f"{origin}{req_path}"
        started = time.monotonic()
        conn = None
        try:
            conn, target = make_connection(url, timeout=timeout, proxy_override=proxy_override)
            headers = {"User-Agent": "Mozilla/5.0 azp-probe", "Accept-Encoding": "identity"}
            if sample_path:
                headers["Range"] = "bytes=0-0"
                conn.request("GET", target, headers=headers)
            else:
                conn.request("HEAD", target, headers=headers)
            resp = conn.getresponse()
            resp.read(256)
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
            ok = (resp.status in (200, 206)) if sample_path else (resp.status < 500)
            return {
                "host": origin,
                "ok": ok,
                "status": int(resp.status),
                "latency_ms": elapsed_ms if ok else None,
                "error": "" if ok else f"HTTP {resp.status}",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "host": origin,
                "ok": False,
                "status": 0,
                "latency_ms": None,
                "error": f"{type(exc).__name__}: {exc}",
            }
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    with ThreadPoolExecutor(max_workers=min(8, len(unique))) as pool:
        results = list(pool.map(_probe_one, unique))
    results.sort(key=lambda r: (not r["ok"], r["latency_ms"] if r["latency_ms"] is not None else 1e9))
    return results


def rewrite_url_host(url: str, candidates: set[str], best_host: str) -> str:
    """若 url 属于候选 CDN 之一，则将协议与主机改写为最优 CDN。"""
    if not best_host or not url:
        return url
    try:
        parts = urllib.parse.urlsplit(url)
        best = urllib.parse.urlsplit(best_host)
    except ValueError:
        return url
    origin = f"{parts.scheme.lower()}://{parts.netloc.lower()}"
    if origin not in candidates or not best.netloc:
        return url
    return urllib.parse.urlunsplit((best.scheme, best.netloc, parts.path, parts.query, parts.fragment))


def select_fastest_cdn(
    manifest: dict | None,
    *,
    sample_url: str = "",
    region_dir: Path | None = None,
    timeout: float = 4.0,
) -> tuple[str, list[dict]]:
    """按配置对清单候选 CDN 测速并返回 (最优节点, 全部测速结果)。"""
    hosts = cdn_candidates(manifest, region_dir=region_dir)
    if len(hosts) < 2 or not get_config().get("auto_cdn", True):
        return (hosts[0] if hosts else ""), []
    sample_path = ""
    if sample_url:
        try:
            parts = urllib.parse.urlsplit(sample_url)
            sample_path = parts.path + (f"?{parts.query}" if parts.query else "")
        except ValueError:
            sample_path = ""
    results = probe_cdns(hosts, sample_path=sample_path, timeout=timeout)
    best = next((r["host"] for r in results if r["ok"]), "")
    if results:
        summary = " / ".join(
            f"{urllib.parse.urlsplit(r['host']).netloc} "
            + (f"{r['latency_ms']:.0f}ms" if r["ok"] else f"不可用({r['error'][:24]})")
            for r in results
        )
        if best:
            print(f"  CDN 测速：{summary} → 选择 {urllib.parse.urlsplit(best).netloc}")
        else:
            print(f"  CDN 测速：{summary}（沿用默认节点）")
    return best, results
