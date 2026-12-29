"""针对体验与安全性优化的单元测试。"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import subprocess
import threading
import tempfile
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from azp import fetch, hashes, link, native, plan, repair
from azp.ui import backend, jobs, plans, server


class _ChunkedResp:
    def __init__(self, chunks: list[bytes], status: int = 200, on_chunk=None):
        self._chunks = list(chunks)
        self.status = status
        self._on_chunk = on_chunk

    def read(self, _n: int = -1) -> bytes:
        if not self._chunks:
            return b""
        data = self._chunks.pop(0)
        if self._on_chunk is not None:
            self._on_chunk(data)
        return data


class _MockPool:
    def __init__(self, resp_factory):
        self._resp_factory = resp_factory
        self.dropped = 0

    def get(self, _url: str):
        pool = self

        class _Conn:
            def request(self, _method, _path, headers=None):
                pass

            def getresponse(self):
                return pool._resp_factory()

        return _Conn(), "/file"

    def drop(self, _url: str) -> None:
        self.dropped += 1


class FetchCancelAndProgressTest(unittest.TestCase):
    def test_download_reports_inflight_bytes_and_clears_after_done(self):
        data = b"a" * 4096 + b"b" * 4096
        md5 = hashlib.md5(data).hexdigest()
        seen: list[int] = []
        stats = fetch.Stats(1, len(data), on_change=lambda s: seen.append(s.current_bytes))
        pool = _MockPool(lambda: _ChunkedResp([data[:4096], data[4096:]]))

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "big.pak"
            ok, msg = fetch.download_one(
                pool, "mock-big", dest, len(data), md5,
                on_progress=stats.add_progress,
            )
            self.assertTrue(ok, msg)
            self.assertEqual(stats.inflight_bytes, 0)
            self.assertIn(4096, seen)
            self.assertIn(8192, seen)

    def test_download_stops_mid_stream_when_cancelled(self):
        cancel = threading.Event()
        chunks_read = 0

        def on_chunk(_chunk: bytes) -> None:
            nonlocal chunks_read
            chunks_read += 1
            if chunks_read == 1:
                cancel.set()

        pool = _MockPool(lambda: _ChunkedResp([b"1111", b"2222", b"3333"], on_chunk=on_chunk))
        stats = fetch.Stats(1, 12)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "a.bin"
            ok, msg = fetch.download_one(
                pool, "mock-cancel", dest, 12, "0" * 32,
                cancel_event=cancel, on_progress=stats.add_progress,
            )
            self.assertFalse(ok)
            self.assertEqual(msg, "已取消")
            self.assertEqual(chunks_read, 1)
            self.assertEqual(pool.dropped, 1)
            self.assertEqual(stats.inflight_bytes, 0)

    def test_fetch_run_respects_pre_set_cancel_event(self):
        cancel = threading.Event()
        cancel.set()
        rows = [{
            "action": "download", "size": 4, "md5": "0" * 32,
            "path": "a.bin", "src_or_url": "mock-preset", "hash_kind": "md5",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            stats = fetch.run(rows, Path(tmp), workers=2, cancel_event=cancel)
            self.assertEqual(stats.done_files, 0)
            self.assertEqual(stats.failed, [])


class LinkCancelTest(unittest.TestCase):
    def test_link_run_skips_when_cancelled(self):
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base"
            target = root / "target"
            base.mkdir()
            (base / "a.bin").write_bytes(b"abc")
            rows = [{"action": "link", "size": 3, "md5": "x", "path": "a.bin", "src_or_url": "a.bin"}]
            stats = link.run(rows, base, target, workers=2, cancel_event=cancel)
            self.assertEqual(stats.created, 0)
            self.assertFalse((target / "a.bin").exists())


class BackendAndServerSafetyTest(unittest.TestCase):
    def test_open_path_rejects_regular_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "calc.cmd"
            file_path.write_text("@echo hi", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "只能打开目录"):
                backend.open_path({"path": str(file_path)})

    def test_channel_restore_uses_custom_out_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom_out = root / "custom_out"
            backup = custom_out / "backup" / "channel" / "official" / "20260101-000000"
            backup.mkdir(parents=True)
            (backup / "app_config.dat").write_bytes(b"cfg")
            (backup / "Plugins_mj_sdk").mkdir()
            target = root / "game"
            (target / "mj_sdk" / "res").mkdir(parents=True)
            (target / "AzurPromilia_Data" / "Plugins" / "mj_sdk").mkdir(parents=True)

            job = jobs.Job()
            jobs._run(job, {
                "action": "channel-restore",
                "out": str(custom_out),
                "target": str(target),
                "backup": str(backup),
            })
            snap = job.snapshot()
            self.assertEqual(snap["status"], "done", snap["error"])
            self.assertEqual((target / "mj_sdk" / "res" / "app_config.dat").read_bytes(), b"cfg")

    def test_server_injects_default_out_and_caps_body_size(self):
        def fake_route(payload: dict) -> dict:
            return {"echo_out": payload.get("out")}

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        httpd.default_out = "custom_out_dir"  # type: ignore[attr-defined]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            port = httpd.server_address[1]
            with mock.patch.dict(server.ROUTES, {"/api/test-out": fake_route}):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request(
                        "POST", "/api/test-out", body=b"{}",
                        headers={"Content-Type": "application/json", "X-Azp-Token": server.TOKEN},
                    )
                    resp = conn.getresponse()
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(data["ok"])
                    self.assertEqual(data["echo_out"], "custom_out_dir")
                finally:
                    conn.close()

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.putrequest("POST", "/api/test-out")
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("X-Azp-Token", server.TOKEN)
                    conn.putheader("Content-Length", str(server.MAX_BODY_BYTES + 1))
                    conn.endheaders()
                    resp = conn.getresponse()
                    resp.read()
                    self.assertEqual(resp.status, 413)
                finally:
                    conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


class PerformanceOptimizationTest(unittest.TestCase):
    def test_fresh_md5_download_skips_rereading_disk(self):
        data = b"hello world" * 100
        md5 = hashlib.md5(data).hexdigest()
        pool = _MockPool(lambda: _ChunkedResp([data[:300], data[300:]]))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "asset.bin"
            with mock.patch.object(fetch, "_match", side_effect=AssertionError("不应重新读盘算 MD5")):
                ok, msg = fetch.download_one(pool, "mock-stream", dest, len(data), md5)
            self.assertTrue(ok, msg)
            self.assertEqual(dest.read_bytes(), data)

    def test_plan_md5_cache_reuses_unchanged_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base"
            (base / "sub").mkdir(parents=True)
            (base / "a.bin").write_bytes(b"alpha")
            (base / "sub" / "b.bin").write_bytes(b"beta")
            cache = root / "cache" / "crc64.json"

            first = plan._md5_for(base, ["a.bin", "sub/b.bin"], cache)
            self.assertEqual(first["a.bin"], hashlib.md5(b"alpha").hexdigest())
            self.assertEqual(first["sub/b.bin"], hashlib.md5(b"beta").hexdigest())
            self.assertTrue((root / "cache" / "md5.json").is_file())

            with mock.patch.object(hashes, "md5_of", side_effect=AssertionError("命中缓存不应重算")):
                second = plan._md5_for(base, ["a.bin", "sub/b.bin"], cache)
            self.assertEqual(second, first)

    def test_scan_extra_finds_nested_files_and_skips_base_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a" / "b").mkdir(parents=True)
            (root / "keep.bin").write_bytes(b"123")
            (root / "a" / "b" / "extra.bin").write_bytes(b"4567")
            found = plan._scan_extra(root, {"keep.bin"})
            self.assertNotIn(("keep.bin", 3), found)
            self.assertIn(("extra.bin", 4), found)

    def test_repair_partition_batches_crc64_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            base.mkdir()
            (base / "f1.bin").write_bytes(b"aaa")
            (base / "f2.bin").write_bytes(b"bbb")
            files = {
                "f1.bin": {"size": 3, "md5": "111"},
                "f2.bin": {"size": 3, "md5": "222"},
            }
            with mock.patch.object(native, "crc64_for", return_value={"f1.bin": 111, "f2.bin": 999}) as batch, \
                 mock.patch.object(native, "crc64_file", side_effect=AssertionError("不应逐文件调 7za")):
                to_link, to_fetch = repair._partition_broken(
                    ["f1.bin", "f2.bin"], base, files, hashes.CRC64, lambda p: p, None, 4
                )
            batch.assert_called_once()
            self.assertEqual([p for p, _ in to_link], ["f1.bin"])
            self.assertEqual(to_fetch, ["f2.bin"])


class RateLimitAndOptionsTest(unittest.TestCase):
    def test_parse_workers_bounds_and_invalid(self):
        self.assertEqual(fetch.parse_workers(None), 16)
        self.assertEqual(fetch.parse_workers(""), 16)
        self.assertEqual(fetch.parse_workers(1), 1)
        self.assertEqual(fetch.parse_workers("64"), 64)
        self.assertEqual(fetch.parse_workers(8.0), 8)
        for bad in (0, -2, 65, "0", "99", "abc", 1.5, True, False, float("inf")):
            with self.assertRaises(ValueError, msg=f"应拒绝 {bad!r}"):
                fetch.parse_workers(bad)

    def test_parse_max_bps_validation(self):
        self.assertEqual(fetch.parse_max_bps(), 0)
        self.assertEqual(fetch.parse_max_bps(0), 0)
        self.assertEqual(fetch.parse_max_bps("0"), 0)
        self.assertEqual(fetch.parse_max_bps(2.5), int(round(2.5 * (1 << 20))))
        self.assertEqual(fetch.parse_max_bps(max_bps=500_000), 500_000)
        for bad in (-1, "-0.5", "fast", True, False, math.nan, math.inf, 10001):
            with self.assertRaises(ValueError, msg=f"应拒绝 {bad!r}"):
                fetch.parse_max_bps(bad)

    def test_rate_limiter_paces_and_preserves_inflight_accuracy(self):
        data = b"x" * 10_000 + b"y" * 10_000
        md5 = hashlib.md5(data).hexdigest()
        seen: list[int] = []
        stats = fetch.Stats(1, len(data), on_change=lambda s: seen.append(s.current_bytes))
        pool = _MockPool(lambda: _ChunkedResp([data[:10_000], data[10_000:]]))
        limiter = fetch.RateLimiter(max_bps=100_000)  # 20 KB @ 100 KB/s => ~0.20s

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "paced.bin"
            t0 = time.monotonic()
            ok, msg = fetch.download_one(
                pool, "mock-paced", dest, len(data), md5,
                on_progress=stats.add_progress, limiter=limiter,
            )
            elapsed = time.monotonic() - t0
            self.assertTrue(ok, msg)
            self.assertGreaterEqual(elapsed, 0.15)
            self.assertEqual(stats.inflight_bytes, 0)
            self.assertIn(10_000, seen)
            self.assertIn(20_000, seen)

    def test_rate_limiter_cancels_immediately_without_waiting(self):
        cancel = threading.Event()
        # 10 bytes/sec on 4096 bytes would sleep > 400s if cancel did not interrupt
        limiter = fetch.RateLimiter(max_bps=10)
        pool = _MockPool(lambda: _ChunkedResp([b"a" * 4096, b"b" * 4096]))
        stats = fetch.Stats(1, 8192)
        timer = threading.Timer(0.06, cancel.set)
        timer.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "slow.bin"
                t0 = time.monotonic()
                ok, msg = fetch.download_one(
                    pool, "mock-slow", dest, 8192, "0" * 32,
                    cancel_event=cancel, on_progress=stats.add_progress, limiter=limiter,
                )
                elapsed = time.monotonic() - t0
        finally:
            timer.cancel()
        self.assertFalse(ok)
        self.assertEqual(msg, "已取消")
        self.assertLess(elapsed, 1.0)
        self.assertEqual(pool.dropped, 1)
        self.assertEqual(stats.inflight_bytes, 0)

    def test_jobs_start_validates_workers_and_limit_immediately(self):
        with self.assertRaises(ValueError):
            jobs.start({"action": "plan", "base": "cn", "target": "global", "workers": 0})
        with self.assertRaises(ValueError):
            jobs.start({"action": "plan", "base": "cn", "target": "global", "limit_mbps": -5})

    def test_jobs_resolve_download_options_prefers_payload_override(self):
        workers, max_bps = jobs._resolve_download_options(
            {"workers": 6, "limit_mbps": 4},
            {"jobs": 16, "max_bps": 1024},
        )
        self.assertEqual(workers, 6)
        self.assertEqual(max_bps, 4 * (1 << 20))

        workers2, max_bps2 = jobs._resolve_download_options(
            {},
            {"workers": 12, "max_bps": 2 * (1 << 20)},
        )
        self.assertEqual(workers2, 12)
        self.assertEqual(max_bps2, 2 * (1 << 20))


class PickDirAndServerAuthTest(unittest.TestCase):
    def test_resolve_initial_dir_handles_file_and_missing_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            file_p = sub / "launcher.exe"
            file_p.write_bytes(b"exe")
            self.assertEqual(backend._resolve_initial_dir(str(sub)), str(sub))
            self.assertEqual(backend._resolve_initial_dir(str(file_p)), str(sub))
            self.assertEqual(
                backend._resolve_initial_dir(str(sub / "not_yet" / "deep")),
                str(sub),
            )

    def test_pick_dir_returns_cancelled_without_error(self):
        with mock.patch.object(backend, "_run_pick_dir_dialog", return_value=(True, "")):
            self.assertEqual(backend.pick_dir({"initial": ""}), {"cancelled": True, "path": ""})
        with mock.patch.object(backend, "_run_pick_dir_dialog", return_value=(False, r"D:\Games\AZP")):
            self.assertEqual(
                backend.pick_dir({"initial": r"D:\Games"}),
                {"cancelled": False, "path": r"D:\Games\AZP"},
            )

    def test_pick_dir_dialog_passes_initial_only_via_env(self):
        tricky = r"C:\Games\$(calc);'test'"
        fake_proc = mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(backend.os, "name", "nt"), \
             mock.patch.object(subprocess, "run", return_value=fake_proc) as mocked_run:
            cancelled, path = backend._run_pick_dir_dialog(tricky, "选择目标目录")
        self.assertTrue(cancelled)
        self.assertEqual(path, "")
        cmd = mocked_run.call_args.args[0]
        env = mocked_run.call_args.kwargs["env"]
        self.assertNotIn(tricky, " ".join(cmd))
        self.assertEqual(env["AZP_PICK_INITIAL"], tricky)
        self.assertEqual(env["AZP_PICK_TITLE"], "选择目标目录")

    def test_server_pick_dir_requires_token(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            port = httpd.server_address[1]
            # 1) Missing token => 403
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("POST", "/api/pick-dir", body=b"{}",
                             headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 403)
            finally:
                conn.close()

            # 2) Valid token => 200 with cancelled payload
            with mock.patch.object(backend, "_run_pick_dir_dialog", return_value=(True, "")):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request(
                        "POST", "/api/pick-dir", body=b'{"initial": ""}',
                        headers={"Content-Type": "application/json", "X-Azp-Token": server.TOKEN},
                    )
                    resp = conn.getresponse()
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(data, {"ok": True, "cancelled": True, "path": ""})
                finally:
                    conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
