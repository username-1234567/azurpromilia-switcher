from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from azp import cli, update
from azp.ui import jobs


class _FakeHTTPResponse:
    def __init__(
        self,
        body: bytes = b"",
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        chunk_size: int = 0,
    ) -> None:
        self.status = status
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._body = body
        self._pos = 0
        self._chunk_size = chunk_size

    def getheader(self, name: str, default=None):
        return self._headers.get(name.lower(), default)

    def read(self, amt: int | None = None) -> bytes:
        if self._pos >= len(self._body):
            return b""
        if amt is None or amt < 0:
            out = self._body[self._pos:]
            self._pos = len(self._body)
            return out
        step = min(amt, self._chunk_size) if self._chunk_size > 0 else amt
        out = self._body[self._pos:self._pos + step]
        self._pos += len(out)
        return out


class _FakeConnection:
    def __init__(self, response: _FakeHTTPResponse) -> None:
        self._response = response
        self.closed = False
        self.requests: list[tuple[str, str, dict]] = []

    def request(self, method: str, target: str, headers: dict | None = None) -> None:
        self.requests.append((method, target, dict(headers or {})))

    def getresponse(self) -> _FakeHTTPResponse:
        return self._response

    def close(self) -> None:
        self.closed = True


class SelfUpdateCoreTest(unittest.TestCase):
    def setUp(self):
        self._old_state = update.status()
        self._old_release = update._last_release
        self._old_auto = update._auto_started
        self._old_apply = update.apply_status()
        update._state = {"status": "idle", "current": update.__version__}
        update._last_release = None
        update._auto_started = False
        update._apply_cancel.clear()
        update._apply_state.update(
            {
                "status": "idle",
                "phase": "",
                "current": update.__version__,
                "latest": "",
                "downloaded": 0,
                "total": 0,
                "pct": 0.0,
                "speed": 0.0,
                "error": "",
                "url": update.RELEASE_URL,
                "handoff_url": "",
                "reopen_browser": False,
            }
        )

    def tearDown(self):
        update._state = self._old_state
        update._last_release = self._old_release
        update._auto_started = self._old_auto
        update._apply_cancel.clear()
        update._apply_state.clear()
        update._apply_state.update(self._old_apply)

    def test_prerelease_version_comparison_and_smoke(self):
        self.assertGreater(update._version("1.0.0-pre"), update._version("0.5.0"))
        self.assertGreater(update._version("1.0.0"), update._version("1.0.0-pre"))
        self.assertGreater(update._version("v1.0.0-pre.2"), update._version("1.0.0-pre.1"))
        self.assertEqual(update._version("v1.0.0-pre"), update._version("1.0.0-pre"))
        with tempfile.TemporaryDirectory() as tmp:
            cand = Path(tmp) / "azp.exe.new"
            cand.write_bytes(b"MZ" + b"payload" * 16)
            ok_proc = subprocess.CompletedProcess([str(cand), "--version"], 0, stdout="azp 1.0.0-pre\n", stderr="")
            with mock.patch.object(update.subprocess, "run", return_value=ok_proc):
                self.assertEqual(update.verify_candidate_exe(cand, "v1.0.0-pre"), "1.0.0-pre")

    def test_validate_download_url_whitelist(self):
        good = [
            "https://github.com/username-1234567/azurpromilia-switcher/releases/download/v0.6.0/azp.exe",
            "https://objects.githubusercontent.com/github-production-release-asset/azp.exe",
            "https://release-assets.githubusercontent.com/asset/123",
        ]
        for url in good:
            self.assertEqual(update.validate_download_url(url), url)

        bad = [
            "",
            "http://github.com/username-1234567/azurpromilia-switcher/releases/download/v0.6.0/azp.exe",
            "https://evil.example/azp.exe",
            "https://github.com.evil.example/azp.exe",
            "file:///C:/azp.exe",
        ]
        for url in bad:
            with self.assertRaises(ValueError, msg=url):
                update.validate_download_url(url)

    def test_parse_sha256_text_and_asset_digest(self):
        h1 = "a" * 64
        h2 = "b" * 64
        self.assertEqual(update.parse_sha256_text(f"{h1}  azp.exe\n"), h1)
        self.assertEqual(update.parse_sha256_text(f"{h1.upper()} *dist/azp.exe\n"), h1)
        self.assertEqual(
            update.parse_sha256_text(f"{h2}  other.bin\n{h1}  azp.exe\n"),
            h1,
        )
        self.assertEqual(update.parse_sha256_text(h1), h1)
        self.assertEqual(update.parse_asset_digest(f"sha256:{h1.upper()}"), h1)
        self.assertEqual(update.parse_asset_digest("md5:" + "0" * 32), "")
        with self.assertRaises(ValueError):
            update.parse_sha256_text("not-a-hash  azp.exe")

    def test_parse_release_payload_extracts_trusted_assets_only(self):
        h = "c" * 64
        payload = {
            "tag_name": "v0.9.0",
            "html_url": "https://github.com/username-1234567/azurpromilia-switcher/releases/tag/v0.9.0",
            "assets": [
                {
                    "name": "azp.exe",
                    "browser_download_url": "https://github.com/username-1234567/azurpromilia-switcher/releases/download/v0.9.0/azp.exe",
                    "size": 12345678,
                    "digest": f"sha256:{h}",
                },
                {
                    "name": "azp.exe.sha256",
                    "browser_download_url": "https://github.com/username-1234567/azurpromilia-switcher/releases/download/v0.9.0/azp.exe.sha256",
                    "size": 74,
                },
            ],
        }
        info = update._parse_release_payload(payload)
        self.assertEqual(info["tag"], "v0.9.0")
        self.assertEqual(info["exe_size"], 12345678)
        self.assertEqual(info["exe_digest"], h)
        self.assertTrue(info["exe_url"].endswith("/azp.exe"))
        self.assertTrue(info["sha256_url"].endswith("/azp.exe.sha256"))

        evil_payload = {
            "tag_name": "v0.9.0",
            "html_url": "https://evil.example/release",
            "assets": [
                {"name": "azp.exe", "browser_download_url": "https://evil.example/azp.exe", "size": 100},
            ],
        }
        evil_info = update._parse_release_payload(evil_payload)
        self.assertEqual(evil_info["url"], update.RELEASE_URL)
        self.assertEqual(evil_info["exe_url"], "")

    def test_clean_child_env_resets_pyinstaller_vars(self):
        with mock.patch.dict(
            os.environ,
            {
                "_MEIPASS2": "C:/Temp/_MEI123",
                "_PYI_APPLICATION_HOME_DIR": "C:/Temp/_MEI123",
                "_PYI_PARENT_PROCESS_LEVEL": "1",
                "_PYI_ARCHIVE_FILE": "C:/azp.exe",
            },
            clear=False,
        ):
            env = update._clean_child_env()
        self.assertEqual(env.get("PYINSTALLER_RESET_ENVIRONMENT"), "1")
        for k in ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL", "_PYI_ARCHIVE_FILE"):
            self.assertNotIn(k, env)

    def test_self_update_capability_checks_writable_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "azp.exe"
            exe.write_bytes(b"MZ" + b"\x00" * 64)
            cap = update.self_update_capability(exe_path=exe)
            self.assertTrue(cap["supported"])
            self.assertEqual(Path(cap["exe_path"]), exe.resolve())

            with mock.patch.object(Path, "write_bytes", side_effect=PermissionError("denied")):
                cap_ro = update.self_update_capability(exe_path=exe)
            self.assertFalse(cap_ro["supported"])
            self.assertEqual(cap_ro["reason"], "not_writable")

        # 源码运行模式下默认返回 not_frozen
        if not getattr(update.sys, "frozen", False):
            cap_src = update.self_update_capability()
            self.assertFalse(cap_src["supported"])
            self.assertIn(cap_src["reason"], ("not_frozen", "not_windows"))

    def test_http_open_follow_blocks_untrusted_redirect(self):
        redir_resp = _FakeHTTPResponse(
            b"",
            status=302,
            headers={"Location": "https://evil.example/malicious.exe"},
        )
        fake_conn = _FakeConnection(redir_resp)
        with mock.patch.object(update.network, "make_connection", return_value=(fake_conn, "/azp.exe")):
            with self.assertRaisesRegex(ValueError, "不受信任"):
                update._http_open_follow(
                    "https://github.com/username-1234567/azurpromilia-switcher/releases/download/v0.9.0/azp.exe"
                )
        self.assertTrue(fake_conn.closed)

    def test_verify_candidate_exe_checks_pe_header_and_smoke_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.exe"
            bad.write_bytes(b"NOT_PE")
            with self.assertRaisesRegex(ValueError, "有效的 Windows 可执行程序"):
                update.verify_candidate_exe(bad, "v0.9.0")

            cand = Path(tmp) / "azp.exe.new"
            cand.write_bytes(b"MZ" + b"payload" * 16)

            ok_proc = subprocess.CompletedProcess([str(cand), "--version"], 0, stdout="azp 0.9.0\n", stderr="")
            # 模拟杀软短暂占锁后重试成功
            with mock.patch.object(
                update.subprocess,
                "run",
                side_effect=[PermissionError("av scan"), ok_proc],
            ), mock.patch.object(update.time, "sleep"):
                ver = update.verify_candidate_exe(cand, "v0.9.0", expected_size=cand.stat().st_size)
            self.assertEqual(ver, "0.9.0")

            wrong_proc = subprocess.CompletedProcess([str(cand), "--version"], 0, stdout="azp 0.8.0\n", stderr="")
            with mock.patch.object(update.subprocess, "run", return_value=wrong_proc):
                with self.assertRaisesRegex(RuntimeError, "版本号不匹配"):
                    update.verify_candidate_exe(cand, "v0.9.0")

    def test_replace_and_rollback_executable_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cur = root / "azp.exe"
            cand = root / "azp.exe.new"
            cur.write_bytes(b"MZ-OLD")
            cand.write_bytes(b"MZ-NEW")

            backup = update.replace_executable(cur, cand)
            self.assertEqual(cur.read_bytes(), b"MZ-NEW")
            self.assertEqual(backup.read_bytes(), b"MZ-OLD")
            self.assertFalse(cand.exists())

            # 模拟新版启动失败 → 自动回滚
            self.assertTrue(update.rollback_executable(cur, backup))
            self.assertEqual(cur.read_bytes(), b"MZ-OLD")
            self.assertFalse(backup.exists())

            # 模拟启动时清理旧残留文件（不影响 azp.exe 和用户文件）
            (root / "azp.exe.old").write_bytes(b"old")
            (root / "azp.exe.old.999").write_bytes(b"old2")
            (root / "azp.exe.new").write_bytes(b"partial")
            (root / "azp.exe.failed").write_bytes(b"failed")
            (root / "keep.json").write_text("{}", encoding="utf-8")
            update.cleanup_stale_files(exe_path=cur, background=False)
            self.assertTrue(cur.is_file())
            self.assertTrue((root / "keep.json").is_file())
            self.assertFalse((root / "azp.exe.old").exists())
            self.assertFalse((root / "azp.exe.old.999").exists())
            self.assertFalse((root / "azp.exe.new").exists())
            self.assertFalse((root / "azp.exe.failed").exists())

    def test_replace_executable_rolls_back_on_second_step_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cur = root / "azp.exe"
            cand = root / "azp.exe.new"
            cur.write_bytes(b"MZ-OLD")
            cand.write_bytes(b"MZ-NEW")

            with mock.patch.object(update.os, "replace", side_effect=OSError("disk error")):
                with self.assertRaisesRegex(RuntimeError, "替换程序文件失败"):
                    update.replace_executable(cur, cand)
            self.assertEqual(cur.read_bytes(), b"MZ-OLD")
            self.assertTrue(cand.is_file())

    def test_apply_update_sync_end_to_end_and_sha_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cur = root / "azp.exe"
            cur.write_bytes(b"MZ-OLD-BINARY")
            new_bytes = b"MZ" + b"NEW-RELEASE-BINARY" * 2048
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            release = {
                "tag": "v9.9.0",
                "url": "https://github.com/username-1234567/azurpromilia-switcher/releases/tag/v9.9.0",
                "exe_url": "https://github.com/username-1234567/azurpromilia-switcher/releases/download/v9.9.0/azp.exe",
                "exe_size": len(new_bytes),
                "exe_digest": new_sha,
                "sha256_url": "https://github.com/username-1234567/azurpromilia-switcher/releases/download/v9.9.0/azp.exe.sha256",
            }

            def fake_open(url, **_kw):
                if url.endswith(".sha256"):
                    resp = _FakeHTTPResponse(f"{new_sha}  azp.exe\n".encode("ascii"))
                    return _FakeConnection(resp), resp
                resp = _FakeHTTPResponse(
                    new_bytes,
                    headers={"Content-Length": str(len(new_bytes))},
                    chunk_size=4096,
                )
                return _FakeConnection(resp), resp

            ok_proc = subprocess.CompletedProcess(["azp.exe.new", "--version"], 0, stdout="azp 9.9.0\n", stderr="")
            stages: list[str] = []
            with mock.patch.object(update, "_fetch_release_info", return_value=release), \
                 mock.patch.object(update, "_http_open_follow", side_effect=fake_open), \
                 mock.patch.object(update.subprocess, "run", return_value=ok_proc):
                res = update.apply_update_sync(
                    exe_path=cur,
                    on_stage=lambda s, _e: stages.append(s) if not stages or stages[-1] != s else None,
                )

            self.assertTrue(res["updated"])
            self.assertEqual(res["latest"], "v9.9.0")
            self.assertEqual(res["sha256"], new_sha)
            self.assertEqual(cur.read_bytes(), new_bytes)
            self.assertEqual(Path(res["backup_path"]).read_bytes(), b"MZ-OLD-BINARY")
            self.assertEqual(stages, ["preparing", "downloading", "verifying", "replacing"])

            # 校验和不一致时拒绝替换且保留原文件
            cur.write_bytes(b"MZ-KEEP-ME")
            bad_release = dict(release, exe_digest="")

            def fake_open_bad(url, **_kw):
                if url.endswith(".sha256"):
                    resp = _FakeHTTPResponse(("0" * 64 + "  azp.exe\n").encode("ascii"))
                    return _FakeConnection(resp), resp
                resp = _FakeHTTPResponse(new_bytes, headers={"Content-Length": str(len(new_bytes))})
                return _FakeConnection(resp), resp

            with mock.patch.object(update, "_fetch_release_info", return_value=bad_release), \
                 mock.patch.object(update, "_http_open_follow", side_effect=fake_open_bad):
                with self.assertRaisesRegex(ValueError, "SHA-256 校验不匹配"):
                    update.apply_update_sync(exe_path=cur)
            self.assertEqual(cur.read_bytes(), b"MZ-KEEP-ME")
            self.assertFalse((root / "azp.exe.new").exists())

            # 下载过程中取消应清理临时文件且保留原文件
            cancel = threading.Event()

            def on_stage_cancel(stage, extra):
                if stage == "downloading" and extra.get("downloaded", 0) > 0:
                    cancel.set()

            with mock.patch.object(update, "_fetch_release_info", return_value=release), \
                 mock.patch.object(update, "_http_open_follow", side_effect=fake_open):
                with self.assertRaises(update.UpdateCancelled):
                    update.apply_update_sync(exe_path=cur, cancel_event=cancel, on_stage=on_stage_cancel)
            self.assertEqual(cur.read_bytes(), b"MZ-KEEP-ME")
            self.assertFalse((root / "azp.exe.new").exists())

    def test_start_apply_async_success_and_spawn_failure_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cur = root / "azp.exe"
            cur.write_bytes(b"MZ-ORIG")
            new_bytes = b"MZ-UPDATED" * 256
            new_sha = hashlib.sha256(new_bytes).hexdigest()

            # 1) 后台任务运行中应直接拦截
            with self.assertRaisesRegex(RuntimeError, "后台任务正在运行"):
                update.start_apply(
                    data_dir=str(root),
                    is_job_running=lambda: True,
                    exe_path=cur,
                )

            # 2) 新版拉起失败时自动回滚到旧版
            def fake_apply_sync(**kw):
                on_stage = kw.get("on_stage")
                if on_stage:
                    on_stage("replacing", {"latest": "v9.9.0"})
                cand = root / "azp.exe.new"
                cand.write_bytes(new_bytes)
                backup = update.replace_executable(cur, cand)
                return {
                    "updated": True,
                    "current": update.__version__,
                    "latest": "v9.9.0",
                    "url": update.RELEASE_URL,
                    "sha256": new_sha,
                    "exe_path": str(cur),
                    "backup_path": str(backup),
                }

            before_called = threading.Event()
            with mock.patch.object(update, "apply_update_sync", side_effect=fake_apply_sync), \
                 mock.patch.object(update, "spawn_updated_gui", side_effect=RuntimeError("启动超时")):
                update.start_apply(
                    data_dir=str(root),
                    on_before_replace=before_called.set,
                    exe_path=cur,
                )
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and update.is_updating():
                    time.sleep(0.05)

            self.assertTrue(before_called.is_set())
            self.assertEqual(update.apply_status()["status"], "error")
            self.assertIn("启动超时", update.apply_status()["error"])
            self.assertEqual(cur.read_bytes(), b"MZ-ORIG")

            # 3) 正常完成交接返回 handoff_url 并触发 on_restarted
            restarted_called = threading.Event()
            with mock.patch.object(update, "apply_update_sync", side_effect=fake_apply_sync), \
                 mock.patch.object(
                     update,
                     "spawn_updated_gui",
                     return_value={"handoff_url": "http://127.0.0.1:54321/?token=newtok", "reopen_browser": False, "pid": 4321},
                 ):
                update.start_apply(
                    data_dir=str(root),
                    on_restarted=restarted_called.set,
                    exe_path=cur,
                )
                self.assertTrue(restarted_called.wait(timeout=5.0))

            snap = update.apply_status()
            self.assertEqual(snap["status"], "restarted")
            self.assertEqual(snap["handoff_url"], "http://127.0.0.1:54321/?token=newtok")
            self.assertEqual(cur.read_bytes(), new_bytes)

    def test_jobs_start_blocked_while_self_updating(self):
        update._apply_state["status"] = "downloading"
        with self.assertRaisesRegex(RuntimeError, "正在更新工具本体"):
            jobs.start({"action": "manifests"})

    def test_write_handoff_file_and_cli_self_update_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "handoff.json"
            update.write_handoff_file(fp, "http://127.0.0.1:12345/?token=abc", "0.9.0")
            data = json.loads(fp.read_text("utf-8"))
            self.assertEqual(data["url"], "http://127.0.0.1:12345/?token=abc")
            self.assertEqual(data["version"], "0.9.0")

        buf = io.StringIO()
        with mock.patch.object(
            update,
            "check",
            return_value={
                "status": "update",
                "current": "0.5.0",
                "latest": "v0.6.0",
                "url": update.RELEASE_URL,
                "can_self_update": True,
                "asset_size": 15 * 1024 * 1024,
            },
        ), contextlib.redirect_stdout(buf):
            code = cli.main(["self-update", "--check"])
        self.assertEqual(code, 0)
        self.assertIn("v0.6.0", buf.getvalue())
        self.assertIn("azp self-update", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
