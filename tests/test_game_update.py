"""离线测试：游戏原地更新、同卷硬链接共享/去重、废弃包清理与热更新隔离。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from azp import cli, fetch, game_update, hashes, indexfile, journal, paths, yostar
from azp.ui import backend, jobs


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _index_csv(files: dict[str, dict]) -> str:
    lines = [f"{len(files)},{len(files)},0"]
    for rel, info in files.items():
        lines.append(f"0,{info['size']},{info['md5']},{rel},{info['url']}")
    return "\n".join(lines) + "\n"


class GameUpdateCoreTest(unittest.TestCase):
    def test_in_place_update_relinks_dedups_downloads_cleans_and_keeps_hotupdate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            peer = root / "cn" / "AzurPromilia_Game"
            target = root / "global" / "AzurPromilia_TC_game"
            peer.mkdir(parents=True)
            target.mkdir(parents=True)

            # 准备文件数据
            data_same = b"same-dup-content-v2"
            data_linked = b"already-shared-v2"
            data_old_shared = b"old-v1-shared"
            data_new_shared = b"new-v2-shared-bigger-payload"
            data_old_unique = b"old-v1-unique"
            data_new_unique = b"new-v2-unique-payload"
            data_obsolete = b"obsolete-v1-only"
            data_hot = b"hot-update-must-stay-untouched"

            # 同卷源区（已更新到 v200）
            (peer / "same_dup.bin").write_bytes(data_same)
            (peer / "already_linked.bin").write_bytes(data_linked)
            (peer / "outdated_shared.bin").write_bytes(data_new_shared)

            # 目标区（处于 v100，并含热更新文件）
            (target / "same_dup.bin").write_bytes(data_same)  # 独立副本，应被去重
            os.link(peer / "already_linked.bin", target / "already_linked.bin")
            (target / "outdated_shared.bin").write_bytes(data_old_shared)
            (target / "outdated_unique.bin").write_bytes(data_old_unique)
            (target / "obsolete_v100.bin").write_bytes(data_obsolete)
            (target / "HotUpdate").mkdir()
            (target / "HotUpdate" / "keep_me.bin").write_bytes(data_hot)

            v100_files = {
                "same_dup.bin": {"size": len(data_same), "md5": _md5(data_same), "url": "s"},
                "already_linked.bin": {"size": len(data_linked), "md5": _md5(data_linked), "url": "l"},
                "outdated_shared.bin": {"size": len(data_old_shared), "md5": _md5(data_old_shared), "url": "os"},
                "outdated_unique.bin": {"size": len(data_old_unique), "md5": _md5(data_old_unique), "url": "ou"},
                "obsolete_v100.bin": {"size": len(data_obsolete), "md5": _md5(data_obsolete), "url": "ob"},
            }
            v100_csv = root / "v100.csv"
            v100_csv.write_text(_index_csv(v100_files), "utf-8")
            indexfile.write(target, "100", "1.0.0", v100_csv)
            (target / "_index" / "paths").write_text('{"keep":true}', "utf-8")

            v200_files = {
                "same_dup.bin": {"size": len(data_same), "md5": _md5(data_same), "url": "s"},
                "already_linked.bin": {"size": len(data_linked), "md5": _md5(data_linked), "url": "l"},
                "outdated_shared.bin": {"size": len(data_new_shared), "md5": _md5(data_new_shared), "url": "ns"},
                "outdated_unique.bin": {"size": len(data_new_unique), "md5": _md5(data_new_unique), "url": "nu"},
            }
            v200_csv = root / "v200.csv"
            v200_csv.write_text(_index_csv(v200_files), "utf-8")
            v200_man = {
                "label": "台服",
                "version_code": "200",
                "version_name": "2.0.0",
                "game_folder_name": "AzurPromilia_TC_game",
                "cdn_host": "https://cdn.invalid",
                "total_size": sum(f["size"] for f in v200_files.values()),
                "files": v200_files,
            }

            # 1) 预览模式：不改动任何文件
            with contextlib.redirect_stdout(io.StringIO()):
                preview = game_update.run(
                    target, v200_man,
                    index_csv=v200_csv,
                    share_dirs=[peer],
                    dry=True,
                    cache=root / "cache" / "crc64.json",
                )
            self.assertEqual(preview["old_version"], "100")
            self.assertEqual(preview["new_version"], "200")
            self.assertEqual(preview["already_shared"], 1)
            self.assertEqual(preview["linked_update"], 1)
            self.assertEqual(preview["linked_dedup"], 1)
            self.assertEqual(preview["dedup_freed_bytes"], len(data_same))
            self.assertEqual(preview["downloaded"], 1)
            self.assertEqual(preview["obsolete_count"], 1)
            self.assertTrue((target / "obsolete_v100.bin").exists())
            self.assertEqual((target / "outdated_shared.bin").read_bytes(), data_old_shared)

            # 2) 正式执行
            def fake_download(pool, url, dest, size, expect, kind=hashes.MD5, **kwargs):
                self.assertIsNone(kwargs.get("journal"))  # 大资源不整份备份进 out/backup
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data_new_unique)
                return True, "ok"

            backup_dir = root / "backup"
            journal_dir = root / "journal"
            with mock.patch.object(fetch, "download_one", side_effect=fake_download), \
                 mock.patch.object(journal, "BACKUP_DIR", backup_dir), \
                 mock.patch.object(journal, "JOURNAL_DIR", journal_dir), \
                 contextlib.redirect_stdout(io.StringIO()):
                entry = journal.Entry("update-game", target)
                res = game_update.run(
                    target, v200_man,
                    index_csv=v200_csv,
                    share_dirs=[peer],
                    dry=False,
                    cache=root / "cache" / "crc64.json",
                    journal=entry,
                )

            self.assertEqual(res["failed"], 0)
            self.assertEqual(res["linked_update"], 1)
            self.assertEqual(res["linked_dedup"], 1)
            self.assertEqual(res["dedup_freed_bytes"], len(data_same))
            self.assertEqual(res["downloaded"], 1)
            self.assertEqual(res["obsolete_count"], 1)

            # 验证硬链接共享（同一 inode）
            for name in ("same_dup.bin", "already_linked.bin", "outdated_shared.bin"):
                pst = (peer / name).stat()
                tst = (target / name).stat()
                self.assertEqual((pst.st_dev, pst.st_ino), (tst.st_dev, tst.st_ino), name)
            self.assertEqual((target / "outdated_shared.bin").read_bytes(), data_new_shared)
            self.assertEqual((target / "outdated_unique.bin").read_bytes(), data_new_unique)
            self.assertFalse((target / "obsolete_v100.bin").exists())
            # 热更新文件完好无损
            self.assertEqual((target / "HotUpdate" / "keep_me.bin").read_bytes(), data_hot)
            # 启动器索引更新且 _index/paths 保留
            vdoc = json.loads((target / "_index" / "version").read_text("utf-8"))
            self.assertEqual(vdoc["version"], "200")
            self.assertTrue((target / "_index" / "200").is_file())
            self.assertEqual((target / "_index" / "paths").read_text("utf-8"), '{"keep":true}')
            # 备份目录只备份了小索引文件，不包含游戏大文件
            backed_names = [p.name for p in backup_dir.rglob("*") if p.is_file()]
            self.assertTrue(any("version" in n for n in backed_names))
            self.assertFalse(any("outdated_unique" in n or "same_dup" in n for n in backed_names))

    def test_jp_update_uses_path_map_and_finalizes_yostar_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cn = root / "cn" / "AzurPromilia_Game"
            jp = root / "jp" / "AZUPRO_JP"
            (cn / "AzurPromilia_Data").mkdir(parents=True)
            (jp / "AzurPromiliaJP_Data").mkdir(parents=True)
            (jp / "HotUpdate").mkdir()

            data_shared = b"jp-cn-shared-bundle"
            (cn / "AzurPromilia_Data" / "shared.bin").write_bytes(data_shared)
            (jp / "AzurPromiliaJP_Data" / "shared.bin").write_bytes(b"old-jp")
            (jp / "old_only.bin").write_bytes(b"old-jp-only")
            (jp / "HotUpdate" / "jp_hot.bin").write_bytes(b"stay")

            crc_shared = hashes.digest_bytes(data_shared, hashes.CRC64)
            # 写入旧版日服 manifest.json
            old_man = {
                "version_code": "1.0.0",
                "basis": "/pkg/",
                "launch_entry": "AzurPromiliaJP.exe",
                "hash_kind": "crc64",
                "files": {
                    "AzurPromiliaJP_Data/shared.bin": {"size": 6, "md5": "1", "url": "u"},
                    "old_only.bin": {"size": 11, "md5": "2", "url": "u"},
                },
            }
            yostar.finalize(jp, old_man)

            new_man = {
                "label": "日服",
                "version_code": "2.0.0",
                "basis": "/pkg2/",
                "launch_entry": "AzurPromiliaJP.exe",
                "hash_kind": "crc64",
                "cdn_host": "https://cdn.invalid",
                "path_map": [list(p) for p in yostar.PATH_MAP],
                "total_size": len(data_shared),
                "files": {
                    "AzurPromiliaJP_Data/shared.bin": {
                        "size": len(data_shared),
                        "md5": crc_shared,
                        "url": "https://cdn.invalid/shared.bin",
                    },
                },
            }

            with mock.patch.object(game_update.native, "crc64_for", return_value={}), \
                 contextlib.redirect_stdout(io.StringIO()):
                res = game_update.run(
                    jp, new_man,
                    share_dirs=[cn],
                    dry=False,
                    cache=root / "cache" / "crc64.json",
                )

            self.assertEqual(res["failed"], 0)
            self.assertEqual(res["old_version"], "1.0.0")
            self.assertEqual(res["new_version"], "2.0.0")
            self.assertEqual(res["linked_update"], 1)
            self.assertEqual(res["downloaded"], 0)
            self.assertEqual(res["obsolete_count"], 1)
            cn_st = (cn / "AzurPromilia_Data" / "shared.bin").stat()
            jp_st = (jp / "AzurPromiliaJP_Data" / "shared.bin").stat()
            self.assertEqual((cn_st.st_dev, cn_st.st_ino), (jp_st.st_dev, jp_st.st_ino))
            self.assertFalse((jp / "old_only.bin").exists())
            self.assertEqual((jp / "HotUpdate" / "jp_hot.bin").read_bytes(), b"stay")
            cfg = json.loads((jp / "game-launcher-config.json").read_text("utf-8"))
            self.assertEqual(cfg["version"], "2.0.0")


class GameUpdateCliAndGuiTest(unittest.TestCase):
    def test_cli_update_game_blocks_running_game_and_runs_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "AzurPromilia_Game"
            target.mkdir()
            (target / "a.bin").write_bytes(b"old")
            man_path = root / "manifest.json"
            data_new = b"new-content"
            files = {"a.bin": {"size": len(data_new), "md5": _md5(data_new), "url": "a"}}
            man_path.write_text(json.dumps({
                "label": "国服",
                "version_code": "200",
                "version_name": "2.0.0",
                "game_folder_name": "AzurPromilia_Game",
                "cdn_host": "https://cdn.invalid",
                "total_size": len(data_new),
                "files": files,
            }), "utf-8")
            (root / "index.csv").write_text(_index_csv(files), "utf-8")

            # 游戏运行时拒绝执行正式更新
            out = io.StringIO()
            with mock.patch.object(cli.detect, "find_installs", return_value=[]), \
                 mock.patch.object(cli.preflight, "running_games", return_value=["AzurPromilia.exe"]), \
                 contextlib.redirect_stdout(out):
                code = cli.main([
                    "update-game", "--target", str(target), "--manifest", str(man_path),
                    "--out", str(root / "out"),
                ])
            self.assertEqual(code, 1)
            self.assertIn("正在运行", out.getvalue())

            # dry-run 不受运行拦截，正常预览
            out = io.StringIO()
            with mock.patch.object(cli.detect, "find_installs", return_value=[]), \
                 contextlib.redirect_stdout(out):
                code = cli.main([
                    "update-game", "--target", str(target), "--manifest", str(man_path),
                    "--out", str(root / "out"), "--dry-run",
                ])
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("需下载更新 1 个", out.getvalue())

    def test_gui_game_update_job_auto_shares_peer_region(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            peer = root / "cn" / "AzurPromilia_Game"
            target = root / "global" / "AzurPromilia_TC_game"
            peer.mkdir(parents=True)
            target.mkdir(parents=True)
            payload = b"shared-v2-file"
            (peer / "a.bin").write_bytes(payload)
            (target / "a.bin").write_bytes(b"v1")

            out_dir = root / "out"
            (out_dir / "global").mkdir(parents=True)
            files = {"a.bin": {"size": len(payload), "md5": _md5(payload), "url": "a"}}
            (out_dir / "global" / "index.csv").write_text(_index_csv(files), "utf-8")
            man = {
                "label": "台服",
                "version_code": "200",
                "version_name": "2.0.0",
                "game_folder_name": "AzurPromilia_TC_game",
                "cdn_host": "https://cdn.invalid",
                "total_size": len(payload),
                "files": files,
            }
            install_rows = [
                {"key": "cn", "label": "国服", "game": str(peer), "installed": True},
                {"key": "global", "label": "台服", "game": str(target), "installed": True},
            ]

            with mock.patch.object(backend, "_install_rows", return_value=install_rows), \
                 mock.patch.object(backend, "_manifest_for", return_value=(man, [])), \
                 mock.patch.object(jobs.preflight, "running_games", return_value=[]):
                started = jobs.start({
                    "action": "game-update",
                    "target": str(target),
                    "key": "global",
                    "out": str(out_dir),
                })
                deadline = time.time() + 10
                snap = jobs.get(started)
                while snap["status"] == "running" and time.time() < deadline:
                    time.sleep(0.05)
                    snap = jobs.get(started)

            self.assertEqual(snap["status"], "done", snap.get("logs"))
            gu = snap["result"]["game_update"]
            self.assertEqual(gu["linked_update"], 1)
            self.assertEqual(gu["downloaded"], 0)
            self.assertEqual((target / "a.bin").read_bytes(), payload)
            self.assertEqual((peer / "a.bin").stat().st_ino, (target / "a.bin").stat().st_ino)


class LaunchGameTest(unittest.TestCase):
    def setUp(self):
        backend._LAUNCHED_PROC = None
        backend._LAUNCHED_NAME = ""
        backend._LAUNCH_COOLDOWN_UNTIL = 0.0

    def tearDown(self):
        backend._LAUNCHED_PROC = None
        backend._LAUNCHED_NAME = ""
        backend._LAUNCH_COOLDOWN_UNTIL = 0.0

    def test_launch_game_cn_passes_launcher_arg_and_blocks_simultaneous(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "AzurPromilia_Game"
            game_dir.mkdir()
            exe = game_dir / "AzurPromilia.exe"
            exe.write_bytes(b"")
            rows = [{"key": "cn", "label": "国服", "game": str(game_dir),
                     "installed": True, "kind": "manjuu"}]

            fake_proc = mock.Mock()
            fake_proc.poll.return_value = None  # 进程仍在运行

            with mock.patch.object(backend, "_install_rows", return_value=rows), \
                 mock.patch.object(jobs, "is_running", return_value=False), \
                 mock.patch.object(backend.preflight, "running_games", return_value=[]), \
                 mock.patch.object(backend, "_spawn_detached", return_value=(4321, fake_proc)) as spawn:
                res = backend.launch_game({"target": str(game_dir), "out": str(root / "out")})
                self.assertEqual(res["pid"], 4321)
                self.assertEqual(res["args"], ["-start=azurpromilia_launcher"])
                self.assertTrue(res["running"])
                spawn.assert_called_once_with(exe.resolve(), ["-start=azurpromilia_launcher"], game_dir.resolve())

                # 进程尚未退出时，status 为 running 且再次启动必须被逻辑拒绝
                self.assertTrue(backend.launch_status()["running"])
                with self.assertRaisesRegex(ValueError, "正在运行"):
                    backend.launch_game({"target": str(game_dir), "out": str(root / "out")})

                # 进程退出且冷却过后恢复可启动
                fake_proc.poll.return_value = 0
                backend._LAUNCH_COOLDOWN_UNTIL = 0.0
                self.assertFalse(backend.launch_status()["running"])

                # 未检测到的目录必须拒绝
                with self.assertRaisesRegex(ValueError, "已安装客户端"):
                    backend.launch_game({"target": str(root / "evil"), "out": str(root / "out")})

            # 外部已有游戏在运行时拒绝启动
            with mock.patch.object(backend, "_install_rows", return_value=rows), \
                 mock.patch.object(jobs, "is_running", return_value=False), \
                 mock.patch.object(backend.preflight, "running_games", return_value=["AzurPromilia.exe"]):
                self.assertTrue(backend.launch_status()["running"])
                with self.assertRaisesRegex(ValueError, "正在运行"):
                    backend.launch_game({"target": str(game_dir), "out": str(root / "out")})

            # 有后台任务运行时拒绝启动
            with mock.patch.object(jobs, "is_running", return_value=True):
                with self.assertRaisesRegex(ValueError, "任务正在运行"):
                    backend.launch_game({"target": str(game_dir), "out": str(root / "out")})

    def test_launch_game_jp_reads_yostar_config_params(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jp_dir = root / "AZUPRO_JP"
            jp_dir.mkdir()
            exe = jp_dir / "AzurPromiliaJP.exe"
            exe.write_bytes(b"")
            (jp_dir / "game-launcher-config.json").write_text(
                json.dumps({"name": "AzurPromiliaJP", "params": ["-from", "yostar"]}),
                "utf-8",
            )
            rows = [{"key": "jp", "label": "日服", "game": str(jp_dir),
                     "installed": True, "kind": "yostar"}]

            with mock.patch.object(backend, "_install_rows", return_value=rows), \
                 mock.patch.object(jobs, "is_running", return_value=False), \
                 mock.patch.object(backend.preflight, "running_games", return_value=[]), \
                 mock.patch.object(backend, "_spawn_detached", return_value=(999, None)) as spawn:
                res = backend.launch_game({"target": str(jp_dir), "out": str(root / "out")})
            self.assertEqual(res["args"], ["-from", "yostar"])
            spawn.assert_called_once_with(exe.resolve(), ["-from", "yostar"], jp_dir.resolve())

    def test_stop_game_stops_running_and_ignores_launcher_exe(self):
        # 启动器进程不应被当成运行中的游戏本体
        with mock.patch.object(backend.preflight, "running_games",
                               return_value=["azupro_jp_gamelauncher.exe"]):
            self.assertFalse(backend.launch_status()["running"])
            res = backend.stop_game()
            self.assertEqual(res, {"stopped": [], "running": False})

        # 正常结束运行中的游戏进程
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        backend._LAUNCHED_PROC = fake_proc
        backend._LAUNCHED_NAME = "AzurPromilia.exe"
        with mock.patch.object(backend.preflight, "running_games", return_value=[]), \
             mock.patch.object(backend, "_stop_game_processes", return_value=([], "")) as stopper:
            res = backend.stop_game()
        stopper.assert_called_once()
        self.assertEqual(res["stopped"], ["AzurPromilia.exe"])
        self.assertFalse(res["running"])
        self.assertIsNone(backend._LAUNCHED_PROC)

        # 进程受保护无法结束时应明确报错并带回原因
        backend._LAUNCHED_PROC = fake_proc
        backend._LAUNCHED_NAME = "AzurPromilia.exe"
        with mock.patch.object(backend.preflight, "running_games", return_value=[]), \
             mock.patch.object(backend, "_stop_game_processes",
                               return_value=(["AzurPromilia.exe"], "拒绝访问")):
            with self.assertRaisesRegex(RuntimeError, "拒绝访问"):
                backend.stop_game()

        # 普通权限 taskkill 失败时零等待直接走 UAC 提权
        with mock.patch.object(backend, "_taskkill_force", return_value=(1, "拒绝访问")), \
             mock.patch.object(backend, "_taskkill_elevated", return_value=True) as elev, \
             mock.patch.object(backend, "_remaining_targets", side_effect=[["AzurPromilia.exe"], []]), \
             mock.patch.object(backend.time, "sleep", side_effect=AssertionError("失败后应零等待直接弹 UAC")):
            still, detail = backend._stop_game_processes(["AzurPromilia.exe"], None, "")
        elev.assert_called_once_with(["AzurPromilia.exe"])
        self.assertEqual(still, [])
        self.assertEqual(detail, "")

    def test_running_game_blocks_switch_and_write_jobs_but_allows_readonly(self):
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        backend._LAUNCHED_PROC = fake_proc
        backend._LAUNCHED_NAME = "AzurPromilia.exe"

        # 计算计划、切服与写操作必须被后端拒绝
        with mock.patch.object(backend.preflight, "running_games", return_value=[]):
            for payload in (
                {"action": "plan", "base": "cn", "target": "global"},
                {"action": "switch", "plan_id": "p1"},
                {"action": "channel-switch", "target": "D:/game", "from": "official", "to": "bilibili"},
                {"action": "game-update", "target": "D:/game", "key": "cn", "dry": False},
                {"action": "repair", "target": "D:/game", "key": "cn"},
                {"action": "rollback", "target": "D:/game", "dry": False},
                {"action": "remove", "target": "D:/game", "dry": False},
            ):
                with self.assertRaisesRegex(ValueError, "正在运行"):
                    jobs.start(payload)

        # 只读校验/预览任务判定应返回 False，计算计划/切服返回 True
        self.assertTrue(jobs._is_blocked_while_game_running({"action": "plan", "base": "cn", "target": "global"}))
        self.assertFalse(jobs._is_blocked_while_game_running({"action": "verify", "target": "D:/game"}))
        self.assertFalse(jobs._is_blocked_while_game_running({"action": "game-update", "target": "D:/game", "dry": True}))
        self.assertFalse(jobs._is_blocked_while_game_running({"action": "remove", "target": "D:/game", "dry": True}))
        self.assertTrue(jobs._is_blocked_while_game_running({"action": "switch", "plan_id": "p1"}))
        self.assertTrue(jobs._is_blocked_while_game_running({"action": "channel-switch", "target": "D:/game"}))


class DataDirAndMigrationTest(unittest.TestCase):
    def test_default_data_dir_env_and_localappdata(self):
        with mock.patch.dict(os.environ, {"AZP_DATA_DIR": "D:/CustomAzp"}, clear=False):
            self.assertEqual(paths.default_data_dir(), Path("D:/CustomAzp"))
        env = dict(os.environ)
        env.pop("AZP_DATA_DIR", None)
        env["LOCALAPPDATA"] = "C:/Users/Test/AppData/Local"
        with mock.patch.dict(os.environ, env, clear=True):
            if os.name == "nt":
                self.assertEqual(
                    paths.default_data_dir(),
                    Path("C:/Users/Test/AppData/Local") / paths.APP_DIR_NAME,
                )

    def test_find_legacy_out_checks_azp_markers_and_avoids_same_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "out"
            dest = root / "appdata" / paths.APP_DIR_NAME
            legacy.mkdir()
            with mock.patch.object(paths, "legacy_out_dir", return_value=legacy):
                # 空目录或无关文件不算旧版数据目录
                self.assertIsNone(paths.find_legacy_out(dest))
                (legacy / "unrelated.txt").write_text("hi", "utf-8")
                self.assertIsNone(paths.find_legacy_out(dest))

                # 含有效 azp 标记时识别为旧版目录
                (legacy / "launchers.json").write_text("[]", "utf-8")
                self.assertEqual(paths.find_legacy_out(dest), legacy.resolve())

                # 与目标目录相同时不提示迁移
                self.assertIsNone(paths.find_legacy_out(legacy))

    def test_migrate_legacy_out_moves_skips_existing_and_rewrites_journal_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "out"
            dest = root / "appdata" / paths.APP_DIR_NAME
            (legacy / "backup" / "20261230").mkdir(parents=True)
            (legacy / "journal").mkdir(parents=True)
            (legacy / "cn").mkdir(parents=True)
            (dest / "cn").mkdir(parents=True)

            saved_bak = (legacy / "backup" / "20261230" / "version").resolve()
            saved_bak.write_text('{"version":"100"}', "utf-8")
            (legacy / "launchers.json").write_text('["D:/L"]', "utf-8")
            (legacy / "cn" / "manifest.json").write_text('{"ver":"old"}', "utf-8")
            (dest / "cn" / "manifest.json").write_text('{"ver":"new"}', "utf-8")
            (legacy / "journal" / "20261230-gui.json").write_text(json.dumps({
                "cmd": "gui",
                "target": "D:/game",
                "time": 123,
                "created": [],
                "backups": [{"orig": "D:/game/_index/version", "saved": str(saved_bak)}],
            }), "utf-8")

            res = paths.migrate_legacy_out(legacy, dest)
            self.assertEqual(res["moved"], 3)
            self.assertEqual(res["skipped"], 1)
            self.assertEqual(res["errors"], [])
            # 已存在文件不被覆盖
            self.assertEqual((dest / "cn" / "manifest.json").read_text("utf-8"), '{"ver":"new"}')
            # 迁移后的 launchers.json 与备份存在
            self.assertEqual((dest / "launchers.json").read_text("utf-8"), '["D:/L"]')
            new_bak = (dest / "backup" / "20261230" / "version").resolve()
            self.assertTrue(new_bak.is_file())
            # 账本里的备份路径已重写到新数据目录
            jdata = json.loads((dest / "journal" / "20261230-gui.json").read_text("utf-8"))
            self.assertEqual(Path(jdata["backups"][0]["saved"]).resolve(), new_bak)

    def test_backend_detect_all_reports_legacy_out_and_migrates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "out"
            dest = root / "appdata" / paths.APP_DIR_NAME
            legacy.mkdir()
            (legacy / "launchers.json").write_text("[]", "utf-8")

            with mock.patch.object(paths, "legacy_out_dir", return_value=legacy), \
                 mock.patch.object(backend, "_install_rows", return_value=[]), \
                 mock.patch.object(backend, "find_installers", return_value={}), \
                 mock.patch.object(jobs, "is_running", return_value=False):
                info = backend.detect_all({"out": str(dest)})
                self.assertEqual(Path(info["data_dir"]).resolve(), dest.resolve())
                self.assertEqual(Path(info["legacy_out"]).resolve(), legacy.resolve())

                res = backend.migrate_out({"out": str(dest)})
                self.assertEqual(res["moved"], 1)
                self.assertTrue(res["removed_source"])

                after = backend.detect_all({"out": str(dest)})
                self.assertEqual(after["legacy_out"], "")

    def test_server_send_ignores_client_disconnect(self):
        from azp.ui import server

        handler = server.Handler.__new__(server.Handler)
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        handler.wfile = mock.Mock()
        handler.wfile.write.side_effect = ConnectionAbortedError(10053, "aborted")
        # 客户端提前断开连接时不应抛出异常或刷屏堆栈
        handler._send(200, b'{"ok":true}')
