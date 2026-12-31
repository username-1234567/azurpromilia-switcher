"""针对高价值增强特性的离线单元测试：
- 国服渠道切换（CefView 极速差异同步、自动保鲜、双特征校验与异常态修复）
- 硬链接体检与安全解除（空间预检、原子解绑、源区只读）
- 进程反推安装根、_index/paths 快捷目录、版本变化提醒
- Unity 启动参数校验与本地注册表配置快照
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from azp import cli, detect, hardlinks, journal, paths, profiles
from azp.ui import backend, channels_swap, jobs, server


def _make_cn_client(root: Path, *, cfg: bytes, has_bl: bool, cef: bytes = b"CEF-V1", sdk_tag: bytes = b"SDK") -> None:
    cfg_file = root / "mj_sdk" / "res" / "app_config.dat"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_bytes(cfg)

    sdk = root / "AzurPromilia_Data" / "Plugins" / "mj_sdk"
    cef_dir = sdk / "CefView"
    cef_dir.mkdir(parents=True, exist_ok=True)
    (cef_dir / "libcef.dll").write_bytes(cef)
    (sdk / "union_pcsdk.dll").write_bytes(sdk_tag)
    if has_bl:
        bl = sdk / "BLPlatform64"
        bl.mkdir(parents=True, exist_ok=True)
        (bl / "bl.dll").write_bytes(b"BL-SDK")


class ChannelSwapEnhancedTest(unittest.TestCase):
    def test_incremental_skip_cefview_and_auto_refresh_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "cn_sources"
            bak_dir = base / "backup"

            # 分别构建官服与 B 服原始客户端并提取渠道源
            off_client = base / "off"
            bili_client = base / "bili"
            _make_cn_client(off_client, cfg=b"OFFICIAL-V1", has_bl=False, cef=b"SAME-CEF-BIN", sdk_tag=b"OFF-V1")
            _make_cn_client(bili_client, cfg=b"BILI-V1", has_bl=True, cef=b"SAME-CEF-BIN", sdk_tag=b"BILI-V1")
            channels_swap.extract(off_client, "official", source_dir=src_dir)
            channels_swap.extract(bili_client, "bilibili", source_dir=src_dir)

            # 模拟官方启动器把当前官服更新到了 V2（app_config 与 sdk 变化，CefView 未变）
            (off_client / "mj_sdk" / "res" / "app_config.dat").write_bytes(b"OFFICIAL-V2")
            (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "union_pcsdk.dll").write_bytes(b"OFF-V2")

            cef_path = off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "CefView" / "libcef.dll"
            before_ino = cef_path.stat().st_ino

            details: dict = {}
            with mock.patch("azp.preflight.running_games", return_value=[]):
                channels_swap.switch(
                    off_client, "official", "bilibili",
                    source_dir=src_dir, backup_dir=bak_dir, details=details,
                )

            # CefView 应被跳过（同一 inode 未重写），且官服旧源应已自动保鲜为 V2
            self.assertTrue(details["incremental"])
            self.assertTrue(details["refreshed_source"])
            self.assertEqual(cef_path.stat().st_ino, before_ino)
            self.assertEqual((src_dir / "official" / "app_config.dat").read_bytes(), b"OFFICIAL-V2")
            self.assertEqual((off_client / "mj_sdk" / "res" / "app_config.dat").read_bytes(), b"BILI-V1")
            self.assertTrue((off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "BLPlatform64").is_dir())

    def test_cefview_mismatch_falls_back_to_full_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "cn_sources"
            bak_dir = base / "backup"
            off_client = base / "off"
            bili_client = base / "bili"
            _make_cn_client(off_client, cfg=b"OFF", has_bl=False, cef=b"CEF-OLD-1111")
            _make_cn_client(bili_client, cfg=b"BILI", has_bl=True, cef=b"CEF-NEW-2222")
            channels_swap.extract(off_client, "official", source_dir=src_dir)
            channels_swap.extract(bili_client, "bilibili", source_dir=src_dir)

            details: dict = {}
            with mock.patch("azp.preflight.running_games", return_value=[]):
                channels_swap.switch(
                    off_client, "official", "bilibili",
                    source_dir=src_dir, backup_dir=bak_dir, details=details,
                )
            self.assertFalse(details["incremental"])
            cef_bytes = (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "CefView" / "libcef.dll").read_bytes()
            self.assertEqual(cef_bytes, b"CEF-NEW-2222")

    def test_dual_feature_detects_hybrid_and_allows_repair_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "cn_sources"
            bak_dir = base / "backup"
            off_client = base / "off"
            bili_client = base / "bili"
            _make_cn_client(off_client, cfg=b"OFF-CFG", has_bl=False)
            _make_cn_client(bili_client, cfg=b"BILI-CFG", has_bl=True)
            channels_swap.extract(off_client, "official", source_dir=src_dir)
            channels_swap.extract(bili_client, "bilibili", source_dir=src_dir)

            # 人为构造混合异常态：app_config 为官服，但存在 BLPlatform64
            (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "BLPlatform64").mkdir()
            info = channels_swap.inspect(off_client, source_dir=src_dir)
            self.assertEqual(info["current"], "official")
            self.assertFalse(info["consistent"])
            self.assertIn("BLPlatform64", info["mismatch"])

            # 异常态禁止提取，防止污染源缓存
            with self.assertRaises(channels_swap.ChannelError):
                channels_swap.extract(off_client, "official", source_dir=src_dir)

            # 异常态允许重新切回官服完成修复，且不刷新源缓存
            details: dict = {}
            with mock.patch("azp.preflight.running_games", return_value=[]):
                channels_swap.switch(
                    off_client, "official", "official",
                    source_dir=src_dir, backup_dir=bak_dir, details=details,
                )
            self.assertTrue(details["repaired_mismatch"])
            self.assertFalse(details["refreshed_source"])
            repaired = channels_swap.inspect(off_client, source_dir=src_dir)
            self.assertTrue(repaired["consistent"])
            self.assertFalse(repaired["has_bl_platform"])

    def test_cefview_detects_same_size_change_in_non_libcef_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "cn_sources"
            bak_dir = base / "backup"
            off_client = base / "off"
            bili_client = base / "bili"
            big_cef = b"X" * (4 * 1024 * 1024 + 16)
            _make_cn_client(off_client, cfg=b"OFF", has_bl=False, cef=big_cef)
            _make_cn_client(bili_client, cfg=b"BILI", has_bl=True, cef=big_cef)
            (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "CefView" / "resources.pak").write_bytes(b"OLD")
            (bili_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "CefView" / "resources.pak").write_bytes(b"NEW")
            channels_swap.extract(off_client, "official", source_dir=src_dir)
            channels_swap.extract(bili_client, "bilibili", source_dir=src_dir)

            details: dict = {}
            with mock.patch("azp.preflight.running_games", return_value=[]):
                channels_swap.switch(
                    off_client, "official", "bilibili",
                    source_dir=src_dir, backup_dir=bak_dir, details=details,
                )
            self.assertFalse(details["incremental"])
            res_bytes = (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "CefView" / "resources.pak").read_bytes()
            self.assertEqual(res_bytes, b"NEW")

    def test_failed_switch_rolls_back_and_never_pollutes_cached_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "cn_sources"
            bak_dir = base / "backup"
            off_client = base / "off"
            bili_client = base / "bili"
            _make_cn_client(off_client, cfg=b"OFF", has_bl=False, sdk_tag=b"OFF-DLL")
            _make_cn_client(bili_client, cfg=b"BILI", has_bl=True, sdk_tag=b"BILI-DLL")
            channels_swap.extract(off_client, "official", source_dir=src_dir)
            channels_swap.extract(bili_client, "bilibili", source_dir=src_dir)

            real_copy2 = shutil.copy2

            def fail_on_dll(src, dst, *args, **kwargs):
                if Path(src).name == "union_pcsdk.dll" and str(off_client) in str(dst):
                    raise OSError("disk full")
                return real_copy2(src, dst, *args, **kwargs)

            with mock.patch("azp.preflight.running_games", return_value=[]), \
                 mock.patch("shutil.copy2", side_effect=fail_on_dll):
                with self.assertRaises(OSError):
                    channels_swap.switch(
                        off_client, "official", "bilibili",
                        source_dir=src_dir, backup_dir=bak_dir,
                    )

            # 模拟残缺目录（例如回滚亦未完成留下缺少核心 DLL 的 B 服目录）
            (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "union_pcsdk.dll").unlink(missing_ok=True)
            (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "BLPlatform64").mkdir(exist_ok=True)
            (off_client / "mj_sdk" / "res" / "app_config.dat").write_bytes(b"BILI")

            # 切回官服时绝不能把缺少核心 DLL 的残缺 B 服 SDK 覆盖进已有的完好 B 服源
            details: dict = {}
            with mock.patch("azp.preflight.running_games", return_value=[]):
                channels_swap.switch(
                    off_client, "bilibili", "official",
                    source_dir=src_dir, backup_dir=bak_dir, details=details,
                )
            self.assertFalse(details["refreshed_source"])
            self.assertTrue((src_dir / "bilibili" / "Plugins_mj_sdk" / "union_pcsdk.dll").is_file())

    def test_interrupted_backup_rollback_and_restore_preserve_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "cn_sources"
            bak_dir = base / "backup"
            off_client = base / "off"
            bili_client = base / "bili"
            _make_cn_client(off_client, cfg=b"OFF", has_bl=False, sdk_tag=b"OFF-DLL")
            _make_cn_client(bili_client, cfg=b"BILI", has_bl=True, sdk_tag=b"BILI-DLL")
            (off_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "helper.dll").write_bytes(b"OFF-HELPER")
            (bili_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk" / "helper.dll").write_bytes(b"BILI-HELPER")
            channels_swap.extract(off_client, "official", source_dir=src_dir)
            channels_swap.extract(bili_client, "bilibili", source_dir=src_dir)

            # 1) 构造中断后的残缺 B 服客户端（带中断标记、缺 helper.dll），同渠道修复拷贝 helper.dll 失败
            bili_sdk = bili_client / "AzurPromilia_Data" / "Plugins" / "mj_sdk"
            (bili_sdk / "helper.dll").unlink()
            (bili_sdk / channels_swap._SWITCH_MARKER).write_text("interrupted", encoding="utf-8")

            real_copy2 = shutil.copy2

            def fail_helper_copy(src, dst, *args, **kwargs):
                if Path(src).name == "helper.dll" and str(bili_client) in str(dst):
                    raise OSError("copy failed")
                return real_copy2(src, dst, *args, **kwargs)

            with mock.patch("azp.preflight.running_games", return_value=[]), \
                 mock.patch("shutil.copy2", side_effect=fail_helper_copy):
                with self.assertRaises(OSError):
                    channels_swap.switch(
                        bili_client, "bilibili", "bilibili",
                        source_dir=src_dir, backup_dir=bak_dir,
                    )

            # 回滚残缺备份后必须保留中断标记，确保后续切官服不会把残缺 B 服刷进完好缓存源
            self.assertFalse(channels_swap.inspect(bili_client, source_dir=src_dir)["consistent"])
            details: dict = {}
            with mock.patch("azp.preflight.running_games", return_value=[]):
                channels_swap.switch(
                    bili_client, "bilibili", "official",
                    source_dir=src_dir, backup_dir=bak_dir, details=details,
                )
            self.assertFalse(details["refreshed_source"])
            self.assertTrue((src_dir / "bilibili" / "Plugins_mj_sdk" / "helper.dll").is_file())

            # 2) restore 恢复带中断标记的备份时，完成后仍须保留中断标记
            marked_bak = base / "marked_backup"
            (marked_bak / "Plugins_mj_sdk").mkdir(parents=True)
            (marked_bak / "app_config.dat").write_bytes(b"BILI")
            (marked_bak / "Plugins_mj_sdk" / "union_pcsdk.dll").write_bytes(b"BILI-DLL")
            (marked_bak / "Plugins_mj_sdk" / "BLPlatform64").mkdir()
            (marked_bak / "Plugins_mj_sdk" / channels_swap._SWITCH_MARKER).write_text("interrupted", encoding="utf-8")
            channels_swap.restore(marked_bak, bili_client)
            self.assertFalse(channels_swap.inspect(bili_client, source_dir=src_dir)["consistent"])

            # 3) restore 恢复完好无标记备份时若中途拷贝失败，必须留下中断标记
            good_bak = base / "good_backup"
            shutil.copytree(src_dir / "official" / "Plugins_mj_sdk", good_bak / "Plugins_mj_sdk")
            shutil.copy2(src_dir / "official" / "app_config.dat", good_bak / "app_config.dat")

            with mock.patch("shutil.copy2", side_effect=fail_helper_copy):
                with self.assertRaises(OSError):
                    channels_swap.restore(good_bak, bili_client)
            self.assertTrue((bili_sdk / channels_swap._SWITCH_MARKER).is_file())
            self.assertFalse(channels_swap.inspect(bili_client, source_dir=src_dir)["consistent"])

            # 4) 完整 restore 无标记备份后应清除中断标记
            channels_swap.restore(good_bak, bili_client)
            self.assertFalse((bili_sdk / channels_swap._SWITCH_MARKER).exists())
            self.assertTrue(channels_swap.inspect(bili_client, source_dir=src_dir)["consistent"])


class HardlinksAuditAndDetachTest(unittest.TestCase):
    def test_audit_and_detach_preserve_source_and_check_space(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "CN"
            tgt = root / "GLOBAL"
            (src / "data").mkdir(parents=True)
            (tgt / "data").mkdir(parents=True)

            shared_src = src / "data" / "shared.pak"
            shared_src.write_bytes(b"A" * 4096)
            shared_tgt = tgt / "data" / "shared.pak"
            os.link(shared_src, shared_tgt)

            own_src = src / "data" / "cn_only.bin"
            own_src.write_bytes(b"B" * 1024)
            own_tgt = tgt / "data" / "gl_only.bin"
            own_tgt.write_bytes(b"C" * 2048)

            # 体检统计
            res = hardlinks.audit([src, tgt])
            self.assertEqual(res.total_files, 4)
            self.assertEqual(res.linked_files, 2)
            self.assertEqual(res.logical_bytes, 4096 * 2 + 1024 + 2048)
            self.assertEqual(res.physical_bytes, 4096 + 1024 + 2048)
            self.assertEqual(res.saved_bytes, 4096)

            # 预览解除硬链接不改动文件
            preview = hardlinks.detach(tgt, dry=True)
            self.assertEqual(preview.linked_files, 1)
            self.assertEqual(preview.need_bytes, 4096)
            self.assertTrue(preview.enough_space)
            self.assertEqual(shared_tgt.stat().st_nlink, 2)

            # 空间不足时拒绝正式解除
            fake_usage = shutil._ntuple_diskusage(10000, 9000, 1000)
            with mock.patch("shutil.disk_usage", return_value=fake_usage), \
                 mock.patch("azp.preflight.running_games", return_value=[]):
                with self.assertRaisesRegex(RuntimeError, "剩余空间不足"):
                    hardlinks.detach(tgt, dry=False)
            self.assertEqual(shared_tgt.stat().st_nlink, 2)

            # 正式解除硬链接：目标独立化、内容一致、源区 inode 不变
            src_ino = shared_src.stat().st_ino
            with mock.patch("azp.preflight.running_games", return_value=[]):
                done = hardlinks.detach(tgt, dry=False)
            self.assertEqual(done.detached_files, 1)
            self.assertEqual(done.detached_bytes, 4096)
            self.assertEqual(done.failed, [])
            self.assertEqual(shared_src.stat().st_ino, src_ino)
            self.assertEqual(shared_src.stat().st_nlink, 1)
            self.assertEqual(shared_tgt.stat().st_nlink, 1)
            self.assertNotEqual(shared_src.stat().st_ino, shared_tgt.stat().st_ino)
            self.assertEqual(shared_tgt.read_bytes(), b"A" * 4096)

    def test_cli_audit_and_detach_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "A"
            b = root / "B"
            a.mkdir()
            b.mkdir()
            (a / "f.bin").write_bytes(b"12345")
            os.link(a / "f.bin", b / "f.bin")

            self.assertEqual(cli.main(["audit", "--dir", str(a), "--dir", str(b)]), 0)
            self.assertEqual(cli.main(["detach", "--target", str(b), "--dry-run"]), 0)
            with mock.patch("azp.preflight.running_games", return_value=[]):
                self.assertEqual(cli.main(["detach", "--target", str(b), "--yes"]), 0)
            self.assertEqual((b / "f.bin").stat().st_nlink, 1)

    def test_jobs_audit_and_detach(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "A"
            b = root / "B"
            a.mkdir()
            b.mkdir()
            (a / "x.pak").write_bytes(b"0" * 512)
            os.link(a / "x.pak", b / "x.pak")

            job = jobs.Job()
            jobs._run(job, {"action": "audit", "targets": [str(a), str(b)], "out": str(root / "out")})
            snap = job.snapshot()
            self.assertEqual(snap["status"], "done", snap["error"])
            self.assertEqual(snap["result"]["audit"]["saved_bytes"], 512)

            job2 = jobs.Job()
            with mock.patch("azp.preflight.running_games", return_value=[]):
                jobs._run(job2, {"action": "detach", "target": str(b), "dry": False, "out": str(root / "out")})
            snap2 = job2.snapshot()
            self.assertEqual(snap2["status"], "done", snap2["error"])
            self.assertEqual(snap2["result"]["detach"]["detached_files"], 1)

    def test_audit_overlapping_roots_and_detach_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = root / "Parent"
            child = parent / "Child"
            child.mkdir(parents=True)
            f = child / "data.bin"
            f.write_bytes(b"1234")

            # 父子目录同时传入不应虚增节省空间，且与顺序无关
            res_pc = hardlinks.audit([parent, child])
            res_cp = hardlinks.audit([child, parent])
            self.assertEqual(res_pc.saved_bytes, 0)
            self.assertEqual(res_cp.saved_bytes, 0)
            self.assertEqual(res_pc.logical_bytes, 4)
            self.assertEqual(res_cp.logical_bytes, 4)

            # 扫描阶段已取消应返回 cancelled=True
            ev = threading.Event()
            ev.set()
            cancelled_res = hardlinks.detach(parent, dry=True, cancel_event=ev)
            self.assertTrue(cancelled_res.cancelled)

            # 只读共享硬链接解绑后应保留源 inode 的只读属性
            src_dir = root / "SRC"
            tgt_dir = root / "TGT"
            src_dir.mkdir()
            tgt_dir.mkdir()
            sfile = src_dir / "ro.pak"
            tfile = tgt_dir / "ro.pak"
            sfile.write_bytes(b"READONLY")
            os.link(sfile, tfile)
            sfile.chmod(0o444)
            try:
                with mock.patch("azp.preflight.running_games", return_value=[]):
                    done = hardlinks.detach(tgt_dir, dry=False)
                self.assertEqual(done.detached_files, 1)
                self.assertEqual(done.failed, [])
                self.assertEqual(sfile.stat().st_nlink, 1)
                self.assertEqual(tfile.stat().st_nlink, 1)
                self.assertFalse(bool(sfile.stat().st_mode & stat.S_IWUSR))
            finally:
                for p in (sfile, tfile):
                    if p.exists():
                        p.chmod(0o666)

            # 发现阶段 stat 报错必须记入 failed，不能静默报告成功
            t2 = tgt_dir / "a.bin"
            t2.write_bytes(b"abc")
            real_stat = Path.stat

            def deny_stat(self_p, *args, **kwargs):
                if self_p.name == "a.bin":
                    raise PermissionError("access denied")
                return real_stat(self_p, *args, **kwargs)

            with mock.patch.object(Path, "stat", deny_stat):
                bad_preview = hardlinks.detach(tgt_dir, dry=True)
            self.assertEqual(len(bad_preview.failed), 1)
            self.assertEqual(bad_preview.failed[0][0], "a.bin")

    def test_cli_detach_handles_runtime_refusals_and_readonly_restore_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "A"
            b = root / "B"
            a.mkdir()
            b.mkdir()
            sa = a / "ro.bin"
            sb = b / "ro.bin"
            sa.write_bytes(b"DATA" * 128)
            os.link(sa, sb)

            # 游戏运行时 cli detach 不应抛出未捕获异常，应返回非零退出码
            with mock.patch("azp.preflight.running_games", return_value=["AzurPromilia.exe"]):
                self.assertNotEqual(cli.main(["detach", "--target", str(b), "--yes"]), 0)
            self.assertEqual(sb.stat().st_nlink, 2)

            # 预览后磁盘可用空间骤降时，同样返回非零退出码
            usage_seq = [
                shutil._ntuple_diskusage(10_000, 1_000, 9_000),
                shutil._ntuple_diskusage(10_000, 9_990, 10),
            ]
            with mock.patch("shutil.disk_usage", side_effect=usage_seq), \
                 mock.patch("azp.preflight.running_games", return_value=[]):
                self.assertNotEqual(cli.main(["detach", "--target", str(b), "--yes"]), 0)
            self.assertEqual(sb.stat().st_nlink, 2)

            # 只读替换失败时，目标路径必须保持存在且原只读属性恢复
            sa.chmod(0o444)
            try:
                real_replace = os.replace

                def fail_replace(src_p, dst_p):
                    raise PermissionError("replace denied")

                with mock.patch("os.replace", side_effect=fail_replace), \
                     mock.patch("azp.preflight.running_games", return_value=[]):
                    res_fail = hardlinks.detach(b, dry=False)
                self.assertEqual(res_fail.detached_files, 0)
                self.assertEqual(len(res_fail.failed), 1)
                self.assertTrue(sb.is_file())
                self.assertEqual(sb.read_bytes(), b"DATA" * 128)
                self.assertFalse(bool(sa.stat().st_mode & stat.S_IWUSR))
                self.assertEqual(list(b.glob("*.azporig.*")), [])

                # 若恢复只读属性的系统调用返回失败，必须上报到 failed 而非当作成功
                if os.name == "nt":
                    import ctypes
                    real_set = ctypes.windll.kernel32.SetFileInformationByHandle
                    call_count = {"n": 0}

                    def fail_restore_set(*args, **kwargs):
                        call_count["n"] += 1
                        if call_count["n"] >= 2:
                            return 0
                        return real_set(*args, **kwargs)

                    with mock.patch.object(ctypes.windll.kernel32, "SetFileInformationByHandle", side_effect=fail_restore_set), \
                         mock.patch("azp.preflight.running_games", return_value=[]):
                        res_attr = hardlinks.detach(b, dry=False)
                    self.assertEqual(res_attr.detached_files, 0)
                    self.assertEqual(len(res_attr.failed), 1)
            finally:
                for p in (sa, sb):
                    if p.exists():
                        p.chmod(0o666)


class MigrationAndBackendSafetyTest(unittest.TestCase):
    def test_migration_preserves_unmoved_backup_ref_and_reports_rewrite_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "legacy"
            dest = root / "dest"
            (legacy / "journal").mkdir(parents=True)
            (legacy / "backup" / "2026").mkdir(parents=True)
            (dest / "backup" / "2026").mkdir(parents=True)

            old_bak = legacy / "backup" / "2026" / "idx"
            old_bak.write_bytes(b"original")
            colliding = dest / "backup" / "2026" / "idx"
            colliding.write_bytes(b"unrelated")

            jfile = legacy / "journal" / "j1.json"
            jfile.write_text(json.dumps({
                "cmd": "gui",
                "target": str(root / "game"),
                "backups": [{"target": str(root / "game" / "idx"), "saved": str(old_bak)}],
            }), encoding="utf-8")

            res = paths.migrate_legacy_out(legacy, dest)
            self.assertEqual(res["errors"], [])
            self.assertEqual(res["skipped"], 1)
            migrated_j = json.loads((dest / "journal" / "j1.json").read_text("utf-8"))
            # 冲突未搬迁的备份不能被改写成指向无关文件
            self.assertEqual(Path(migrated_j["backups"][0]["saved"]).resolve(), old_bak.resolve())

            # 模拟账本写回 os.replace 失败：必须记录错误、保留旧目录并回滚账本位置以便重试
            legacy2 = root / "legacy2"
            dest2 = root / "dest2"
            (legacy2 / "journal").mkdir(parents=True)
            (legacy2 / "backup" / "2026").mkdir(parents=True)
            b2 = legacy2 / "backup" / "2026" / "idx"
            b2.write_bytes(b"orig2")
            j2 = legacy2 / "journal" / "j2.json"
            j2.write_text(json.dumps({
                "cmd": "gui",
                "target": str(root / "game"),
                "backups": [{"target": str(root / "game" / "idx"), "saved": str(b2)}],
            }), encoding="utf-8")

            with mock.patch("os.replace", side_effect=PermissionError("locked")):
                res2 = paths.migrate_legacy_out(legacy2, dest2)
            self.assertTrue(res2["errors"])
            self.assertFalse(res2["removed_source"])
            self.assertTrue(j2.is_file())
            self.assertTrue(b2.is_file())

    def test_migration_retry_and_journal_collision_preserve_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 场景 1：首次迁移时账本被锁定失败，解除锁定后重试，迁移后账本仍可正常回滚备份
            legacy = root / "legacy_retry"
            dest = root / "dest_retry"
            game = root / "game1"
            game.mkdir()
            target_file = game / "idx"
            target_file.write_bytes(b"new_content")

            (legacy / "journal").mkdir(parents=True)
            (legacy / "backup" / "2026").mkdir(parents=True)
            old_bak = legacy / "backup" / "2026" / "idx"
            old_bak.write_bytes(b"old_content")
            jfile = legacy / "journal" / "j_retry.json"
            jfile.write_text(json.dumps({
                "cmd": "gui",
                "time": time.time(),
                "target": str(game),
                "created": [],
                "backups": [{"orig": str(target_file), "saved": str(old_bak)}],
            }), encoding="utf-8")

            real_move = shutil.move

            def fail_journal_move(src_p, dst_p, *args, **kwargs):
                if Path(src_p).name == "j_retry.json":
                    raise PermissionError("journal locked")
                return real_move(src_p, dst_p, *args, **kwargs)

            with mock.patch("shutil.move", side_effect=fail_journal_move):
                res1 = paths.migrate_legacy_out(legacy, dest)
            self.assertTrue(res1["errors"])
            self.assertTrue(jfile.is_file())
            self.assertTrue(old_bak.is_file())

            res2 = paths.migrate_legacy_out(legacy, dest)
            self.assertEqual(res2["errors"], [])
            self.assertTrue(res2["removed_source"])
            removed, restored, skipped, _ = journal.rollback(dest / "journal" / "j_retry.json", dry=False)
            self.assertEqual((removed, restored, skipped), (0, 1, 0))
            self.assertEqual(target_file.read_bytes(), b"old_content")

            # 场景 2：目标已存在同名账本时，旧账本与其关联备份一起保留在旧目录，回滚仍可用
            legacy_c = root / "legacy_col"
            dest_c = root / "dest_col"
            game2 = root / "game2"
            game2.mkdir()
            target_file2 = game2 / "idx2"
            target_file2.write_bytes(b"new2")

            (legacy_c / "journal").mkdir(parents=True)
            (dest_c / "journal").mkdir(parents=True)
            (legacy_c / "backup" / "2026").mkdir(parents=True)
            old_bak2 = legacy_c / "backup" / "2026" / "idx2"
            old_bak2.write_bytes(b"old2")
            j_legacy = legacy_c / "journal" / "same.json"
            j_legacy.write_text(json.dumps({
                "cmd": "gui",
                "time": time.time(),
                "target": str(game2),
                "created": [],
                "backups": [{"orig": str(target_file2), "saved": str(old_bak2)}],
            }), encoding="utf-8")
            (dest_c / "journal" / "same.json").write_text('{"cmd":"gui","target":"x","created":[],"backups":[]}', encoding="utf-8")

            res_c = paths.migrate_legacy_out(legacy_c, dest_c)
            self.assertEqual(res_c["errors"], [])
            self.assertTrue(j_legacy.is_file())
            self.assertTrue(old_bak2.is_file())
            removed2, restored2, skipped2, _ = journal.rollback(j_legacy, dry=False)
            self.assertEqual((removed2, restored2, skipped2), (0, 1, 0))
            self.assertEqual(target_file2.read_bytes(), b"old2")

    def test_profile_apply_acquires_launch_lock(self):
        self.assertTrue(backend._LAUNCH_LOCK.acquire(blocking=False))
        try:
            with mock.patch.object(profiles, "apply_profile") as apply_mock:
                with self.assertRaisesRegex(ValueError, "正在启动游戏"):
                    backend.profile_apply({"region": "cn", "name": "a"})
                apply_mock.assert_not_called()
        finally:
            backend._LAUNCH_LOCK.release()

        # 异常退出时也必须释放锁
        with mock.patch.object(jobs, "is_running", return_value=False), \
             mock.patch.object(backend, "_active_game_names", return_value=[]), \
             mock.patch.object(profiles, "apply_profile", side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                backend.profile_apply({"region": "cn", "name": "a"})
        self.assertTrue(backend._LAUNCH_LOCK.acquire(blocking=False))
        backend._LAUNCH_LOCK.release()

    def test_running_game_exes_ignores_installers_and_migration_blocks_jobs(self):
        with mock.patch.object(backend, "_install_rows", return_value=[]), \
             mock.patch.object(backend.preflight, "running_games", return_value=[
                 "AzurPromilia_setup.exe",
                 "AzurPromilia_manjuu_installer_1.0.exe",
                 "azupro_jp_gamelauncher.exe",
                 "AzurPromilia.exe",
             ]):
            self.assertEqual(backend._running_game_exes(), ["AzurPromilia.exe"])

        with jobs.migration_guard():
            with self.assertRaisesRegex(ValueError, "迁移"):
                jobs.start({"action": "audit"})


class DetectQuickDirsVersionAndLaunchOptsTest(unittest.TestCase):
    def test_root_from_process_exe(self):
        self.assertEqual(
            detect._root_from_process_exe(Path("D:/Games/AzurPromilia/1.0.5/launcher.exe")),
            Path("D:/Games/AzurPromilia"),
        )
        self.assertEqual(
            detect._root_from_process_exe(Path("D:/Games/AzurPromilia/AzurPromilia_Game/AzurPromilia.exe")),
            Path("D:/Games/AzurPromilia"),
        )
        self.assertEqual(
            detect._root_from_process_exe(Path("E:/Yostar/AZUPRO_JP_Gamelauncher/AZUPRO_JP_Gamelauncher.exe")),
            Path("E:/Yostar"),
        )
        self.assertIsNone(detect._root_from_process_exe(Path("C:/Windows/System32/notepad.exe")))

    def test_quick_dirs_and_version_change_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "AzurPromilia_Game"
            (game / "_index").mkdir(parents=True)
            shots = root / "Shots"
            shots.mkdir()
            (game / "_index" / "paths").write_text(json.dumps({
                "screenshot": [{"path": str(shots)}],
                "gameLog": [{"path": "{game}/Logs"}],
            }), encoding="utf-8")
            (game / "_index" / "version").write_text(json.dumps({"version": "1.0.1"}), encoding="utf-8")

            qdirs = backend._quick_dirs_for(game)
            ids = {d["id"]: d for d in qdirs}
            self.assertIn("game", ids)
            self.assertIn("screenshot", ids)
            self.assertTrue(ids["screenshot"]["exists"])
            self.assertIn("gameLog", ids)
            self.assertEqual(Path(ids["gameLog"]["path"]), game / "Logs")
            self.assertEqual(backend._read_local_version(game, "manjuu"), "1.0.1")

            out = root / "data"
            rows = [{"key": "cn", "label": "国服", "game": str(game), "installed": True, "local_version": "1.0.1"}]
            self.assertEqual(backend._check_version_changes(rows, out), [])

            rows[0]["local_version"] = "1.0.2"
            changes = backend._check_version_changes(rows, out)
            self.assertEqual(len(changes), 1)
            self.assertEqual(changes[0]["from"], "1.0.1")
            self.assertEqual(changes[0]["to"], "1.0.2")

            # 再次检测同版本不重复提示
            self.assertEqual(backend._check_version_changes(rows, out), [])

    def test_parse_launch_options(self):
        self.assertEqual(backend.parse_launch_options(None), [])
        args = backend.parse_launch_options({
            "popupwindow": True,
            "custom_resolution": True,
            "width": 2560,
            "height": 1440,
            "extra_args": '-screen-fullscreen 0 -monitor "1"',
        })
        self.assertEqual(
            args,
            ["-popupwindow", "-screen-width", "2560", "-screen-height", "1440",
             "-screen-fullscreen", "0", "-monitor", "1"],
        )
        with self.assertRaisesRegex(ValueError, "分辨率"):
            backend.parse_launch_options({"custom_resolution": True, "width": 100, "height": 1080})
        with self.assertRaisesRegex(ValueError, "换行"):
            backend.parse_launch_options({"extra_args": "-a\n-b"})


class ProfilesTest(unittest.TestCase):
    def test_name_validation_and_crud_mocked_reg(self):
        self.assertEqual(profiles.normalize_region("bili"), "cn")
        self.assertEqual(profiles.normalize_name("大号_01"), "大号_01")
        with self.assertRaises(ValueError):
            profiles.normalize_name("_before_apply")
        with self.assertRaises(ValueError):
            profiles.normalize_name("../evil")

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "profiles"

            def fake_run(cmd, **kwargs):
                if cmd[1] == "query":
                    return mock.Mock(returncode=0, stdout="", stderr="")
                if cmd[1] == "export":
                    Path(cmd[3]).write_text("Windows Registry Editor Version 5.00\n", encoding="utf-8")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch("azp.profiles._require_windows"), \
                 mock.patch("subprocess.run", side_effect=fake_run) as run_mock, \
                 mock.patch("azp.preflight.running_games", return_value=[]):
                saved = profiles.save_profile("cn", "account_1", pdir)
                self.assertTrue(saved.is_file())
                listed = profiles.list_profiles("cn", pdir)
                self.assertEqual([x["name"] for x in listed], ["account_1"])

                profiles.apply_profile("cn", "account_1", pdir)
                # 应依次执行 query -> export(备份) -> delete(清旧键) -> import(导入)
                ops = [c.args[0][1] for c in run_mock.call_args_list[-4:]]
                self.assertEqual(ops, ["query", "export", "delete", "import"])
                # 自动备份文件存在，但 list_profiles 不展示内部备份
                self.assertTrue((pdir / "cn" / "_before_apply.reg").is_file())
                self.assertEqual([x["name"] for x in profiles.list_profiles("cn", pdir)], ["account_1"])

                # 备份失败时必须在 delete/import 前中止
                def fail_backup(cmd, **kwargs):
                    if cmd[1] == "query":
                        return mock.Mock(returncode=0, stdout="", stderr="")
                    if cmd[1] == "export":
                        return mock.Mock(returncode=1, stdout="", stderr="disk full")
                    raise AssertionError(f"备份失败后不应执行 {cmd}")

                with mock.patch("subprocess.run", side_effect=fail_backup):
                    with self.assertRaisesRegex(RuntimeError, "备份当前注册表配置失败"):
                        profiles.apply_profile("cn", "account_1", pdir)

                # 导入失败时应从 _before_apply.reg 自动还原
                called_ops: list[tuple[str, str]] = []

                def fail_import_then_recover(cmd, **kwargs):
                    called_ops.append((cmd[1], cmd[2] if len(cmd) > 2 else ""))
                    if cmd[1] == "export":
                        Path(cmd[3]).write_text("Windows Registry Editor Version 5.00\n", encoding="utf-8")
                    if cmd[1] == "import" and cmd[2].endswith("account_1.reg"):
                        return mock.Mock(returncode=1, stdout="", stderr="bad reg")
                    return mock.Mock(returncode=0, stdout="", stderr="")

                with mock.patch("subprocess.run", side_effect=fail_import_then_recover):
                    with self.assertRaisesRegex(RuntimeError, "已自动还原"):
                        profiles.apply_profile("cn", "account_1", pdir)
                self.assertTrue(any(op == "import" and arg.endswith("_before_apply.reg") for op, arg in called_ops))

                # 初始 delete 超时也必须进入自动还原流程
                del_calls = {"n": 0}
                rec_ops: list[tuple[str, str]] = []

                def timeout_initial_delete(cmd, **kwargs):
                    rec_ops.append((cmd[1], cmd[2] if len(cmd) > 2 else ""))
                    if cmd[1] == "export":
                        Path(cmd[3]).write_text("Windows Registry Editor Version 5.00\n", encoding="utf-8")
                    if cmd[1] == "delete":
                        del_calls["n"] += 1
                        if del_calls["n"] == 1:
                            raise subprocess.TimeoutExpired(cmd, 15)
                    return mock.Mock(returncode=0, stdout="", stderr="")

                with mock.patch("subprocess.run", side_effect=timeout_initial_delete):
                    with self.assertRaisesRegex(RuntimeError, "已自动还原"):
                        profiles.apply_profile("cn", "account_1", pdir)
                self.assertTrue(any(op == "import" and arg.endswith("_before_apply.reg") for op, arg in rec_ops))

                # 回滚清理 delete 失败时，不得声称已自动还原，且应保留独立备份路径
                del_calls2 = {"n": 0}

                def fail_rollback_delete(cmd, **kwargs):
                    if cmd[1] == "export":
                        Path(cmd[3]).write_text("Windows Registry Editor Version 5.00\n", encoding="utf-8")
                    if cmd[1] == "delete":
                        del_calls2["n"] += 1
                        if del_calls2["n"] == 2:
                            return mock.Mock(returncode=1, stdout="", stderr="access denied")
                    if cmd[1] == "import" and cmd[2].endswith("account_1.reg"):
                        return mock.Mock(returncode=1, stdout="", stderr="bad reg")
                    return mock.Mock(returncode=0, stdout="", stderr="")

                with mock.patch("subprocess.run", side_effect=fail_rollback_delete):
                    with self.assertRaises(RuntimeError) as ctx:
                        profiles.apply_profile("cn", "account_1", pdir)
                msg = str(ctx.exception)
                self.assertIn("未能完整自动还原", msg)
                self.assertNotIn("已自动还原", msg)
                self.assertTrue(list((pdir / "cn").glob("_before_apply_failed_*.reg")))

                profiles.delete_profile("cn", "account_1", pdir)
                self.assertEqual(profiles.list_profiles("cn", pdir), [])

            # 游戏运行时禁止应用快照
            with mock.patch("azp.preflight.running_games", return_value=["AzurPromilia.exe"]):
                with self.assertRaisesRegex(RuntimeError, "正在运行"):
                    profiles.apply_profile("cn", "account_1", pdir)


class ServerI18nTest(unittest.TestCase):
    def test_normalize_and_detect_lang(self):
        self.assertEqual(server._normalize_lang_tag("ja-JP"), "ja")
        self.assertEqual(server._normalize_lang_tag("zh_TW"), "zh-TW")
        self.assertEqual(server._normalize_lang_tag("zh-Hant-HK"), "zh-TW")
        self.assertEqual(server._normalize_lang_tag("zh-CN"), "zh-CN")
        self.assertEqual(server._normalize_lang_tag("en-US"), "")

        self.assertEqual(server.detect_request_lang("en-US,en;q=0.9,ja;q=0.8"), "ja")
        self.assertEqual(server.detect_request_lang("zh-HK,zh;q=0.9"), "zh-TW")

        with mock.patch.object(server, "detect_os_lang", return_value="zh-TW"):
            self.assertEqual(server.detect_request_lang("en-US,en;q=0.9"), "zh-TW")


if __name__ == "__main__":
    unittest.main()
