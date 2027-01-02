"""针对体验与安全性优化的单元测试。"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import tempfile
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from azp import cli, fetch, game_update, hardlinks, hashes, journal, link, native, plan, profiles, repair, yostar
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

    def test_pick_dir_dialog_prefers_native_and_propagates_busy(self):
        with mock.patch.object(backend.os, "name", "nt"), \
             mock.patch.object(backend, "_run_pick_dir_dialog_native", return_value=(False, r"E:\AzurPromilia")) as native, \
             mock.patch.object(backend, "_run_pick_dir_dialog_powershell", side_effect=AssertionError("不应回退")) as ps:
            cancelled, path = backend._run_pick_dir_dialog(r"E:\AzurPromilia", "选择启动器安装目录")
        self.assertFalse(cancelled)
        self.assertEqual(path, r"E:\AzurPromilia")
        native.assert_called_once()
        ps.assert_not_called()

        with mock.patch.object(backend.os, "name", "nt"), \
             mock.patch.object(
                 backend,
                 "_run_pick_dir_dialog_native",
                 side_effect=backend._PickDialogBusyError("目录选择窗口已打开"),
             ), \
             mock.patch.object(backend, "_run_pick_dir_dialog_powershell", side_effect=AssertionError("繁忙时不应回退")):
            with self.assertRaises(backend._PickDialogBusyError):
                backend._run_pick_dir_dialog("", "选择目录")

    def test_pick_dir_dialog_passes_initial_only_via_env(self):
        tricky = r"C:\Games\$(calc);'test'"
        fake_proc = mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(backend.os, "name", "nt"), \
             mock.patch.object(backend, "_run_pick_dir_dialog_native", side_effect=RuntimeError("com unavailable")), \
             mock.patch.object(subprocess, "run", return_value=fake_proc) as mocked_run:
            cancelled, path = backend._run_pick_dir_dialog(tricky, "选择目标目录")
        self.assertTrue(cancelled)
        self.assertEqual(path, "")
        cmd = mocked_run.call_args.args[0]
        env = mocked_run.call_args.kwargs["env"]
        self.assertNotIn(tricky, " ".join(cmd))
        self.assertIn("$ErrorActionPreference = 'Stop'", cmd[-1])
        self.assertEqual(env["AZP_PICK_INITIAL"], tricky)
        self.assertEqual(env["AZP_PICK_TITLE"], "选择目标目录")

    def test_pick_dir_powershell_fallback_reports_nonzero_exit(self):
        fake_proc = mock.Mock(returncode=1, stdout=b"", stderr="权限受限".encode("utf-8"))
        with mock.patch.object(backend.os, "name", "nt"), \
             mock.patch.object(backend, "_run_pick_dir_dialog_native", side_effect=RuntimeError("com unavailable")), \
             mock.patch.object(subprocess, "run", return_value=fake_proc):
            with self.assertRaisesRegex(RuntimeError, "权限受限"):
                backend._run_pick_dir_dialog("", "选择目录")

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


class StabilityAndResilienceTest(unittest.TestCase):
    def test_cli_update_game_out_and_rollback_out_share_journal_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom_out = root / "custom_out"
            default_jdir = root / "default_journal"
            target = root / "AzurPromilia_Game"
            target.mkdir()
            payload = b"updated-data"
            md5 = hashlib.md5(payload).hexdigest()
            man_path = root / "manifest.json"
            man_path.write_text(json.dumps({
                "label": "国服",
                "version_code": "201",
                "version_name": "2.0.1",
                "game_folder_name": "AzurPromilia_Game",
                "cdn_host": "https://cdn.invalid",
                "total_size": len(payload),
                "files": {"new.bin": {"size": len(payload), "md5": md5, "url": "new.bin"}},
            }), "utf-8")
            (root / "index.csv").write_text(
                f"1,1,0\n1,{len(payload)},{md5},new.bin,new.bin,\n", encoding="utf-8",
            )

            def fake_download(_pool, _url, dest, _size, _expect, _kind, **_kwargs):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(payload)
                return True, "ok"

            out_buf = io.StringIO()
            with mock.patch.object(journal, "JOURNAL_DIR", default_jdir), \
                 mock.patch.object(cli.detect, "find_installs", return_value=[]), \
                 mock.patch.object(cli.preflight, "running_games", return_value=[]), \
                 mock.patch.object(fetch, "download_one", side_effect=fake_download), \
                 contextlib.redirect_stdout(out_buf):
                code = cli.main([
                    "update-game", "--target", str(target),
                    "--manifest", str(man_path), "--out", str(custom_out),
                ])
            self.assertEqual(code, 0, out_buf.getvalue())
            self.assertFalse(default_jdir.exists())
            journals = list((custom_out / "journal").glob("*.json"))
            self.assertEqual(len(journals), 1)

            rb_buf = io.StringIO()
            with mock.patch.object(journal, "JOURNAL_DIR", default_jdir), \
                 contextlib.redirect_stdout(rb_buf):
                rb_code = cli.main([
                    "rollback", "--target", str(target),
                    "--out", str(custom_out), "--dry-run",
                ])
            self.assertEqual(rb_code, 0, rb_buf.getvalue())
            self.assertIn("试运行", rb_buf.getvalue())

    def test_native_crc64_cache_writes_atomically_and_cleans_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base"
            base.mkdir()
            (base / "a.bin").write_bytes(b"hello")
            cache = root / "cache" / "crc64.json"
            with mock.patch.object(native, "crc64_dir", return_value={"a.bin": 12345}):
                res = native.crc64_for(base, ["a.bin"], cache=cache, exe=Path("7za.exe"))
            self.assertEqual(res, {"a.bin": 12345})
            self.assertTrue(cache.is_file())
            self.assertFalse(cache.with_suffix(".tmp").exists())

            (base / "b.bin").write_bytes(b"world")
            with mock.patch.object(native, "crc64_dir", return_value={"b.bin": 67890}), \
                 mock.patch("os.replace", side_effect=PermissionError("locked")):
                native.crc64_for(base, ["b.bin"], cache=cache, exe=Path("7za.exe"))
            self.assertFalse(cache.with_suffix(".tmp").exists())

    def test_yostar_retries_and_backup_cdn_and_size_limit(self):
        salt = "0123456789abcdef0123456789abcdef"
        ok_resp = mock.Mock()
        ok_resp.read.return_value = json.dumps({"code": 200, "data": {"ok": 1}}).encode()
        ok_resp.__enter__ = lambda s: s
        ok_resp.__exit__ = lambda *a: False

        calls = {"n": 0}

        def flaky_urlopen(req, timeout=30):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("temporary reset")
            return ok_resp

        with mock.patch.dict(os.environ, {"AZP_YOSTAR_SALT": salt}), \
             mock.patch.object(yostar, "_salt", None), \
             mock.patch("urllib.request.urlopen", side_effect=flaky_urlopen), \
             mock.patch("time.sleep"):
            data = yostar._get("/ping")
        self.assertEqual(data, {"ok": 1})
        self.assertEqual(calls["n"], 2)

        # 超大响应拦截
        big_resp = mock.Mock()
        big_resp.read.return_value = b"x" * 101
        with self.assertRaisesRegex(yostar.YostarError, "上限"):
            yostar._read_response(big_resp, limit=100)

        # 主 CDN 失败时回退到备用 CDN
        cfg = {
            "version": "1.0.0", "basis": "/pkg/", "entry": "AzurPromiliaJP",
            "params": [], "uninstall": "", "size_text": "80 GB",
            "cdn": "https://primary.invalid", "cdn_backup": "https://backup.invalid",
        }
        raw = {"source": "/pkg/", "file": [{"path": "/AzurPromiliaJP_Data/a.bin", "size": 3, "hash": "123"}]}
        seen_urls: list[str] = []

        def backup_urlopen(req, timeout=120):
            seen_urls.append(req.full_url)
            if req.full_url.startswith("https://primary.invalid"):
                raise OSError("primary down")
            resp = mock.Mock()
            resp.read.return_value = json.dumps(raw).encode()
            resp.__enter__ = lambda s: s
            resp.__exit__ = lambda *a: False
            return resp

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(yostar, "game_config", return_value=cfg), \
             mock.patch.object(yostar, "manifest_url", return_value="https://primary.invalid/m.json"), \
             mock.patch("urllib.request.urlopen", side_effect=backup_urlopen), \
             mock.patch("time.sleep"), \
             contextlib.redirect_stdout(io.StringIO()):
            man = yostar.fetch(Path(tmp), force=True)
        self.assertEqual(man["cdn_host"], "https://backup.invalid")
        self.assertTrue(any(u.startswith("https://backup.invalid/m.json") for u in seen_urls))
        self.assertEqual(
            man["files"]["AzurPromiliaJP_Data/a.bin"]["url"],
            "https://backup.invalid/pkg/AzurPromiliaJP_Data/a.bin",
        )

    def test_game_update_checks_disk_space_before_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "AzurPromilia_Game"
            target.mkdir()
            man = {
                "label": "国服",
                "version_code": "200",
                "game_folder_name": "AzurPromilia_Game",
                "cdn_host": "https://cdn.invalid",
                "files": {"big.pak": {"size": 1000, "md5": "0" * 32, "url": "big.pak"}},
            }
            tight = shutil._ntuple_diskusage(10_000, 9_500, 500)
            with mock.patch("shutil.disk_usage", return_value=tight), \
                 contextlib.redirect_stdout(io.StringIO()):
                prev = game_update.run(target, man, dry=True)
                self.assertFalse(prev["enough_space"])
                self.assertEqual(prev["free_bytes"], 500)
                with self.assertRaisesRegex(RuntimeError, "剩余空间不足"):
                    game_update.run(target, man, dry=False)

    def test_repair_atomic_failure_keeps_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "game"
            base = root / "base"
            target.mkdir()
            base.mkdir()

            # repair 重建硬链接失败时必须保留原 target 文件不被先删掉
            (base / "f.bin").write_bytes(b"GOOD")
            (target / "f.bin").write_bytes(b"BAD!")
            man = {
                "cdn_host": "https://cdn.invalid",
                "files": {"f.bin": {"size": 4, "md5": hashlib.md5(b"GOOD").hexdigest(), "url": "f.bin"}},
            }
            with mock.patch("os.link", side_effect=OSError("cross-device")), \
                 contextlib.redirect_stdout(io.StringIO()):
                res = repair.run(target, man, base=base, full=True)
            self.assertEqual(len(res["failed"]), 1)
            self.assertEqual((target / "f.bin").read_bytes(), b"BAD!")

    def test_fetch_connections_close_all(self):
        pool = fetch.Connections()
        fake_conn = mock.Mock()
        with mock.patch("http.client.HTTPSConnection", return_value=fake_conn):
            conn, path = pool.get("https://cdn.invalid/a/b.pak")
        self.assertIs(conn, fake_conn)
        self.assertEqual(path, "/a/b.pak")
        pool.close_all()
        fake_conn.close.assert_called_once()

    def test_gui_rollback_removes_clean_journal_and_stdout_proxy_isolates_http_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            game = root / "game"
            game.mkdir()
            created = game / "a.bin"
            created.write_bytes(b"abc")
            entry = journal.Entry("gui", game, journal_dir=out / "journal", backup_dir=out / "backup")
            entry.add_created(created, 3)
            jpath = entry.save()
            self.assertIsNotNone(jpath)

            job = jobs.Job(kind="maint", action="rollback")
            jobs._run(job, {"action": "rollback", "target": str(game), "out": str(out), "dry": False})
            snap = job.snapshot()
            self.assertEqual(snap["status"], "done", snap["error"])
            self.assertTrue(snap["result"]["rollback"]["removed_journal"])
            self.assertFalse(jpath.exists())

            # _JobStdoutProxy 不应把标记为 HTTP 线程的输出串入任务日志
            buf = io.StringIO()
            j2 = jobs.Job()
            proxy = jobs._JobStdoutProxy(buf, j2)
            cur = threading.current_thread()
            prev_flag = getattr(cur, "_azp_http", False)
            try:
                cur._azp_http = True
                proxy.write("http-noise\n")
                cur._azp_http = False
                proxy.write("job-line\n")
            finally:
                cur._azp_http = prev_flag
            self.assertEqual(buf.getvalue(), "http-noise\n")
            self.assertEqual(j2.logs, ["job-line"])

    def test_profiles_detect_reg_key_from_unity_app_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tw_game = root / "AzurPromilia_TC_game"
            app_info = tw_game / "AzurPromilia_Data" / "app.info"
            app_info.parent.mkdir(parents=True)
            app_info.write_text("JimiGames\nAzurPromilia_TC\n", encoding="utf-8")

            self.assertEqual(
                profiles.detect_reg_key(tw_game),
                r"HKCU\Software\JimiGames\AzurPromilia_TC",
            )
            self.assertEqual(
                profiles.reg_key_for("global", game_dir=tw_game),
                r"HKCU\Software\JimiGames\AzurPromilia_TC",
            )
            # 无效字符自动拒绝并回退默认表
            app_info.write_text("bad\\company\nprod\n", encoding="utf-8")
            self.assertIsNone(profiles.detect_reg_key(tw_game))
            self.assertEqual(
                profiles.reg_key_for("global", game_dir=tw_game),
                profiles.REGION_REG_KEYS["global"],
            )

            # backend.profiles_list 传入 target 时返回该目录真实检测到的 reg_key
            app_info.write_text("JimiGames\nAzurPromilia_TC\n", encoding="utf-8")
            listed = backend.profiles_list({
                "region": "global",
                "target": str(tw_game),
                "out": str(root / "out"),
            })
            self.assertEqual(listed["reg_key"], r"HKCU\Software\JimiGames\AzurPromilia_TC")


class ProgressAccuracyAndReportingTest(unittest.TestCase):
    def test_fetch_resume_reports_offset_without_inflating_rate(self):
        full_data = b"A" * 8192 + b"B" * 4096
        md5 = hashlib.md5(full_data).hexdigest()

        class _PartialResp(_ChunkedResp):
            def __init__(self, chunks):
                super().__init__(chunks, status=206)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            part = target / "big.pak.part"
            part.write_bytes(full_data[:8192])
            seen_current: list[int] = []
            seen_net: list[int] = []
            rows = [{
                "action": "download",
                "path": "big.pak",
                "src_or_url": "https://cdn.invalid/big.pak",
                "size": len(full_data),
                "md5": md5,
                "hash_kind": "md5",
            }]
            pool = _MockPool(lambda: _PartialResp([full_data[8192:]]))
            with mock.patch.object(fetch, "Connections", return_value=pool):
                stats = fetch.run(
                    rows, target, workers=1,
                    on_change=lambda s: (seen_current.append(s.current_bytes), seen_net.append(s.net_bytes)),
                )
            self.assertEqual(stats.failed, [])
            self.assertEqual(stats.done_bytes, len(full_data))
            self.assertEqual(stats.inflight_bytes, 0)
            self.assertEqual(stats.resumed_bytes, 8192)
            self.assertEqual(stats.net_bytes, 4096)
            # 续传时进度立即包含已有 offset，绝不会出现回退
            self.assertTrue(all(a <= b for a, b in zip(seen_current, seen_current[1:])), seen_current)
            self.assertIn(8192, seen_current)
            self.assertEqual(seen_current[-1], len(full_data))
            self.assertEqual(seen_net[-1], 4096)

    def test_link_skipped_bytes_counted_in_progress_bytes_only(self):
        stats = link.LinkStats()
        stats.add_created(100)
        stats.add_skipped(400)
        self.assertEqual(stats.bytes, 100)
        self.assertEqual(stats.skipped_bytes, 400)
        self.assertEqual(stats.progress_bytes, 500)

    def test_switch_retry_preserves_first_round_progress_baseline(self):
        job = jobs.Job(kind="switch", action="switch")
        job.set_state(total_files=10, total_bytes=1000, indeterminate=False)
        job.link_done = 2
        job.link_bytes = 200
        # 模拟第一轮下载已完成 7 个文件 / 700 字节，1 个文件 / 100 字节重试
        job.fetch_base_files = 7
        job.fetch_base_bytes = 700

        retry_stats = fetch.Stats(total_files=1, total_bytes=100)
        jobs._on_fetch(job, retry_stats, total_download_files=8)
        snap = job.snapshot()
        self.assertEqual(snap["done_bytes"], 900)
        self.assertEqual(snap["done_files"], 9)
        self.assertEqual(snap["message"], "下载 7/8")

        retry_stats.complete_file(100, True, "last.bin", "ok")
        jobs._on_fetch(job, retry_stats, total_download_files=8)
        snap_done = job.snapshot()
        self.assertEqual(snap_done["done_bytes"], 1000)
        self.assertEqual(snap_done["done_files"], 10)
        self.assertEqual(snap_done["message"], "下载 8/8")

    def test_repair_scan_reports_progress_and_respects_cancel(self):
        from azp import repair as repair_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files_map = {}
            for i in range(5):
                data = f"file-{i}".encode()
                (root / f"f{i}.bin").write_bytes(data)
                files_map[f"f{i}.bin"] = {"size": len(data), "md5": hashlib.md5(data).hexdigest()}
            man = {"hash_kind": "md5", "files": files_map}

            events: list[tuple] = []
            res = repair_mod.scan(
                root, man, full=True,
                on_progress=lambda *args: events.append(args),
            )
            self.assertEqual(res["missing"], [])
            self.assertEqual(res["bad"], [])
            self.assertTrue(any(e[0] == "校验目录" and e[1] == 5 and e[2] == 5 for e in events), events)

            cancel = threading.Event()
            cancel.set()
            cancelled = repair_mod.scan(root, man, full=True, cancel_event=cancel)
            self.assertTrue(cancelled.get("cancelled"))

    def test_game_update_streams_chunk_progress_for_single_large_file(self):
        from azp import game_update as gu

        data = b"X" * 4096 + b"Y" * 4096
        md5 = hashlib.md5(data).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "AzurPromilia_Game"
            target.mkdir()
            man = {
                "version_code": "200",
                "hash_kind": "md5",
                "cdn_host": "https://cdn.invalid",
                "files": {
                    "big.pak": {"size": len(data), "md5": md5, "url": "big.pak"},
                },
            }
            events: list[tuple] = []
            pool = _MockPool(lambda: _ChunkedResp([data[:4096], data[4096:]]))
            with mock.patch.object(fetch, "Connections", return_value=pool):
                res = gu.run(
                    target, man, dry=False, workers=1,
                    on_progress=lambda *args: events.append(args),
                )
            self.assertEqual(res["failed"], 0)
            self.assertEqual(res["downloaded"], 1)
            dl_events = [e for e in events if e[0] == "下载更新"]
            # 单文件下载期间即产生中间字节回调（>=4096），不再等满 10 个文件才刷新
            self.assertTrue(any(e[3] >= 4096 and e[4] == len(data) for e in dl_events), dl_events)
            self.assertTrue(any(e[3] == len(data) for e in dl_events), dl_events)

    def test_job_snapshot_metadata_for_indeterminate_and_cancellable(self):
        j_plan = jobs.Job(kind="plan", action="plan")
        snap = j_plan.snapshot()
        self.assertTrue(snap["indeterminate"])
        self.assertFalse(snap["cancellable"])
        self.assertEqual(snap["phase_key"], "prepare")

        j_audit = jobs.Job(kind="maint", action="audit")
        snap_a = j_audit.snapshot()
        self.assertTrue(snap_a["indeterminate"])
        self.assertTrue(snap_a["cancellable"])

        j_audit.set_state(status="done", phase="完成", phase_key="done")
        snap_done = j_audit.snapshot()
        self.assertFalse(snap_done["indeterminate"])
        self.assertFalse(snap_done["cancellable"])
        self.assertEqual(snap_done["phase_key"], "done")

    def test_plan_preview_does_not_issue_plan_id_when_env_check_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "AzurPromilia_Game"
            target = root / "AzurPromilia_TC_game"
            base.mkdir()
            man = {
                "version_code": "100",
                "hash_kind": "md5",
                "cdn_host": "https://cdn.invalid",
                "total_size": 3,
                "files": {"a.bin": {"size": 3, "md5": hashlib.md5(b"abc").hexdigest(), "url": "a.bin"}},
            }
            with mock.patch.object(backend, "_game_dir", return_value=base), \
                 mock.patch.object(backend, "_manifest_for", return_value=(man, [])), \
                 mock.patch.object(backend.preflight, "run", return_value=(False, [])):
                res = backend.plan_preview({
                    "base": "cn",
                    "target": "global",
                    "target_dir": str(target),
                    "out": str(root / "out"),
                })
            self.assertFalse(res["env_ok"])
            self.assertEqual(res["plan_id"], "")

    def test_manifests_job_starts_without_target_dir(self):
        started: list[dict] = []

        def _fake_run(job, payload):
            started.append(dict(payload))
            job.set_state(status="done", phase="完成", phase_key="done", result={"manifests": payload.get("keys")})

        with mock.patch.object(jobs, "_run", side_effect=_fake_run):
            info = jobs.start({"action": "manifests", "keys": ["cn", "global"]})
        self.assertEqual(info["action"], "manifests")
        self.assertEqual(info["kind"], "maint")
        # 等待守护线程跑完 _fake_run
        deadline = time.monotonic() + 2.0
        while not started and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0]["keys"], ["cn", "global"])

    def test_job_log_offset_survives_400_line_rollover_and_stale_rate_resets(self):
        job = jobs.Job(kind="maint", action="verify")
        for i in range(410):
            job.log(f"line-{i}")
        snap = job.snapshot()
        self.assertEqual(len(snap["logs"]), 400)
        self.assertEqual(snap["log_total"], 410)
        self.assertEqual(snap["log_offset"], 10)
        self.assertEqual(snap["logs"][-1], "line-409")

        job.speed_bps = 12_345_678.0
        job.eta_sec = 42.0
        job._rate_time = time.monotonic() - 10.0
        stale_snap = job.snapshot()
        self.assertEqual(stale_snap["speed_bps"], 0.0)
        self.assertEqual(stale_snap["eta_sec"], 0.0)

    def test_game_update_cancel_during_scan_does_not_raise_space_error(self):
        from azp import game_update as gu

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "AzurPromilia_Game"
            target.mkdir()
            man = {
                "version_code": "200",
                "hash_kind": "md5",
                "cdn_host": "https://cdn.invalid",
                "files": {
                    "huge.pak": {"size": 100 * (2**30), "md5": "0" * 32, "url": "huge.pak"},
                },
            }
            cancel = threading.Event()
            cancel.set()
            res = gu.run(target, man, dry=False, cancel_event=cancel)
            self.assertTrue(res.get("cancelled"))


class JournalCleanTest(unittest.TestCase):
    def _make_journal(self, jdir: Path, name: str, target: Path, backup_file: Path | None = None) -> Path:
        jdir.mkdir(parents=True, exist_ok=True)
        path = jdir / name
        payload = {
            "cmd": "gui",
            "target": str(target.absolute()),
            "time": time.time(),
            "created": [{"path": str((target / "a.bin").absolute()), "size": 10}],
            "backups": ([{"orig": str((target / "idx").absolute()), "saved": str(backup_file.resolve())}]
                        if backup_file else []),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_journal_clean_scopes_prune_backups_safely_and_keep_channel_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            jdir = out / "journal"
            bdir = out / "backup"

            # 渠道切换备份（构造两份旧 + 新）与外部文件，验证冗余去重、越界防护与全清逻辑
            ch_bak_old = bdir / "channel" / "official" / "20260101-100000" / "app_config.dat"
            ch_bak_new = bdir / "channel" / "official" / "20260102-100000" / "app_config.dat"
            ch_bak_old.parent.mkdir(parents=True)
            ch_bak_new.parent.mkdir(parents=True)
            ch_bak_old.write_bytes(b"channel-cfg-old")
            ch_bak_new.write_bytes(b"channel-cfg-new")
            cn_source = out / "cn_sources" / "official" / "app_config.dat"
            cn_source.parent.mkdir(parents=True)
            cn_source.write_bytes(b"source-cfg")
            outside_file = root / "important.txt"
            outside_file.write_bytes(b"keep-me")

            # 各账本关联备份 + 共享备份 + 无主孤立备份
            bak_a1 = bdir / "20260101-100000" / "idx_a1"
            bak_shared = bdir / "20260101-100001" / "idx_shared"
            bak_b1 = bdir / "20260103-100000" / "idx_b1"
            bak_inv = bdir / "20260104-100000" / "idx_inv"
            bak_orphan = bdir / "20260106-100000" / "idx_orphan"
            for p, content in [
                (bak_a1, b"a1-backup"),
                (bak_shared, b"shared-backup"),
                (bak_b1, b"b1-backup"),
                (bak_inv, b"inv-backup"),
                (bak_orphan, b"orphan-backup"),
            ]:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)

            dir_a = root / "AzurPromilia_Game"
            dir_b = root / "AzurPromilia_TC_game"
            missing = root / "Deleted_Game"
            dir_a.mkdir()
            dir_b.mkdir()

            j_a1 = self._make_journal(jdir, "20260101-100000-gui.json", dir_a, bak_a1)
            # 给 j_a1 额外塞入共享备份、渠道备份与外部路径，验证共享保护与越界防护
            d_a1 = journal.load(j_a1)
            d_a1["backups"].extend([
                {"orig": str((dir_a / "s").absolute()), "saved": str(bak_shared.resolve())},
                {"orig": str((dir_a / "c").absolute()), "saved": str(ch_bak_new.resolve())},
                {"orig": str((dir_a / "o").absolute()), "saved": str(outside_file.resolve())},
            ])
            j_a1.write_text(json.dumps(d_a1, ensure_ascii=False), encoding="utf-8")

            j_a2 = self._make_journal(jdir, "20260102-100000-repair.json", dir_a, bak_shared)
            j_b1 = self._make_journal(jdir, "20260103-100000-gui.json", dir_b, bak_b1)
            j_inv = self._make_journal(jdir, "20260104-100000-gui.json", missing, bak_inv)
            j_bad = jdir / "20260105-100000-broken.json"
            j_bad.write_text("{not-json", encoding="utf-8")

            # invalid 预览与清理：删失效账本、其备份、无主时间戳备份及多余旧渠道备份（保留最新 1 份）
            prev_inv = journal.clean("invalid", journal_dir=jdir, backup_dir=bdir, dry=True)
            self.assertEqual(prev_inv["matched"], 2)
            self.assertEqual(prev_inv["backups_matched"], 2)
            self.assertEqual(prev_inv["channel_backups_matched"], 1)
            self.assertEqual(set(prev_inv["names"]), {j_inv.name, j_bad.name})
            self.assertTrue(j_inv.exists() and bak_inv.exists() and bak_orphan.exists() and ch_bak_old.exists())

            res_inv = journal.clean("invalid", journal_dir=jdir, backup_dir=bdir, dry=False)
            self.assertEqual(res_inv["removed"], 2)
            self.assertEqual(res_inv["backups_removed"], 2)
            self.assertEqual(res_inv["channel_backups_removed"], 1)
            self.assertFalse(j_inv.exists() or j_bad.exists())
            self.assertFalse(bak_inv.exists() or bak_orphan.exists())
            self.assertFalse(ch_bak_old.parent.exists())
            self.assertTrue(ch_bak_new.exists())
            self.assertTrue(j_a1.exists() and j_a2.exists() and j_b1.exists())
            self.assertTrue(bak_a1.exists() and bak_shared.exists() and bak_b1.exists())
            self.assertTrue(outside_file.exists())

            # id 清理：删 j_a1 及独占 bak_a1；仍在 j_a2 中引用的 bak_shared、渠道备份与外部文件均保留
            with self.assertRaises(ValueError):
                journal.clean("id", ident="../escape.json", journal_dir=jdir, backup_dir=bdir, dry=False)
            with self.assertRaises(ValueError):
                journal.clean("id", ident="missing.json", journal_dir=jdir, backup_dir=bdir, dry=False)

            res_id = journal.clean("id", ident=j_a1.name, journal_dir=jdir, backup_dir=bdir, dry=False)
            self.assertEqual(res_id["removed"], 1)
            self.assertEqual(res_id["backups_removed"], 1)
            self.assertEqual(res_id["channel_backups_removed"], 0)
            self.assertFalse(j_a1.exists() or bak_a1.exists() or bak_a1.parent.exists())
            self.assertTrue(bak_shared.exists() and ch_bak_new.exists() and outside_file.exists())

            # target 清理：删 j_a2 及现在无引用的 bak_shared，不动 dir_b、bak_b1 与渠道备份
            res_tgt = journal.clean("target", target=dir_a, journal_dir=jdir, backup_dir=bdir, dry=False)
            self.assertEqual(res_tgt["removed"], 1)
            self.assertEqual(res_tgt["backups_removed"], 1)
            self.assertEqual(res_tgt["channel_backups_removed"], 0)
            self.assertFalse(j_a2.exists() or bak_shared.exists())
            self.assertTrue(j_b1.exists() and bak_b1.exists() and ch_bak_new.exists())

            # all 清理：清空剩余账本、覆盖备份与渠道切换备份，但仍保留 cn_sources/ 与外部文件
            res_all = journal.clean("all", journal_dir=jdir, backup_dir=bdir, dry=False)
            self.assertEqual(res_all["removed"], 1)
            self.assertEqual(res_all["backups_removed"], 1)
            self.assertEqual(res_all["channel_backups_removed"], 1)
            self.assertEqual(journal.available(None, journal_dir=jdir), [])
            self.assertFalse(bak_b1.exists() or ch_bak_new.exists())
            self.assertTrue(cn_source.exists() and outside_file.exists())

    def test_repeated_channel_switches_dedup_backups_and_prune_channel_journals(self):
        from azp.ui import channels_swap

        def make_cn(root: Path, cfg: bytes, has_bl: bool, sdk_tag: bytes) -> None:
            (root / "mj_sdk" / "res").mkdir(parents=True, exist_ok=True)
            (root / "mj_sdk" / "res" / "app_config.dat").write_bytes(cfg)
            sdk = root / "AzurPromilia_Data" / "Plugins" / "mj_sdk"
            (sdk / "CefView").mkdir(parents=True, exist_ok=True)
            (sdk / "CefView" / "libcef.dll").write_bytes(b"SAME-CEF")
            (sdk / "union_pcsdk.dll").write_bytes(sdk_tag)
            if has_bl:
                (sdk / "BLPlatform64").mkdir(exist_ok=True)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            src_dir = out / "cn_sources"
            game = root / "AzurPromilia_Game"
            bili_src = root / "Bili_Orig"
            make_cn(game, b"OFFICIAL-V1", False, b"OFF-V1")
            make_cn(bili_src, b"BILI-V1", True, b"BILI-V1")
            channels_swap.extract(game, "official", source_dir=src_dir)
            channels_swap.extract(bili_src, "bilibili", source_dir=src_dir)

            with mock.patch("azp.preflight.running_games", return_value=[]):
                # 连续反复切换 4 次（官 -> B -> 官 -> B -> 官）
                pairs = [
                    ("official", "bilibili"),
                    ("bilibili", "official"),
                    ("official", "bilibili"),
                    ("bilibili", "official"),
                ]
                snaps = []
                for frm, to in pairs:
                    job = jobs.Job(kind="maint", action="channel-switch")
                    jobs._run(job, {
                        "action": "channel-switch",
                        "target": str(game),
                        "from": frm,
                        "to": to,
                        "out": str(out),
                    })
                    snap = job.snapshot()
                    self.assertEqual(snap["status"], "done", snap["error"])
                    snaps.append(snap)

            # 第 3、4 次应直接复用已有备份；每渠道仅 1 份渠道备份；channel 账本与覆盖备份仅留最新 1 笔
            self.assertFalse(snaps[0]["result"]["channel_switch"]["reused_backup"])
            self.assertFalse(snaps[1]["result"]["channel_switch"]["reused_backup"])
            self.assertTrue(snaps[2]["result"]["channel_switch"]["reused_backup"])
            self.assertTrue(snaps[3]["result"]["channel_switch"]["reused_backup"])
            self.assertEqual(len(channels_swap.list_backups("official", out / "backup" / "channel")), 1)
            self.assertEqual(len(channels_swap.list_backups("bilibili", out / "backup" / "channel")), 1)
            self.assertEqual(len(journal.available(game, journal_dir=out / "journal")), 1)

            # 版本更新导致官服 SDK 变化后，再切走会新建备份并自动淘汰旧备份，仍只保留 1 份
            (game / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "union_pcsdk.dll").write_bytes(b"OFF-V2")
            with mock.patch("azp.preflight.running_games", return_value=[]):
                job5 = jobs.Job(kind="maint", action="channel-switch")
                jobs._run(job5, {
                    "action": "channel-switch",
                    "target": str(game),
                    "from": "official",
                    "to": "bilibili",
                    "out": str(out),
                })
                snap5 = job5.snapshot()
                self.assertEqual(snap5["status"], "done", snap5["error"])
            self.assertFalse(snap5["result"]["channel_switch"]["reused_backup"])
            off_baks = channels_swap.list_backups("official", out / "backup" / "channel")
            self.assertEqual(len(off_baks), 1)
            self.assertEqual((off_baks[0] / "Plugins_mj_sdk" / "union_pcsdk.dll").read_bytes(), b"OFF-V2")

    def test_entry_save_same_second_collision_stays_in_custom_journal_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            default_jdir = root / "default_journal"
            custom_jdir = root / "custom_journal"
            game = root / "game"
            game.mkdir()
            with mock.patch.object(journal, "JOURNAL_DIR", default_jdir), \
                 mock.patch.object(journal.time, "strftime", return_value="20260101-120000"):
                e1 = journal.Entry("gui", game, journal_dir=custom_jdir)
                e1.add_created(game / "a.bin", 1)
                p1 = e1.save()
                e2 = journal.Entry("gui", game, journal_dir=custom_jdir)
                e2.add_created(game / "b.bin", 2)
                p2 = e2.save()
            self.assertEqual(p1.parent, custom_jdir)
            self.assertEqual(p2.parent, custom_jdir)
            self.assertNotEqual(p1.name, p2.name)
            self.assertFalse(default_jdir.exists())

    def test_cli_journal_clean_dry_run_guard_and_scopes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            jdir = out / "journal"
            dir_a = root / "AzurPromilia_Game"
            dir_b = root / "AzurPromilia_TC_game"
            dir_a.mkdir()
            dir_b.mkdir()

            j_a = self._make_journal(jdir, "20260101-100000-gui.json", dir_a)
            j_b = self._make_journal(jdir, "20260102-100000-gui.json", dir_b)
            j_inv = self._make_journal(jdir, "20260103-100000-gui.json", root / "Gone")

            # 非交互终端不传 --yes 拒绝删除
            fake_stdin = mock.Mock()
            fake_stdin.isatty.return_value = False
            with mock.patch.object(cli.sys, "stdin", fake_stdin), \
                 contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["journal-clean", "--out", str(out)])
            self.assertEqual(code, 1)
            self.assertTrue(j_inv.exists())

            # --dry-run 不删除
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["journal-clean", "--out", str(out), "--dry-run"])
            self.assertEqual(code, 0)
            self.assertTrue(j_inv.exists())

            # 默认清理失效账本 + --yes
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["journal-clean", "--out", str(out), "--yes"])
            self.assertEqual(code, 0)
            self.assertFalse(j_inv.exists())
            self.assertTrue(j_a.exists() and j_b.exists())

            # 按 --target 清理
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["journal-clean", "--target", str(dir_a), "--out", str(out), "--yes"])
            self.assertEqual(code, 0)
            self.assertFalse(j_a.exists())
            self.assertTrue(j_b.exists())

            # 按 --all 清理
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(["journal-clean", "--all", "--out", str(out), "--yes"])
            self.assertEqual(code, 0)
            self.assertFalse(j_b.exists())

    def test_gui_journal_clean_preview_and_job_respect_custom_out_and_scopes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "custom_out"
            default_jdir = root / "default_journal"
            jdir = out / "journal"
            dir_a = root / "AzurPromilia_Game"
            dir_b = root / "AzurPromilia_TC_game"
            dir_a.mkdir()
            dir_b.mkdir()

            j_a = self._make_journal(jdir, "20260101-100000-gui.json", dir_a)
            j_b = self._make_journal(jdir, "20260102-100000-gui.json", dir_b)

            with mock.patch.object(journal, "JOURNAL_DIR", default_jdir):
                prev = backend.journal_clean_preview({
                    "scope": "target",
                    "target": str(dir_a),
                    "out": str(out),
                })
                self.assertEqual(prev["matched"], 1)
                self.assertEqual(prev["names"], [j_a.name])
                self.assertTrue(j_a.exists())

                with self.assertRaises(ValueError):
                    jobs.start({"action": "journal-clean", "scope": "id"})
                with self.assertRaises(ValueError):
                    jobs.start({"action": "journal-clean", "scope": "target"})
                with self.assertRaises(ValueError):
                    jobs.start({"action": "journal-clean", "scope": "bogus"})

                job = jobs.Job(kind="maint", action="journal-clean")
                jobs._run(job, {
                    "action": "journal-clean",
                    "scope": "id",
                    "id": j_a.name,
                    "out": str(out),
                })
                snap = job.snapshot()
                self.assertEqual(snap["status"], "done", snap["error"])
                self.assertEqual(snap["result"]["journal_clean"]["scope"], "id")
                self.assertEqual(snap["result"]["journal_clean"]["removed"], 1)
                self.assertFalse(j_a.exists())
                self.assertTrue(j_b.exists())

                job_all = jobs.Job(kind="maint", action="journal-clean")
                jobs._run(job_all, {
                    "action": "journal-clean",
                    "scope": "all",
                    "out": str(out),
                })
                snap_all = job_all.snapshot()
                self.assertEqual(snap_all["status"], "done", snap_all["error"])
                self.assertEqual(snap_all["result"]["journal_clean"]["removed"], 1)
                self.assertFalse(j_b.exists())


if __name__ == "__main__":
    unittest.main()
