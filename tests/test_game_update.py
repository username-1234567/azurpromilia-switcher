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

from azp import cli, fetch, game_update, hashes, indexfile, journal, yostar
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
