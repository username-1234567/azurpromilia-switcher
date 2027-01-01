"""针对代理/CDN 择优、桌面快捷方式（含快照联动）与局域网快传的离线单元测试。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from azp import cli, hashes, indexfile, lan, network, profiles, shortcuts
from azp.ui import backend, jobs


def _write_manjuu_client(root: Path, version: str, files: dict[str, bytes]) -> None:
    lines = [f"{len(files)},{len(files)},0"]
    for rel, data in files.items():
        fp = root / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data)
        md5 = hashlib.md5(data).hexdigest()
        lines.append(f"0,{len(data)},{md5},{rel},{rel}")
    csv_path = root / "_tmp_idx.csv"
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        indexfile.write(root, version, "1.0.0", csv_path)
    finally:
        csv_path.unlink(missing_ok=True)


class NetworkProxyAndCdnTest(unittest.TestCase):
    def tearDown(self):
        network.configure(mode="system", url="", auto_cdn=True)

    def test_parse_redact_and_persist_proxy_config(self):
        self.assertEqual(network.parse_proxy("system", ""), ("system", ""))
        self.assertEqual(network.parse_proxy("direct", ""), ("direct", ""))
        self.assertEqual(network.parse_proxy("custom", "127.0.0.1:7890"), ("custom", "http://127.0.0.1:7890"))
        self.assertEqual(
            network.parse_proxy("custom", "socks5://user:secret@127.0.0.1:1080"),
            ("custom", "socks5://user:secret@127.0.0.1:1080"),
        )
        self.assertEqual(
            network.redact_proxy("socks5://user:secret@127.0.0.1:1080"),
            "socks5://***@127.0.0.1:1080",
        )
        for bad in ("", "ftp://127.0.0.1:21", "http://127.0.0.1", "http://127.0.0.1:99999", "http://a b:80"):
            with self.assertRaises(ValueError):
                network.parse_proxy("custom", bad)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            saved = network.save_config(out, mode="custom", url="socks5h://127.0.0.1:7891", auto_cdn=False)
            self.assertEqual(saved["mode"], "custom")
            self.assertFalse(saved["auto_cdn"])
            network.configure(mode="system", url="", auto_cdn=True)
            loaded = network.load_config(out)
            self.assertEqual(loaded["url"], "socks5h://127.0.0.1:7891")
            self.assertFalse(loaded["auto_cdn"])

    def test_socks5_pure_python_handshake_and_http_request(self):
        # 启动一个真实回环 HTTP 目标服务 + 一个最小 RFC1928 SOCKS5 转发代理
        class _TargetHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):  # noqa: N802
                body = b"hello-via-socks5"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        target_srv = HTTPServer(("127.0.0.1", 0), _TargetHandler)
        target_port = target_srv.server_address[1]
        threading.Thread(target=target_srv.serve_forever, daemon=True).start()

        proxy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        proxy_sock.bind(("127.0.0.1", 0))
        proxy_sock.listen(4)
        proxy_port = proxy_sock.getsockname()[1]
        captured_domain: list[str] = []

        def _socks5_server():
            try:
                client, _ = proxy_sock.accept()
                with client:
                    hdr = client.recv(2)
                    nmethods = hdr[1]
                    client.recv(nmethods)
                    client.sendall(b"\x05\x00")
                    req = client.recv(4)
                    self.assertEqual(req[:4], b"\x05\x01\x00\x03")
                    dlen = client.recv(1)[0]
                    domain = client.recv(dlen).decode("ascii")
                    port_be = client.recv(2)
                    dport = struct.unpack("!H", port_be)[0]
                    captured_domain.append(f"{domain}:{dport}")
                    upstream = socket.create_connection(("127.0.0.1", target_port), timeout=5)
                    with upstream:
                        client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + port_be)
                        data = client.recv(4096)
                        upstream.sendall(data)
                        while True:
                            chunk = upstream.recv(4096)
                            if not chunk:
                                break
                            client.sendall(chunk)
            except OSError:
                pass

        threading.Thread(target=_socks5_server, daemon=True).start()
        try:
            with network.urlopen(
                f"http://example.invalid:{target_port}/ping",
                timeout=5,
                proxy_override=("custom", f"socks5h://127.0.0.1:{proxy_port}"),
            ) as resp:
                self.assertEqual(resp.read(), b"hello-via-socks5")
            self.assertEqual(captured_domain, [f"example.invalid:{target_port}"])
        finally:
            proxy_sock.close()
            target_srv.shutdown()
            target_srv.server_close()

    def test_probe_cdns_selects_fastest_and_rewrites_url(self):
        class _FastHandler(BaseHTTPRequestHandler):
            delay = 0.0

            def log_message(self, fmt, *args):
                pass

            def do_HEAD(self):  # noqa: N802
                if self.delay:
                    time.sleep(self.delay)
                self.send_response(200)
                self.end_headers()

        class _SlowHandler(_FastHandler):
            delay = 0.15

        fast_srv = HTTPServer(("127.0.0.1", 0), _FastHandler)
        slow_srv = HTTPServer(("127.0.0.1", 0), _SlowHandler)
        threading.Thread(target=fast_srv.serve_forever, daemon=True).start()
        threading.Thread(target=slow_srv.serve_forever, daemon=True).start()
        fast_host = f"http://127.0.0.1:{fast_srv.server_address[1]}"
        slow_host = f"http://127.0.0.1:{slow_srv.server_address[1]}"
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                best, results = network.select_fastest_cdn({"cdn_hosts": [slow_host, fast_host]}, timeout=3.0)
            self.assertEqual(best, fast_host)
            self.assertEqual(len(results), 2)
            rewritten = network.rewrite_url_host(
                f"{slow_host}/pkg/a.bin?v=1",
                {slow_host.lower(), fast_host.lower()},
                best,
            )
            self.assertEqual(rewritten, f"{fast_host}/pkg/a.bin?v=1")
            # 不在候选清单内的地址绝不改写
            self.assertEqual(
                network.rewrite_url_host("https://other.invalid/x", {slow_host.lower()}, best),
                "https://other.invalid/x",
            )
        finally:
            fast_srv.shutdown()
            fast_srv.server_close()
            slow_srv.shutdown()
            slow_srv.server_close()


class ShortcutsAndLaunchCliTest(unittest.TestCase):
    def test_shortcut_name_validation_and_spec_building(self):
        with self.assertRaises(ValueError):
            shortcuts.sanitize_shortcut_name("bad/name")
        with self.assertRaises(ValueError):
            shortcuts.sanitize_shortcut_name("   ")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "AzurPromilia_Game"
            game.mkdir()
            exe = game / "AzurPromilia.exe"
            exe.write_bytes(b"")
            desk = root / "Desktop"
            desk.mkdir()

            # 未绑定快照：直指官方游戏 exe + 参数
            direct_spec = shortcuts.build_shortcut_spec(
                game_dir=game,
                region_key="cn",
                region_label="国服",
                game_exe=exe,
                base_args=["-start=azurpromilia_launcher"],
                unity_args=["-popupwindow"],
                dest_dir=desk,
            )
            self.assertEqual(Path(direct_spec["target_path"]), exe.resolve())
            self.assertIn("-popupwindow", direct_spec["arguments"])
            self.assertEqual(direct_spec["icon_location"], f"{exe.resolve()},0")

            # 绑定配置快照：指向 azp launch --profile ...，仍使用游戏图标
            prof_spec = shortcuts.build_shortcut_spec(
                game_dir=game,
                region_key="cn",
                region_label="国服",
                game_exe=exe,
                base_args=["-start=azurpromilia_launcher"],
                unity_args=["-popupwindow"],
                profile_name="main_acc",
                data_dir=root / "out",
                dest_dir=desk,
            )
            self.assertIn("launch", prof_spec["arguments"])
            self.assertIn("--profile", prof_spec["arguments"])
            self.assertIn("main_acc", prof_spec["arguments"])
            self.assertEqual(prof_spec["icon_location"], f"{exe.resolve()},0")

            if os.name == "nt":
                created = shortcuts.create_shortcut(direct_spec)
                self.assertTrue(created.is_file())
                self.assertEqual(created.suffix.lower(), ".lnk")

    def test_cli_launch_applies_profile_and_spawns_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "AzurPromilia_Game"
            game.mkdir()
            exe = game / "AzurPromilia.exe"
            exe.write_bytes(b"")
            out_dir = root / "out"

            with mock.patch.object(backend, "_active_game_names", return_value=[]), \
                 mock.patch.object(profiles, "apply_profile") as apply_mock, \
                 mock.patch.object(backend, "_spawn_detached", return_value=(1234, None)) as spawn_mock:
                code = cli.main([
                    "launch",
                    "--target", str(game),
                    "--region", "cn",
                    "--profile", "acc1",
                    "--out", str(out_dir),
                    "--", "-popupwindow",
                ])
            self.assertEqual(code, 0)
            apply_mock.assert_called_once_with("cn", "acc1", out_dir / "profiles", game_dir=game.resolve())
            spawn_mock.assert_called_once_with(
                exe.resolve(),
                ["-start=azurpromilia_launcher", "-popupwindow"],
                game.resolve(),
            )


class LanTransferTest(unittest.TestCase):
    def tearDown(self):
        lan.stop_share()

    def test_lan_share_security_and_receive_with_local_hardlink_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sender_dir = root / "sender" / "AzurPromilia_TC_game"
            local_peer = root / "local_cn" / "AzurPromilia_Game"
            recv_dir = root / "recv" / "AzurPromilia_TC_game"

            shared_data = b"COMMON-FILE-REUSED-LOCALLY" * 200
            diff_data = b"DIFF-FILE-PULLED-OVER-LAN" * 300
            hot_data = b"HOT-UPDATE-MUST-NOT-BE-EXPOSED"

            _write_manjuu_client(sender_dir, "200", {
                "AzurPromilia_Data/common.pak": shared_data,
                "AzurPromilia_Data/diff.pak": diff_data,
            })
            (sender_dir / "HotUpdate").mkdir()
            (sender_dir / "HotUpdate" / "secret.bin").write_bytes(hot_data)
            (sender_dir / "_index" / "paths").write_text('{"lan":true}', encoding="utf-8")

            # 接收方本机已有同盘另一区（含 common.pak）
            (local_peer / "AzurPromilia_Data").mkdir(parents=True)
            (local_peer / "AzurPromilia_Data" / "common.pak").write_bytes(shared_data)

            srv = lan.LanShareServer(sender_dir, region="global", port=0, bind_host="127.0.0.1")
            try:
                base_url = f"http://127.0.0.1:{srv.port}"

                # 1) 错误口令被拒绝（403）
                with self.assertRaisesRegex(RuntimeError, "口令不正确"):
                    lan.fetch_lan_info(base_url, "000000")

                # 2) 清单外热更新文件与路径穿越绝不暴露（404 / 400）
                for bad_path in ("HotUpdate/secret.bin", "../sender/AzurPromilia_TC_game/HotUpdate/secret.bin"):
                    req = urllib.request.Request(
                        f"{base_url}/lan/file?path={bad_path}",
                        headers={"X-Azp-Pin": srv.pin},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(req, timeout=5)
                    self.assertIn(ctx.exception.code, (400, 404))

                # 3) 接收端：common.pak 走本地硬链接复用，diff.pak 走局域网拉取，并补齐 _index
                with mock.patch("azp.preflight.running_games", return_value=[]), \
                     contextlib.redirect_stdout(io.StringIO()):
                    res = lan.receive_from_lan(
                        base_url,
                        srv.pin,
                        recv_dir,
                        share_dirs=[local_peer],
                        workers=4,
                    )
                self.assertEqual(res["failed"], 0)
                self.assertEqual(res["linked"], 1)
                self.assertEqual(res["downloaded"], 1)
                self.assertEqual(res["downloaded_bytes"], len(diff_data))
                self.assertGreaterEqual(res["index_written"], 2)
                self.assertEqual(
                    (local_peer / "AzurPromilia_Data" / "common.pak").stat().st_ino,
                    (recv_dir / "AzurPromilia_Data" / "common.pak").stat().st_ino,
                )
                self.assertEqual((recv_dir / "AzurPromilia_Data" / "diff.pak").read_bytes(), diff_data)
                self.assertEqual((recv_dir / "_index" / "paths").read_text("utf-8"), '{"lan":true}')
                self.assertFalse((recv_dir / "HotUpdate" / "secret.bin").exists())

                # 4) 验证 GUI 后台任务 action="lan-receive" 同样工作
                recv_dir2 = root / "recv2" / "AzurPromilia_TC_game"
                install_rows = [{"key": "cn", "label": "国服", "game": str(local_peer), "installed": True}]
                with mock.patch.object(backend, "_install_rows", return_value=install_rows), \
                     mock.patch.object(jobs.preflight, "running_games", return_value=[]):
                    started = jobs.start({
                        "action": "lan-receive",
                        "url": base_url,
                        "pin": srv.pin,
                        "target": str(recv_dir2),
                        "out": str(root / "out"),
                    })
                    deadline = time.time() + 10
                    snap = jobs.get(started)
                    while snap["status"] == "running" and time.time() < deadline:
                        time.sleep(0.05)
                        snap = jobs.get(started)
                self.assertEqual(snap["status"], "done", snap.get("logs"))
                self.assertEqual(snap["result"]["lan_receive"]["linked"], 1)
                self.assertEqual(snap["result"]["lan_receive"]["downloaded"], 1)
            finally:
                srv.close()


if __name__ == "__main__":
    unittest.main()
