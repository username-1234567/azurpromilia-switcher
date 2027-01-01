"""增量下载器：多线程、断点续传、逐文件校验、连接复用。"""

from __future__ import annotations

import hashlib
import http.client
import math
import os
import threading
import time
import urllib.parse
from pathlib import Path

from . import __version__, hardlinks, hashes, native, network
from .journal import Entry

CHUNK = 1 << 20
DEFAULT_WORKERS = 16
MIN_WORKERS = 1
MAX_WORKERS = 64
MAX_LIMIT_MBPS = 10000
UA = f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) azp/{__version__}"


def parse_workers(value, default: int = DEFAULT_WORKERS) -> int:
    """校验并发下载数，返回 [MIN_WORKERS, MAX_WORKERS] 内的整数。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"并发数需为 {MIN_WORKERS} 到 {MAX_WORKERS} 之间的整数")
    try:
        if isinstance(value, int):
            n = value
        elif isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError
            n = int(value)
        else:
            text = str(value).strip()
            if not text:
                return default
            n = int(text)
    except (TypeError, ValueError):
        raise ValueError(f"并发数需为 {MIN_WORKERS} 到 {MAX_WORKERS} 之间的整数") from None
    if n < MIN_WORKERS or n > MAX_WORKERS:
        raise ValueError(f"并发数需在 {MIN_WORKERS} 到 {MAX_WORKERS} 之间")
    return n


def parse_max_bps(limit_mbps=None, max_bps=None) -> int:
    """把限速配置解析为字节/秒；0 表示不限速。

    limit_mbps 按 1 MB/s = 1024 * 1024 B/s（与进度显示的 MiB/s 口径一致）换算。
    """
    if max_bps is not None and max_bps != "":
        if isinstance(max_bps, bool):
            raise ValueError("下载限速必须为非负数字（0 表示不限速）")
        try:
            raw = float(max_bps)
        except (TypeError, ValueError):
            raise ValueError("下载限速必须为非负数字（0 表示不限速）") from None
        if not math.isfinite(raw) or raw < 0 or raw > MAX_LIMIT_MBPS * (1 << 20):
            raise ValueError(f"下载限速需在 0 到 {MAX_LIMIT_MBPS} MB/s 之间")
        return int(round(raw))

    if limit_mbps is None or limit_mbps == "":
        return 0
    if isinstance(limit_mbps, bool):
        raise ValueError("下载限速必须为非负数字（0 表示不限速）")
    try:
        text = str(limit_mbps).strip() if isinstance(limit_mbps, str) else limit_mbps
        if text == "":
            return 0
        mbps = float(text)
    except (TypeError, ValueError):
        raise ValueError("下载限速必须为非负数字（0 表示不限速）") from None
    if not math.isfinite(mbps) or mbps < 0 or mbps > MAX_LIMIT_MBPS:
        raise ValueError(f"下载限速需在 0 到 {MAX_LIMIT_MBPS} MB/s 之间")
    if mbps == 0:
        return 0
    return max(1, int(round(mbps * (1 << 20))))


class RateLimiter:
    """多线程共享的下载限速器：按字节预留时间槽，支持即时取消。"""

    def __init__(self, max_bps: int | float):
        self.max_bps = float(max_bps)
        self._lock = threading.Lock()
        self._next_time = time.monotonic()

    def acquire(self, nbytes: int, cancel_event: threading.Event | None = None) -> bool:
        if self.max_bps <= 0 or nbytes <= 0:
            return not (cancel_event is not None and cancel_event.is_set())
        if cancel_event is not None and cancel_event.is_set():
            return False
        cost = nbytes / self.max_bps
        with self._lock:
            now = time.monotonic()
            base = max(self._next_time, now)
            target = base + cost
            self._next_time = target
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return False
            remain = target - time.monotonic()
            if remain <= 0:
                return True
            step = min(remain, 0.1)
            if cancel_event is not None:
                if cancel_event.wait(step):
                    return False
            else:
                time.sleep(step)


class Stats:
    def __init__(self, total_files: int, total_bytes: int, on_change=None):
        self.lock = threading.Lock()
        self.total_files = total_files
        self.total_bytes = total_bytes
        self.done_files = 0
        self.done_bytes = 0
        self.inflight_bytes = 0
        self.resumed_bytes = 0
        self.failed: list[tuple[str, str]] = []
        self.started = time.monotonic()
        self._last_sample = self.started
        self._last_sample_bytes = 0
        self.rate = 0.0
        self._sampled = False
        self.on_change = on_change

    @property
    def current_bytes(self) -> int:
        with self.lock:
            return self.done_bytes + self.inflight_bytes

    @property
    def net_bytes(self) -> int:
        with self.lock:
            return max(self.done_bytes + self.inflight_bytes - self.resumed_bytes, 0)

    def add_progress(self, delta: int) -> None:
        if not delta:
            return
        with self.lock:
            self.inflight_bytes = max(0, self.inflight_bytes + delta)
        if self.on_change is not None and delta > 0:
            try:
                self.on_change(self)
            except Exception:  # noqa: BLE001
                pass

    def add_resumed(self, delta: int) -> None:
        if not delta:
            return
        with self.lock:
            self.resumed_bytes = max(0, self.resumed_bytes + delta)

    def release_inflight(self, inflight_delta: int = 0, resumed_delta: int = 0) -> None:
        if not inflight_delta and not resumed_delta:
            return
        with self.lock:
            if inflight_delta:
                self.inflight_bytes = max(0, self.inflight_bytes - inflight_delta)
            if resumed_delta:
                self.resumed_bytes = max(0, self.resumed_bytes - resumed_delta)

    def add(self, size: int, ok: bool, path: str, msg: str = "") -> None:
        self.complete_file(size, ok, path, msg)

    def complete_file(
        self,
        size: int,
        ok: bool,
        path: str,
        msg: str = "",
        *,
        inflight_delta: int = 0,
        resumed: bool = False,
        resumed_rollback: int = 0,
    ) -> None:
        with self.lock:
            if inflight_delta:
                self.inflight_bytes = max(0, self.inflight_bytes - inflight_delta)
            if resumed_rollback:
                self.resumed_bytes = max(0, self.resumed_bytes - resumed_rollback)
            self.done_files += 1
            if ok:
                self.done_bytes += size
                if resumed:
                    self.resumed_bytes += size
            else:
                self.failed.append((path, msg))
        if self.on_change is not None:
            try:
                self.on_change(self)
            except Exception:  # noqa: BLE001
                pass

    def sample(self) -> None:
        """推进速率基线并更新平滑速率；由进度输出方定期调用。

        report() 只读、不改变这里的状态，所以多个读取方互不干扰。
        首个样本直接采用瞬时值，之后按 0.3 权重平滑，压掉 5 秒窗口的抖动。
        """
        with self.lock:
            now = time.monotonic()
            elapsed = max(now - self._last_sample, 1e-6)
            cur = max(self.done_bytes + self.inflight_bytes - self.resumed_bytes, 0)
            gained = max(cur - self._last_sample_bytes, 0)
            instant = gained / elapsed
            self.rate = instant if not self._sampled else 0.3 * instant + 0.7 * self.rate
            self._sampled = True
            self._last_sample = now
            self._last_sample_bytes = cur

    def _head(self, shown_bytes: int | None = None) -> str:
        shown = self.done_bytes if shown_bytes is None else shown_bytes
        return (
            f"{self.done_files}/{self.total_files} 个  "
            f"{shown / 2**30:.2f}/{self.total_bytes / 2**30:.2f} GiB  "
        )

    def report(self) -> str:
        """当前进度与平滑后的瞬时速率。只读，可反复调用。"""
        with self.lock:
            cur = self.done_bytes + self.inflight_bytes
            left = max(self.total_bytes - cur, 0)
            eta = left / self.rate / 60 if self.rate > 0 else 0
            return (
                f"{self._head(cur)}{self.rate / 2**20:.2f} MiB/s  "
                f"剩余 {eta:.0f} 分钟  失败 {len(self.failed)}"
            )

    def summary(self) -> str:
        """整体平均速率，用于收尾输出。"""
        with self.lock:
            elapsed = max(time.monotonic() - self.started, 1e-6)
            rate = self.done_bytes / elapsed
            return f"{self._head()}平均 {rate / 2**20:.2f} MiB/s  失败 {len(self.failed)}"


def md5_of(path: Path) -> str:
    return hashes.md5_of(path)


def _match(path: Path, expect: str, kind: str) -> bool:
    """日服的 CRC64 走 7za，Python 逐字节算不动 30 GiB。"""
    if kind == hashes.CRC64:
        got = native.crc64_file(path)
        if got is not None:
            return str(got) == expect
    return hashes.digest(path, kind) == expect


class Connections:
    """每个线程复用自己的 HTTP(S) 连接（支持代理配置），省掉重复握手。"""

    def __init__(self) -> None:
        self._local = threading.local()
        self._lock = threading.Lock()
        self._all: set[http.client.HTTPConnection] = set()

    def get(self, url: str) -> tuple[http.client.HTTPConnection, str]:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https":
            raise ValueError(f"只支持 https：{url}")
        cfg = network.get_config()
        key = (parts.scheme, parts.netloc, str(cfg["mode"]), str(cfg["url"]))
        cache = getattr(self._local, "cache", None)
        if cache is None:
            cache = self._local.cache = {}
        entry = cache.get(key)
        if entry is None:
            conn, _ = network.make_connection(url, timeout=60)
            cache[key] = conn
            with self._lock:
                self._all.add(conn)
        else:
            conn = entry
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        return conn, path

    def drop(self, url: str) -> None:
        parts = urllib.parse.urlsplit(url)
        cfg = network.get_config()
        cache = getattr(self._local, "cache", {}) or {}
        conn = cache.pop((parts.scheme, parts.netloc, str(cfg["mode"]), str(cfg["url"])), None)
        if conn is not None:
            with self._lock:
                self._all.discard(conn)
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def close_all(self) -> None:
        with self._lock:
            conns = list(self._all)
            self._all.clear()
        cache = getattr(self._local, "cache", None)
        if isinstance(cache, dict):
            cache.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _backup_before_write(journal: Entry | None, dest: Path) -> None:
    if journal is not None and dest.exists():
        journal.backup(dest)
        journal.save()


def download_one(pool: Connections, url: str, dest: Path, size: int, expect: str,
                 kind: str = hashes.MD5, retries: int = 4,
                 journal: Entry | None = None,
                 cancel_event: threading.Event | None = None,
                 on_progress=None,
                 limiter: RateLimiter | None = None,
                 on_resume=None,
                 release_progress: bool = True) -> tuple[bool, str]:
    if cancel_event is not None and cancel_event.is_set():
        return False, "已取消"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        try:
            if dest.stat().st_size == size and _match(dest, expect, kind):
                return True, "skip"
        except OSError:
            pass
    if size == 0:
        # 空文件没有分片可续，直接请求一次，确认服务端确实提供这份资源
        headers = {"User-Agent": UA, "Accept-Encoding": "identity"}
        try:
            conn, path = pool.get(url)
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            if resp.status not in (200, 206):
                return False, f"HTTP {resp.status}"
            if body:
                return False, f"服务端返回 {len(body)} 字节，清单写的是 0"
            if hashes.digest_bytes(b"", kind) != expect:
                return False, f"{hashes.label(kind)} 不符"
            _backup_before_write(journal, dest)
            dest.write_bytes(b"")
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            pool.drop(url)
            return False, f"{type(exc).__name__}: {exc}"

    part = dest.with_suffix(dest.suffix + ".part")
    last = ""
    reported = 0
    resumed_reported = 0
    succeeded = False

    try:
        for attempt in range(retries):
            if cancel_event is not None and cancel_event.is_set():
                return False, "已取消"
            offset = part.stat().st_size if part.exists() else 0
            if offset > size:
                try:
                    part.unlink()
                except OSError:
                    pass
                offset = 0
            if part.exists() and offset == size:
                if _match(part, expect, kind):
                    if on_resume is not None and resumed_reported < size:
                        diff = size - resumed_reported
                        on_resume(diff)
                        resumed_reported += diff
                    _backup_before_write(journal, dest)
                    hardlinks.replace_file(part, dest)
                    succeeded = True
                    return True, "ok"
                try:
                    part.unlink()
                except OSError:
                    pass
                offset = 0

            headers = {"User-Agent": UA, "Accept-Encoding": "identity"}
            if offset:
                headers["Range"] = f"bytes={offset}-"
            try:
                conn, path = pool.get(url)
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                if resp.status not in (200, 206):
                    body = resp.read(200)
                    if resp.status == 416:
                        part.unlink(missing_ok=True)
                        last = "HTTP 416（分片越界，已重置）"
                        continue
                    raise RuntimeError(f"HTTP {resp.status} {body[:80]!r}")
                mode = "ab" if (offset and resp.status == 206) else "wb"
                if mode == "wb":
                    offset = 0
                    if on_progress is not None and reported:
                        on_progress(-reported)
                        reported = 0
                    if on_resume is not None and resumed_reported:
                        on_resume(-resumed_reported)
                        resumed_reported = 0
                elif offset and reported == 0:
                    if on_resume is not None:
                        on_resume(offset)
                        resumed_reported += offset
                    if on_progress is not None:
                        on_progress(offset)
                        reported += offset
                hasher = hashlib.md5() if (mode == "wb" and kind == hashes.MD5) else None
                read_size = CHUNK
                if limiter is not None and limiter.max_bps > 0:
                    read_size = min(CHUNK, max(4096, int(limiter.max_bps / 4)))
                with part.open(mode) as fh:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            pool.drop(url)
                            return False, "已取消"
                        block = resp.read(read_size)
                        if not block:
                            break
                        fh.write(block)
                        if hasher is not None:
                            hasher.update(block)
                        if on_progress is not None:
                            on_progress(len(block))
                            reported += len(block)
                        if limiter is not None and not limiter.acquire(len(block), cancel_event):
                            pool.drop(url)
                            return False, "已取消"
                if part.stat().st_size != size:
                    last = f"大小不符 {part.stat().st_size}/{size}"
                    continue
                matched = (hasher.hexdigest() == expect) if hasher is not None else _match(part, expect, kind)
                if not matched:
                    last = f"{hashes.label(kind)} 不符"
                    part.unlink(missing_ok=True)
                    pool.drop(url)
                    continue
                _backup_before_write(journal, dest)
                hardlinks.replace_file(part, dest)
                succeeded = True
                return True, "ok"
            except Exception as exc:  # noqa: BLE001
                last = f"{type(exc).__name__}: {exc}"
                pool.drop(url)
                delay = 1.5 * (attempt + 1)
                if cancel_event is not None:
                    if cancel_event.wait(delay):
                        return False, "已取消"
                else:
                    time.sleep(delay)
    finally:
        if release_progress:
            if on_progress is not None and reported:
                on_progress(-reported)
            if not succeeded and on_resume is not None and resumed_reported:
                on_resume(-resumed_reported)

    return False, last


def run(rows: list[dict], target: Path, workers: int = DEFAULT_WORKERS,
        journal: Entry | None = None, kind: str | None = None,
        on_change=None, cancel_event: threading.Event | None = None,
        max_bps: int = 0, cdn_hosts: list[str] | None = None) -> Stats:
    pending = [r for r in rows if r["action"] == "download"]
    if kind is None:
        kind = pending[0]["hash_kind"] if pending else hashes.MD5
    stats = Stats(len(pending), sum(r["size"] for r in pending), on_change=on_change)
    if not pending:
        print("  没有需要下载的文件")
        return stats
    best_cdn = ""
    cand_set: set[str] = set()
    if cdn_hosts and len(cdn_hosts) >= 2 and network.get_config().get("auto_cdn", True):
        sample_url = pending[0].get("src_or_url") or ""
        best_cdn, _ = network.select_fastest_cdn({"cdn_hosts": cdn_hosts}, sample_url=sample_url)
        cand_set = {h.lower() for h in network.extract_cdn_hosts(cdn_hosts)}
    # 边下边写账本：Ctrl+C 之后 rollback 还能找到这批文件
    save_every = max(200, stats.total_files // 20)

    lock = threading.Lock()
    queue = list(pending)
    pool = Connections()
    limiter = RateLimiter(max_bps) if max_bps and max_bps > 0 else None
    stop = threading.Event()
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            while not stop.is_set() and not (cancel_event is not None and cancel_event.is_set()):
                with lock:
                    if not queue:
                        return
                    row = queue.pop()
                dest = target / row["path"]
                local_reported = 0
                local_resumed = 0

                def _track_progress(delta: int) -> None:
                    nonlocal local_reported
                    local_reported = max(0, local_reported + delta)
                    stats.add_progress(delta)

                def _track_resume(delta: int) -> None:
                    nonlocal local_resumed
                    local_resumed = max(0, local_resumed + delta)
                    stats.add_resumed(delta)

                try:
                    dl_url = (
                        network.rewrite_url_host(row["src_or_url"], cand_set, best_cdn)
                        if best_cdn else row["src_or_url"]
                    )
                    ok, msg = download_one(
                        pool, dl_url, dest, row["size"],
                        row["md5"], kind, journal=journal,
                        cancel_event=cancel_event, on_progress=_track_progress,
                        limiter=limiter, on_resume=_track_resume,
                        release_progress=False,
                    )
                except Exception as exc:  # noqa: BLE001
                    ok, msg = False, f"{type(exc).__name__}: {exc}"
                if not ok and cancel_event is not None and cancel_event.is_set() and msg == "已取消":
                    stats.release_inflight(local_reported, local_resumed)
                    return
                stats.complete_file(
                    row["size"], ok, row["path"], msg,
                    inflight_delta=local_reported,
                    resumed=(ok and msg == "skip"),
                    resumed_rollback=(local_resumed if not ok else 0),
                )
                if ok and msg == "ok" and journal is not None:
                    with lock:
                        journal.add_created(dest, row["size"])
                        hit = len(journal.created) % save_every == 0
                    if hit:
                        journal.save()
                if not ok:
                    print(f"  ! 失败 {row['path']}: {msg}")
        except BaseException as exc:  # Ctrl+C 只会落到主线程，这里是兜底
            with lock:
                errors.append(exc)
            stop.set()

    def ticker() -> None:
        while not stop.wait(5):
            if cancel_event is not None and cancel_event.is_set():
                return
            stats.sample()
            print(f"  {stats.report()}")

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, workers))]
    tick = threading.Thread(target=ticker, daemon=True)
    try:
        tick.start()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if journal is not None and (journal.created or journal.backups):
            journal.save()
    finally:
        stop.set()
        for t in threads:
            if t.is_alive():
                t.join()
        if tick.is_alive():
            tick.join()
        if hasattr(pool, "close_all"):
            pool.close_all()
        if journal is not None and (journal.created or journal.backups):
            journal.save()
    if errors:
        raise errors[0]
    print(f"  完成：{stats.summary()}")
    return stats
