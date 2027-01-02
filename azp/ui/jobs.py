"""后台执行任务：建链接、下载、写索引、校验修复。

界面只负责启动任务和轮询快照；所有文件操作都走 CLI 同款的底层模块，
因此命令行与图形界面的行为一致。
"""

from __future__ import annotations

import contextlib
import io
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

from .. import fetch, game_update, hardlinks, indexfile, journal, lan, link, manifest as manifest_mod, network, paths, preflight, remove, repair, update, yostar
from . import backend, channels_swap, plans

MAX_RETAINED_JOBS = 20


class _LogWriter(io.TextIOBase):
    """把底层模块的 print 收进任务日志，界面里能直接看到。"""

    def __init__(self, job: "Job"):
        self.job = job

    def write(self, text: str) -> int:
        line = text.rstrip()
        if line:
            self.job.log(line)
        return len(text)


class _JobStdoutProxy(io.TextIOBase):
    """线程感知的 stdout 代理：隔离 HTTP/更新线程输出，避免串入后台任务日志。"""

    def __init__(self, original, job: "Job"):
        self._original = original
        self._writer = _LogWriter(job)

    def write(self, text: str) -> int:
        cur = threading.current_thread()
        if getattr(cur, "_azp_http", False) or cur.name in ("azp-update-check", "azp-self-update", "azp-update-cleanup"):
            return self._original.write(text)
        return self._writer.write(text)

    def flush(self) -> None:
        cur = threading.current_thread()
        if getattr(cur, "_azp_http", False) or cur.name in ("azp-update-check", "azp-self-update", "azp-update-cleanup"):
            try:
                self._original.flush()
            except Exception:  # noqa: BLE001
                pass


_STDOUT_LOCK = threading.Lock()


@contextlib.contextmanager
def _capture_job_stdout(job: "Job"):
    with _STDOUT_LOCK:
        prev = sys.stdout
        proxy = _JobStdoutProxy(prev, job)
        sys.stdout = proxy
    try:
        yield
    finally:
        with _STDOUT_LOCK:
            if sys.stdout is proxy:
                sys.stdout = prev


_CANCELLABLE_ACTIONS = {
    "switch", "game-update", "repair", "verify", "audit", "dedupe", "detach", "manifests", "lan-receive",
    "channel-fetch", "channel-switch",
}

_PHASE_KEYS = {
    "准备": "prepare",
    "获取清单": "fetch_manifest",
    "获取最新清单": "fetch_manifest",
    "环境检查": "preflight",
    "清空目标目录": "clean_target",
    "建立硬链接": "link",
    "下载差异": "download",
    "写入索引": "write_index",
    "校验与修复": "verify_repair",
    "核对本地文件": "scan_local",
    "比对同卷共享": "compare_share",
    "更新硬链接": "update_link",
    "下载更新": "download_update",
    "清理废弃包": "clean_obsolete",
    "更新启动器索引": "update_index",
    "校验目录": "verify",
    "按清单修复": "repair",
    "重建硬链接": "repair_link",
    "下载修复": "repair_download",
    "重抓清单": "manifests",
    "回滚账本": "rollback",
    "预览删除": "remove_preview",
    "移入回收站": "remove",
    "清理失效账本": "journal_clean",
    "清理账本": "journal_clean",
    "硬链接体检": "audit",
    "读取启动器清单": "dedupe_manifest",
    "扫描清单文件": "dedupe_scan",
    "校验文件内容": "dedupe_hash",
    "预览多端去重": "dedupe_preview",
    "硬链接去重": "dedupe",
    "预览解除硬链接": "detach_scan",
    "解除硬链接": "detach",
    "连接局域网发送端": "lan_connect",
    "核对本地可复用文件": "lan_scan",
    "局域网接收": "lan_receive",
    "提取渠道源": "channel_extract",
    "拉取渠道源": "channel_fetch",
    "切换渠道": "channel_switch",
    "还原渠道备份": "channel_restore",
    "完成": "done",
    "已取消": "cancelled",
    "失败": "error",
}


class Job:
    def __init__(self, kind: str = "", action: str = "") -> None:
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.action = action
        self.status = "running"
        self.phase = "准备"
        self.phase_key = "prepare"
        self.phase_args: dict = {}
        self.message = ""
        self.done_files = 0
        self.total_files = 0
        self.done_bytes = 0
        self.total_bytes = 0
        self.indeterminate = True
        self.cancellable = action in _CANCELLABLE_ACTIONS if action else True
        self.link_done = 0
        self.link_bytes = 0
        self.fetch_base_files = 0
        self.fetch_base_bytes = 0
        self.speed_bps = 0.0
        self.eta_sec = 0.0
        self._rate_time = 0.0
        self._rate_bytes = 0
        self.logs: list[str] = []
        self._log_total = 0
        self.error = ""
        self.result: dict = {}
        self.cancel_event = threading.Event()
        self._lock = threading.Lock()

    @property
    def cancel(self) -> bool:
        return self.cancel_event.is_set()

    @cancel.setter
    def cancel(self, value: bool) -> None:
        if value:
            self.cancel_event.set()
        else:
            self.cancel_event.clear()

    def set_state(
        self,
        *,
        status: str | None = None,
        phase: str | None = None,
        phase_key: str | None = None,
        phase_args: dict | None = None,
        message: str | None = None,
        done_files: int | None = None,
        total_files: int | None = None,
        done_bytes: int | None = None,
        total_bytes: int | None = None,
        indeterminate: bool | None = None,
        cancellable: bool | None = None,
        error: str | None = None,
        result: dict | None = None,
        reset_rate: bool = False,
    ) -> None:
        with self._lock:
            if reset_rate:
                self.reset_rate()
            if status is not None:
                self.status = status
            if phase is not None:
                self.phase = phase
                self.phase_key = phase_key or _PHASE_KEYS.get(phase, "")
            elif phase_key is not None:
                self.phase_key = phase_key
            if phase_args is not None:
                self.phase_args = dict(phase_args)
            elif phase is not None:
                self.phase_args = {}
            if message is not None:
                self.message = message
            if done_files is not None:
                self.done_files = done_files
            if total_files is not None:
                self.total_files = total_files
            if done_bytes is not None:
                self.done_bytes = done_bytes
            if total_bytes is not None:
                self.total_bytes = total_bytes
            if indeterminate is not None:
                self.indeterminate = indeterminate
            elif self.status != "running":
                self.indeterminate = False
            elif self.total_bytes > 0 or self.total_files > 0:
                self.indeterminate = False
            if cancellable is not None:
                self.cancellable = cancellable
            elif self.status != "running":
                self.cancellable = False
            if error is not None:
                self.error = error
            if result is not None:
                self.result = dict(result)

    def log(self, text: str) -> None:
        with self._lock:
            self.logs.append(text)
            self._log_total += 1
            if len(self.logs) > 400:
                self.logs = self.logs[-400:]

    def update_rate(
        self,
        current_bytes: int,
        total_bytes: int,
        remain_bytes: int | None = None,
    ) -> None:
        now = time.monotonic()
        if self._rate_time <= 0.0:
            self._rate_time = now
            self._rate_bytes = current_bytes
            return
        elapsed = now - self._rate_time
        if elapsed < 0.5:
            return
        gained = max(current_bytes - self._rate_bytes, 0)
        instant = gained / elapsed
        self.speed_bps = instant if self.speed_bps <= 0 else (0.35 * instant + 0.65 * self.speed_bps)
        remain = max(total_bytes - current_bytes, 0) if remain_bytes is None else max(remain_bytes, 0)
        self.eta_sec = (remain / self.speed_bps) if self.speed_bps > 1.0 else 0.0
        self._rate_time = now
        self._rate_bytes = current_bytes

    def reset_rate(self) -> None:
        self.speed_bps = 0.0
        self.eta_sec = 0.0
        self._rate_time = 0.0
        self._rate_bytes = 0

    def snapshot(self) -> dict:
        with self._lock:
            indeterminate = bool(
                self.status == "running"
                and (self.indeterminate or (self.total_bytes <= 0 and self.total_files <= 0))
            )
            speed_bps = self.speed_bps
            eta_sec = self.eta_sec
            if (
                self.status == "running"
                and self._rate_time > 0.0
                and (time.monotonic() - self._rate_time) >= 5.0
            ):
                speed_bps = 0.0
                eta_sec = 0.0
            return {
                "id": self.id,
                "kind": self.kind,
                "action": self.action,
                "status": self.status,
                "phase": self.phase,
                "phase_key": self.phase_key or _PHASE_KEYS.get(self.phase, ""),
                "phase_args": dict(self.phase_args),
                "message": self.message,
                "done_files": self.done_files,
                "total_files": self.total_files,
                "done_bytes": self.done_bytes,
                "total_bytes": self.total_bytes,
                "indeterminate": indeterminate,
                "cancellable": bool(self.status == "running" and self.cancellable),
                "speed_bps": round(speed_bps, 1),
                "eta_sec": round(eta_sec, 1),
                "logs": list(self.logs),
                "log_total": self._log_total,
                "log_offset": self._log_total - len(self.logs),
                "error": self.error,
                "result": dict(self.result),
            }


_JOBS: dict[str, Job] = {}
_LOCK = threading.Lock()
_CURRENT: str | None = None
_MIGRATING = False


@contextlib.contextmanager
def migration_guard():
    """在数据目录迁移期间互斥阻塞后台任务，防止并发读写同一数据目录。"""
    global _MIGRATING
    with _LOCK:
        if _MIGRATING:
            raise ValueError("正在迁移数据目录，请勿重复操作")
        if _CURRENT is not None and _JOBS.get(_CURRENT) and _JOBS[_CURRENT].status == "running":
            raise ValueError("当前有任务正在运行，请等待完成后再迁移数据目录")
        _MIGRATING = True
    try:
        yield
    finally:
        with _LOCK:
            _MIGRATING = False


def _on_link(job: Job, stats: link.LinkStats) -> None:
    with job._lock:
        job.link_done = stats.created + stats.skipped + len(stats.failed)
        job.link_bytes = stats.progress_bytes
        job.done_files = job.link_done
        job.done_bytes = job.link_bytes
        job.indeterminate = False
        job.phase_args = {
            "kind": "link",
            "created": stats.created,
            "skipped": stats.skipped,
            "failed": len(stats.failed),
        }
        job.message = f"链接 {stats.created:,} · 跳过 {stats.skipped:,} · 失败 {len(stats.failed):,}"


def _on_fetch(job: Job, stats: fetch.Stats, total_download_files: int = 0) -> None:
    cur_bytes = stats.current_bytes
    net_bytes = stats.net_bytes
    remain_bytes = max(stats.total_bytes - cur_bytes, 0)
    with job._lock:
        done_dl_files = job.fetch_base_files + stats.done_files
        total_dl_files = total_download_files or (job.fetch_base_files + stats.total_files)
        job.done_files = job.link_done + done_dl_files
        job.done_bytes = job.link_bytes + job.fetch_base_bytes + cur_bytes
        job.indeterminate = False
        job.update_rate(net_bytes, stats.total_bytes, remain_bytes=remain_bytes)
        job.phase_args = {
            "kind": "download",
            "done": done_dl_files,
            "total": total_dl_files,
        }
        job.message = f"下载 {done_dl_files:,}/{total_dl_files:,}"


def _stop_if_cancelled(job: Job) -> bool:
    if not job.cancel:
        return False
    job.set_state(
        status="cancelled",
        phase="已取消",
        phase_key="cancelled",
        indeterminate=False,
        cancellable=False,
        reset_rate=True,
    )
    job.log("已取消；已写入的文件可用 rollback 撤销")
    return True


def _resolve_download_options(payload: dict, fallback: dict | None = None) -> tuple[int, int]:
    base = fallback or {}
    if payload.get("workers") not in (None, ""):
        raw_workers = payload.get("workers")
    elif payload.get("jobs") not in (None, ""):
        raw_workers = payload.get("jobs")
    else:
        raw_workers = base.get("workers", base.get("jobs", fetch.DEFAULT_WORKERS))
    workers = fetch.parse_workers(raw_workers, default=fetch.DEFAULT_WORKERS)

    if payload.get("max_bps") not in (None, "") or payload.get("limit_mbps") not in (None, ""):
        max_bps = fetch.parse_max_bps(payload.get("limit_mbps"), payload.get("max_bps"))
    else:
        max_bps = fetch.parse_max_bps(base.get("limit_mbps"), base.get("max_bps"))
    return workers, max_bps


_READONLY_ACTIONS = {"verify", "manifests", "journal-clean", "audit"}
_DRY_CAPABLE_ACTIONS = {"game-update", "rollback", "remove", "detach", "dedupe"}


def _is_blocked_while_game_running(payload: dict) -> bool:
    action = str(payload.get("action") or "switch")
    if action in _READONLY_ACTIONS:
        return False
    if action in _DRY_CAPABLE_ACTIONS and bool(payload.get("dry")):
        return False
    return True


def _prune_finished_jobs_locked() -> None:
    finished = [jid for jid, item in _JOBS.items() if jid != _CURRENT and item.status != "running"]
    excess = len(finished) - MAX_RETAINED_JOBS
    for jid in finished[:max(0, excess)]:
        _JOBS.pop(jid, None)


def _kind_for_action(action: str) -> str:
    if action in ("plan", "switch"):
        return action
    return "maint"


def start(payload: dict) -> dict:
    global _CURRENT
    if update.is_updating():
        raise RuntimeError("正在更新工具本体，请等待完成后再执行任务")
    action = str(payload.get("action") or "switch")
    if payload.get("workers") not in (None, "") or payload.get("jobs") not in (None, ""):
        fetch.parse_workers(
            payload.get("workers") if payload.get("workers") not in (None, "") else payload.get("jobs")
        )
    if payload.get("limit_mbps") not in (None, "") or payload.get("max_bps") not in (None, ""):
        fetch.parse_max_bps(payload.get("limit_mbps"), payload.get("max_bps"))
    if action == "plan":
        base = str(payload.get("base") or "")
        target = str(payload.get("target") or "")
        if not base or not target:
            raise ValueError("先选择源区和目标区")
        if base == target:
            raise ValueError("源区和目标区不能相同")
    elif action == "switch":
        if not payload.get("plan_id"):
            raise ValueError("请先计算并确认计划")
    elif action == "journal-clean":
        scope = str(payload.get("scope") or "invalid").strip().lower()
        if scope not in journal.CLEAN_SCOPES:
            raise ValueError(f"不支持的账本清理范围：{scope}")
        if scope == "id" and not str(payload.get("id") or "").strip():
            raise ValueError("请先选择要清理的账本")
        if scope == "target" and not str(payload.get("target") or "").strip():
            raise ValueError("没有指定目标目录")
    elif action not in ("audit", "dedupe", "manifests") and not payload.get("target"):
        raise ValueError("没有指定目标目录")
    if _is_blocked_while_game_running(payload):
        running = backend._active_game_names()
        if running:
            raise ValueError(
                f"检测到游戏正在运行（{', '.join(running)}），请先停止游戏后再执行该操作"
            )
    with _LOCK:
        if _MIGRATING:
            raise ValueError("正在迁移数据目录，请等待完成后再启动任务")
        if _CURRENT is not None and _JOBS.get(_CURRENT) and _JOBS[_CURRENT].status == "running":
            raise ValueError("已有任务在运行")
        _prune_finished_jobs_locked()
        job = Job(kind=_kind_for_action(action), action=action)
        _JOBS[job.id] = job
        _CURRENT = job.id
    threading.Thread(target=_run, args=(job, dict(payload)), daemon=True).start()
    return {"id": job.id, "kind": job.kind, "action": job.action, "cancellable": job.cancellable}


def active_job() -> dict | None:
    with _LOCK:
        if _CURRENT is None:
            return None
        job = _JOBS.get(_CURRENT)
        if job is None or job.status != "running":
            return None
        return {"id": job.id, "kind": job.kind, "action": job.action, "cancellable": job.cancellable}


def is_running() -> bool:
    return active_job() is not None


def get(payload: dict) -> dict:
    job_id = str(payload.get("id") or "")
    job = _JOBS.get(job_id)
    if job is None:
        raise ValueError("任务不存在或已结束")
    return job.snapshot()


def cancel(payload: dict) -> dict:
    job_id = str(payload.get("id") or "")
    job = _JOBS.get(job_id)
    if job is None:
        raise ValueError("任务不存在")
    job.cancel = True
    job.log("收到取消请求，正在中止当前操作")
    return {"id": job.id}


def _run(job: Job, payload: dict) -> None:
    action = str(payload.get("action") or "switch")
    with job._lock:
        if not job.action:
            job.action = action
        if not job.kind:
            job.kind = _kind_for_action(action)
        job.cancellable = action in _CANCELLABLE_ACTIONS
    with _capture_job_stdout(job):
        try:
            if action == "switch":
                _execute(job, payload)
            elif action == "plan":
                _execute_plan(job, payload)
            else:
                _execute_maintenance(job, payload)
        except Exception as exc:  # noqa: BLE001
            job.set_state(
                status="error",
                phase="失败",
                phase_key="error",
                error=str(exc),
                message=f"操作失败：{exc}",
                indeterminate=False,
                cancellable=False,
                reset_rate=True,
            )
            job.log(f"失败：{exc}")
            job.log(traceback.format_exc(limit=3))


def _execute_plan(job: Job, payload: dict) -> None:
    job.set_state(
        phase="获取清单",
        phase_key="fetch_manifest",
        message="正在查询远端版本并获取最新清单",
        indeterminate=True,
        cancellable=False,
    )
    job.log("正在查询远端版本并获取最新清单；连接失败会显示具体原因")
    job.log("清单就绪后比对文件；日服首次核对 CRC64 可能需要几分钟")
    result = backend.plan_preview(payload)
    job.set_state(
        status="done",
        phase="完成",
        phase_key="done",
        message="计划已生成",
        result={"plan": result},
        indeterminate=False,
        cancellable=False,
    )
    job.log("计划已生成")


def _execute(job: Job, payload: dict) -> None:
    data = plans.take(str(payload.get("plan_id") or ""))
    out = Path(data["out"])
    out.mkdir(parents=True, exist_ok=True)
    journal.JOURNAL_DIR = out / "journal"
    journal.BACKUP_DIR = out / "backup"

    job.log("使用已确认的计划；目录、清单和文件列表不再重新生成")
    base_dir: Path = data["base_dir"]
    target_dir: Path = data["target_dir"]
    rows = data["rows"]
    stats = data["stats"]
    target_man = data["target_man"]

    total_files = stats.link_files + stats.download_files
    total_bytes = stats.link_bytes + stats.download_bytes
    job.set_state(
        phase="环境检查",
        phase_key="preflight",
        total_files=total_files,
        total_bytes=total_bytes,
        indeterminate=True,
    )
    job.log(f"硬链接 {stats.link_files:,}，已就绪 {stats.ready_files:,}，"
            f"下载 {stats.download_files:,}，新增占用 {stats.download_bytes / 2**30:.2f} GiB")

    need_bytes = stats.download_bytes if data["reinstall"] else preflight.pending_bytes(rows, target_dir)
    ok, items = preflight.run(
        base=base_dir, target=target_dir,
        need_bytes=need_bytes,
        manifest=target_man, probe_links=True,
    )
    if not ok:
        raise RuntimeError("环境检查有致命项，先在命令行运行 python -m azp check 排查")


    if _stop_if_cancelled(job):
        return

    if data["reinstall"] and target_dir.exists():
        job.set_state(phase="清空目标目录", phase_key="clean_target", indeterminate=True, cancellable=False)
        job.log("现有目标目录移入回收站")
        if remove.run(target_dir, base=base_dir, yes=True, force=True,
                      trash=True, fallback=False) != 0:
            raise RuntimeError("清空目标目录失败")

    entry = journal.Entry("gui", target_dir, journal_dir=out / "journal", backup_dir=out / "backup")

    job.set_state(
        phase="建立硬链接",
        phase_key="link",
        done_files=0,
        total_files=stats.link_files,
        done_bytes=0,
        total_bytes=stats.link_bytes,
        indeterminate=(stats.link_files == 0 and stats.link_bytes == 0),
        cancellable=True,
    )
    link.run(rows, base_dir=base_dir, target_dir=target_dir, local_dir=None,
             workers=8, journal=entry, on_change=lambda s: _on_link(job, s),
             cancel_event=job.cancel_event)
    if entry.created:
        entry.save()
    if _stop_if_cancelled(job):
        return

    with job._lock:
        job.link_done = 0
        job.link_bytes = 0
        job.fetch_base_files = 0
        job.fetch_base_bytes = 0
    job.set_state(
        phase="下载差异",
        phase_key="download",
        done_files=0,
        total_files=stats.download_files,
        done_bytes=0,
        total_bytes=stats.download_bytes,
        indeterminate=(stats.download_files == 0 and stats.download_bytes == 0),
        cancellable=True,
        reset_rate=True,
    )
    workers, max_bps = _resolve_download_options(payload, data)
    limit_text = f"限速 {max_bps / 2**20:.2f} MB/s" if max_bps > 0 else "不限速"
    job.log(f"下载设置：并发 {workers}，{limit_text}")
    total_dl_files = stats.download_files
    cdn_hosts = network.cdn_candidates(target_man, out / data["target_key"])
    result = fetch.run(rows, target_dir, workers=workers, journal=entry,
                       on_change=lambda s: _on_fetch(job, s, total_dl_files),
                       cancel_event=job.cancel_event,
                       max_bps=max_bps, cdn_hosts=cdn_hosts)
    if _stop_if_cancelled(job):
        return
    if result.failed:
        with job._lock:
            job.fetch_base_files = max(result.done_files - len(result.failed), 0)
            job.fetch_base_bytes = result.done_bytes
            job.reset_rate()
        job.log(f"{len(result.failed)} 个文件失败，重试一次")
        failed = {path for path, _ in result.failed}
        result = fetch.run([r for r in rows if r["path"] in failed], target_dir,
                           workers=workers, journal=entry,
                           on_change=lambda s: _on_fetch(job, s, total_dl_files),
                           cancel_event=job.cancel_event,
                           max_bps=max_bps, cdn_hosts=cdn_hosts)
    if _stop_if_cancelled(job):
        return
    if result.failed:
        raise RuntimeError(f"仍有 {len(result.failed)} 个文件下载失败，重跑可继续")

    job.set_state(phase="写入索引", phase_key="write_index", indeterminate=True, cancellable=False, reset_rate=True)
    if data["target_key"] == "jp":
        for name in ("manifest.json", "game-launcher-config.json"):
            entry.backup(target_dir / name)
        written = yostar.finalize(target_dir, target_man)
    else:
        written = indexfile.write(
            target_game_dir=target_dir,
            version_code=target_man["version_code"],
            version_name=target_man.get("version_name") or "1.0.0",
            index_csv=out / data["target_key"] / "index.csv",
            paths_from=base_dir,
            journal=entry,
        )
    for path in written:
        entry.add_created(path, path.stat().st_size)
        job.log(f"写入 {path.name}")

    job.set_state(phase="校验与修复", phase_key="verify_repair", indeterminate=True, cancellable=True)
    from ..cli import _verify_dir

    cache = out / "cache" / "crc64.json"
    sample = int(data["sample"])
    if not _verify_dir(target_man, target_dir, sample, cache):
        if _stop_if_cancelled(job):
            return
        job.log("校验不一致，按清单修复")

        def _on_switch_repair(phase: str, done_f: int, total_f: int,
                              done_b: int, total_b: int, msg: str) -> None:
            _apply_stage_progress(job, phase, done_f, total_f, done_b, total_b, msg)

        def _on_switch_rate(net_b: int, total_b: int, remain_b: int) -> None:
            with job._lock:
                job.update_rate(net_b, total_b, remain_bytes=remain_b)

        fixed = repair.run(target_dir, target_man, base=base_dir, workers=workers,
                           sample=sample, cache=cache, journal=entry,
                           max_bps=max_bps, cancel_event=job.cancel_event,
                           on_progress=_on_switch_repair,
                           on_rate=_on_switch_rate)
        if _stop_if_cancelled(job):
            return
        if fixed["failed"]:
            raise RuntimeError(f"{len(fixed['failed'])} 个文件修复失败，可运行 repair --full")
        if not _verify_dir(target_man, target_dir, sample, cache):
            if _stop_if_cancelled(job):
                return
            raise RuntimeError("复查仍未通过，可运行 repair --full")
    if _stop_if_cancelled(job):
        return

    if entry.created:
        entry.save()
    job.set_state(
        status="done",
        phase="完成",
        phase_key="done",
        message="已完成",
        result={"target": str(target_dir), "written": [str(p) for p in written]},
        indeterminate=False,
        cancellable=False,
        reset_rate=True,
    )
    job.log("完成。启动目标区启动器做一次校验修复再进游戏。")


def _apply_stage_progress(
    job: Job,
    phase: str,
    done_f: int,
    total_f: int,
    done_b: int,
    total_b: int,
    msg: str,
    *,
    rate_phases: tuple[str, ...] = (),
) -> None:
    with job._lock:
        if phase != job.phase:
            job.reset_rate()
        job.phase = phase
        job.phase_key = _PHASE_KEYS.get(phase, "")
        job.done_files = done_f
        job.total_files = total_f
        job.done_bytes = done_b
        job.total_bytes = total_b
        job.indeterminate = (total_b <= 0 and total_f <= 0)
        if total_f > 0:
            job.phase_args = {"kind": "files", "done": done_f, "total": total_f}
        else:
            job.phase_args = {}
        if phase in rate_phases and total_b > 0:
            job.update_rate(done_b, total_b)
        job.message = msg

def _fetch_channel_source(
    job: Job,
    target: Path,
    server: str,
    out: Path,
    payload: dict,
) -> dict:
    region_key = channels_swap.SERVER_TO_REGION.get(server)
    if not region_key:
        raise channels_swap.ChannelError("只支持 official / bilibili")
    label = channels_swap.LABELS.get(server, server)
    job.set_state(
        phase="获取最新清单",
        phase_key="fetch_manifest",
        indeterminate=True,
        cancellable=True,
    )
    manifest_data, _ = backend._manifest_for(region_key, out, bool(payload.get("force")))
    if _stop_if_cancelled(job):
        raise channels_swap.ChannelError("已取消拉取渠道源")

    workers, max_bps = _resolve_download_options(payload)
    job.set_state(
        phase="拉取渠道源",
        phase_key="channel_fetch",
        indeterminate=True,
        cancellable=True,
        done_files=0,
        total_files=0,
        done_bytes=0,
        total_bytes=0,
        reset_rate=True,
    )

    def _on_dl(stats: fetch.Stats) -> None:
        cur_bytes = stats.current_bytes
        net_bytes = stats.net_bytes
        remain_bytes = max(stats.total_bytes - cur_bytes, 0)
        with job._lock:
            job.done_files = stats.done_files
            job.total_files = stats.total_files
            job.done_bytes = cur_bytes
            job.total_bytes = stats.total_bytes
            job.indeterminate = (stats.total_bytes <= 0 and stats.total_files <= 0)
            job.update_rate(net_bytes, stats.total_bytes, remain_bytes=remain_bytes)
            job.phase_args = {
                "kind": "download",
                "done": stats.done_files,
                "total": stats.total_files,
            }
            job.message = f"下载 {stats.done_files:,}/{stats.total_files:,}"

    summary = channels_swap.fetch_source_from_manifest(
        manifest_data,
        server,
        source_dir=out / "cn_sources",
        local_game_dir=target if target.is_dir() else None,
        workers=workers,
        max_bps=max_bps,
        on_download_progress=_on_dl,
        cancel_event=job.cancel_event,
    )
    dl_mib = summary["download_bytes"] / (1 << 20)
    job.log(
        f"已拉取{label}渠道源：本地复用 {summary['reused_files']} 个，"
        f"下载 {summary['download_files']} 个（{dl_mib:.1f} MiB）→ {summary['path']}"
    )
    return summary


def _execute_maintenance(job: Job, payload: dict) -> None:
    action = str(payload.get("action") or "")
    out = Path(payload.get("out") or paths.default_data_dir())
    out.mkdir(parents=True, exist_ok=True)
    journal.JOURNAL_DIR = out / "journal"
    journal.BACKUP_DIR = out / "backup"
    target = Path(str(payload.get("target") or ""))
    base = Path(str(payload["base"])) if payload.get("base") else None

    if action == "channel-extract":
        job.set_state(phase="提取渠道源", phase_key="channel_extract", indeterminate=True, cancellable=False)
        server = str(payload.get("server") or "")
        dest = channels_swap.extract(target, server, source_dir=out / "cn_sources")
        job.set_state(result={"channel_extract": {"server": server, "path": str(dest)}})
        job.log(f"已提取{channels_swap.LABELS.get(server, server)}渠道源：{dest}")
        code = 0
    elif action == "channel-fetch":
        server = str(payload.get("server") or "")
        summary = _fetch_channel_source(job, target, server, out, payload)
        job.set_state(result={"channel_fetch": summary})
        code = 0
    elif action == "channel-switch":
        from_server = str(payload.get("from") or "")
        to_server = str(payload.get("to") or "")
        fetched_summary: dict | None = None
        if not channels_swap.source_ready(to_server, out / "cn_sources") and payload.get("fetch_missing"):
            fetched_summary = _fetch_channel_source(job, target, to_server, out, payload)
            if _stop_if_cancelled(job):
                return
        job.set_state(phase="切换渠道", phase_key="channel_switch", indeterminate=True, cancellable=False)
        entry = journal.Entry("channel", target)
        details: dict = {}
        backup = channels_swap.switch(
            target, from_server, to_server,
            source_dir=out / "cn_sources", backup_dir=out / "backup" / "channel",
            journal=entry, details=details,
        )
        if entry.backups:
            entry.save()
            journal.prune_cmd("channel", target, keep=1, journal_dir=out / "journal", backup_dir=out / "backup")
        mode = "极速差异同步（跳过 CefView）" if details.get("incremental") else "全量同步"
        refresh_note = "，已自动刷新当前渠道源" if details.get("refreshed_source") else ""
        bak_note = f"复用已有备份 {backup}" if details.get("reused_backup") else f"原文件备份在 {backup}"
        res_payload = {
            "from": from_server, "to": to_server, "backup": str(backup),
            "incremental": bool(details.get("incremental")),
            "refreshed_source": bool(details.get("refreshed_source")),
            "reused_backup": bool(details.get("reused_backup")),
        }
        if fetched_summary is not None:
            res_payload["fetched_source"] = fetched_summary
        job.set_state(result={"channel_switch": res_payload})
        job.log(
            f"已切换到{channels_swap.LABELS.get(to_server, to_server)}"
            f"（{mode}{refresh_note}），{bak_note}"
        )
        code = 0
    elif action == "channel-restore":
        job.set_state(phase="还原渠道备份", phase_key="channel_restore", indeterminate=True, cancellable=False)
        backup = Path(str(payload.get("backup") or "")).resolve()
        allowed = (out / "backup" / "channel").resolve()
        if allowed != backup and allowed not in backup.parents:
            raise ValueError("备份路径不在允许目录内")
        channels_swap.restore(backup, target)
        job.set_state(result={"channel_restore": {"backup": str(backup)}})
        job.log("已还原渠道备份")
        code = 0
    elif action == "game-update":
        dry = bool(payload.get("dry"))
        job.set_state(phase="获取最新清单", phase_key="fetch_manifest", indeterminate=True, cancellable=True)
        key = str(payload.get("key") or "")
        if not key:
            raise ValueError("缺少区服代号")
        backend.validate_maintenance_key(target, key)
        if not dry:
            running = preflight.running_games()
            if running:
                raise RuntimeError(
                    f"检测到游戏或启动器正在运行（{', '.join(running)}），请先完全退出后再更新"
                )
        prev_manifest = manifest_mod.read_cache(out / key / "manifest.json")
        manifest_data, _ = backend._manifest_for(key, out, True)
        if _stop_if_cancelled(job):
            return
        workers, max_bps = _resolve_download_options(payload)
        share_dirs: list[Path] = []
        if not payload.get("no_share"):
            if base is not None:
                share_dirs.append(base)
            for row in backend._install_rows():
                if row.get("installed") and row.get("game"):
                    share_dirs.append(Path(row["game"]))
        entry = None if dry else journal.Entry("update-game", target)

        def _on_update_progress(phase: str, done_f: int, total_f: int,
                                done_b: int, total_b: int, msg: str) -> None:
            _apply_stage_progress(job, phase, done_f, total_f, done_b, total_b, msg)

        def _on_update_rate(net_b: int, total_b: int, remain_b: int) -> None:
            with job._lock:
                job.update_rate(net_b, total_b, remain_bytes=remain_b)

        res = game_update.run(
            target,
            manifest_data,
            index_csv=(out / key / "index.csv") if key != "jp" else None,
            share_dirs=share_dirs,
            previous_manifest=prev_manifest,
            workers=workers,
            max_bps=max_bps,
            dry=dry,
            clean_obsolete=not bool(payload.get("no_clean")),
            cache=out / "cache" / "crc64.json",
            journal=entry,
            cancel_event=job.cancel_event,
            on_progress=_on_update_progress,
            on_rate=_on_update_rate,
        )
        if _stop_if_cancelled(job):
            return
        if not dry and res["failed"]:
            raise RuntimeError(f"{res['failed']} 个文件更新失败，请重试或运行全量修复")
        if not dry and res["blocked"]:
            raise RuntimeError(
                f"{res['blocked']} 个文件被占用无法读取，请完全退出游戏和启动器后重试"
            )
        job.set_state(result={"game_update": res})
        code = 0
    elif action == "repair":
        job.set_state(phase="按清单修复", phase_key="repair", indeterminate=True, cancellable=True)
        key = str(payload.get("key") or "")
        if not key:
            raise ValueError("缺少区服代号")
        backend.validate_maintenance_key(target, key)
        manifest_data, _ = backend._manifest_for(key, out, bool(payload.get("force")))
        if _stop_if_cancelled(job):
            return
        workers, max_bps = _resolve_download_options(payload)
        entry = journal.Entry("repair", target)

        def _on_repair_progress(phase: str, done_f: int, total_f: int,
                                done_b: int, total_b: int, msg: str) -> None:
            _apply_stage_progress(job, phase, done_f, total_f, done_b, total_b, msg)

        def _on_repair_rate(net_b: int, total_b: int, remain_b: int) -> None:
            with job._lock:
                job.update_rate(net_b, total_b, remain_bytes=remain_b)

        fixed = repair.run(
            target, manifest_data, base=base,
            workers=workers,
            sample=int(payload.get("sample") or 20),
            full=bool(payload.get("full")),
            cache=out / "cache" / "crc64.json",
            journal=entry,
            max_bps=max_bps,
            cancel_event=job.cancel_event,
            on_progress=_on_repair_progress,
            on_rate=_on_repair_rate,
        )
        if _stop_if_cancelled(job):
            return
        if fixed["failed"]:
            raise RuntimeError(f"{len(fixed['failed'])} 个文件修复失败，可运行 repair --full")
        job.set_state(result={"repair": {
            "linked": fixed["linked"],
            "downloaded": fixed["downloaded"],
            "failed": len(fixed["failed"]),
            "bytes": fixed["bytes"],
            "full": bool(payload.get("full")),
        }})
        job.log(f"修复完成：重建链接 {fixed['linked']}，下载 {fixed['downloaded']}，"
                f"失败 {len(fixed['failed'])}")
        code = 0
    elif action == "verify":
        job.set_state(phase="校验目录", phase_key="verify", indeterminate=True, cancellable=True)
        key = str(payload.get("key") or "")
        if not key:
            raise ValueError("缺少区服代号")
        backend.validate_maintenance_key(target, key)
        manifest_data, _ = backend._manifest_for(key, out, False)
        if _stop_if_cancelled(job):
            return

        def _on_verify_progress(phase: str, done_f: int, total_f: int,
                                done_b: int, total_b: int, msg: str) -> None:
            _apply_stage_progress(job, phase, done_f, total_f, done_b, total_b, msg)

        found = repair.scan(
            target, manifest_data,
            sample=int(payload.get("sample") or 20),
            full=bool(payload.get("full")),
            cache=out / "cache" / "crc64.json",
            cancel_event=job.cancel_event,
            on_progress=_on_verify_progress,
        )
        if _stop_if_cancelled(job):
            return
        job.set_state(result={"verify": {
            "missing": len(found["missing"]),
            "wrong": len(found["wrong"]),
            "bad": len(found["bad"]),
            "blocked": len(found["blocked"]),
            "checked": found["checked"],
            "full": bool(payload.get("full")),
        }})
        job.log(f"校验完成：缺失 {len(found['missing'])}，大小不符 {len(found['wrong'])}，"
                f"校验不符 {len(found['bad'])}，已核对 {found['checked']}")
        code = 0
    elif action == "manifests":
        keys = [str(k) for k in (payload.get("keys") or []) if k]
        if not keys:
            raise ValueError("没有指定区服")
        job.set_state(
            phase="重抓清单",
            phase_key="manifests",
            done_files=0,
            total_files=len(keys),
            indeterminate=False,
            cancellable=True,
        )
        for idx, key in enumerate(keys, 1):
            if _stop_if_cancelled(job):
                return
            job.log(f"重抓 {key} 的清单")
            backend._manifest_for(key, out, True)
            job.set_state(
                done_files=idx,
                total_files=len(keys),
                phase_args={"kind": "files", "done": idx, "total": len(keys)},
                message=f"已完成 {idx}/{len(keys)}",
            )
        job.set_state(result={"manifests": keys})
        code = 0
    elif action == "journal-clean":
        scope = str(payload.get("scope") or "invalid").strip().lower()
        phase_label = "清理失效账本" if scope == "invalid" else "清理账本"
        job.set_state(phase=phase_label, phase_key="journal_clean", indeterminate=True, cancellable=False)
        dry = bool(payload.get("dry"))
        ident = str(payload.get("id") or "").strip() or None
        res = journal.clean(
            scope,
            target=target if scope == "target" else None,
            ident=ident if scope == "id" else None,
            journal_dir=out / "journal",
            backup_dir=out / "backup",
            dry=dry,
        )
        for err in res["errors"]:
            job.log(err)
        for name in res["names"][:10]:
            job.log(f"{'将删除' if dry else '已删除'}：{name}")
        if res["removed"] > 10:
            job.log(f"… 其余 {res['removed'] - 10} 条")
        job.set_state(result={"journal_clean": {
            "scope": res["scope"],
            "matched": res["matched"],
            "removed": res["removed"],
            "backups_matched": res["backups_matched"],
            "backups_removed": res["backups_removed"],
            "channel_backups_matched": res["channel_backups_matched"],
            "channel_backups_removed": res["channel_backups_removed"],
            "failed": res["failed"],
            "bytes": res["bytes"],
            "names": res["names"][:30],
            "errors": res["errors"][:10],
            "dry": dry,
        }})
        scope_names = {
            "invalid": "失效账本",
            "id": "选中账本",
            "target": "当前目录账本",
            "all": "历史账本",
        }
        noun = scope_names.get(res["scope"], "账本")
        parts: list[str] = []
        if res["removed"] or (res["backups_removed"] == 0 and res["channel_backups_removed"] == 0):
            parts.append(f"{res['removed']} 条{noun}")
        if res["backups_removed"]:
            parts.append(f"{res['backups_removed']} 个覆盖备份")
        if res["channel_backups_removed"]:
            parts.append(f"{res['channel_backups_removed']} 份渠道备份")
        fail_note = f"，失败 {res['failed']} 项" if res["failed"] else ""
        job.log(f"{'将删除' if dry else '已删除'} {'、'.join(parts)}{fail_note}")
        code = 2 if res["failed"] else 0
    elif action == "rollback":
        job.set_state(phase="回滚账本", phase_key="rollback", indeterminate=True, cancellable=False)
        dry = bool(payload.get("dry"))
        path = journal.find(target, payload.get("id"), journal_dir=out / "journal")
        if path is None:
            raise ValueError("这个目录没有可用账本")
        deleted, restored, kept, notes = journal.rollback(path, dry=dry)
        for line in notes:
            job.log(line)
        job.log(f"删除 {deleted}，还原 {restored}，保留 {kept}")
        removed_journal = False
        if not dry and kept == 0 and not notes:
            try:
                path.unlink(missing_ok=True)
                removed_journal = True
                job.log("账本已回滚干净并作废。")
            except OSError as exc:
                job.log(f"清理账本失败：{exc}")
        job.set_state(result={"rollback": {
            "id": path.name,
            "deleted": deleted,
            "restored": restored,
            "kept": kept,
            "notes": notes,
            "dry": dry,
            "removed_journal": removed_journal,
        }})
        code = 0
    elif action == "audit":
        job.set_state(phase="硬链接体检", phase_key="audit", indeterminate=True, cancellable=True)
        roots: list[Path] = []
        raw_targets = payload.get("targets")
        if isinstance(raw_targets, list) and raw_targets:
            roots = [Path(str(x)) for x in raw_targets if str(x).strip()]
        elif payload.get("target"):
            roots = [target]
        else:
            for row in backend._install_rows():
                if row.get("installed") and row.get("game"):
                    roots.append(Path(row["game"]))
        if not roots:
            raise ValueError("没有检测到已安装的客户端目录")
        job.set_state(message=f"正在扫描 {len(roots)} 个客户端目录…")
        res = hardlinks.audit(roots, cancel_event=job.cancel_event)
        if _stop_if_cancelled(job):
            return
        for item in res.dirs:
            job.log(
                f"目录 {item.path}：文件 {item.total_files:,}，硬链接 {item.linked_files:,}，"
                f"逻辑 {item.logical_bytes / 2**30:.2f} GiB"
            )
        job.log(
            f"硬链接体检汇总：共 {res.total_files:,} 个文件，硬链接 {res.linked_files:,} 个，"
            f"逻辑 {res.logical_bytes / 2**30:.2f} GiB，物理 {res.physical_bytes / 2**30:.2f} GiB，"
            f"已节省 {res.saved_bytes / 2**30:.2f} GiB"
        )
        job.set_state(result={"audit": res.to_dict()})
        code = 0
    elif action == "dedupe":
        dry = bool(payload.get("dry"))
        job.set_state(
            phase="预览多端去重" if dry else "硬链接去重",
            phase_key="dedupe_preview" if dry else "dedupe",
            indeterminate=True,
            cancellable=True,
        )
        if not dry:
            running = preflight.running_games()
            if running:
                raise RuntimeError(
                    f"检测到游戏或启动器正在运行（{', '.join(running)}），请先完全退出后再执行去重"
                )
        roots: list[Path] = []
        cached_manifests: dict[Path, Path] = {}
        raw_targets = payload.get("targets")
        if isinstance(raw_targets, list) and raw_targets:
            roots = [Path(str(x)) for x in raw_targets if str(x).strip()]
        else:
            for row in backend._install_rows():
                if row.get("installed") and row.get("game"):
                    gpath = Path(row["game"])
                    roots.append(gpath)
                    rkey = str(row.get("key") or "")
                    if rkey:
                        cand = out / rkey / "manifest.json"
                        if cand.is_file():
                            cached_manifests[gpath] = cand
        if len(roots) < 2:
            raise ValueError("至少需要检测到 2 个已安装的客户端目录才能去重")

        anchor_raw = str(payload.get("anchor") or payload.get("base") or "").strip()
        anchor = Path(anchor_raw) if anchor_raw else None

        def _on_dedupe_progress(phase: str, done_f: int, total_f: int,
                                done_b: int, total_b: int, msg: str) -> None:
            _apply_stage_progress(job, phase, done_f, total_f, done_b, total_b, msg)

        res = hardlinks.dedupe(
            roots,
            anchor=anchor,
            cached_manifests=cached_manifests,
            cache=out / "cache" / "crc64.json",
            dry=dry,
            cancel_event=job.cancel_event,
            on_progress=_on_dedupe_progress,
        )
        if _stop_if_cancelled(job):
            return
        if res.failed:
            prefix = "扫描不完整，" if dry else ""
            raise RuntimeError(f"{prefix}{len(res.failed)} 个文件去重处理失败")
        job.set_state(result={"dedupe": res.to_dict()})
        code = 0
    elif action == "detach":
        dry = bool(payload.get("dry"))
        job.set_state(
            phase="预览解除硬链接" if dry else "解除硬链接",
            phase_key="detach_scan" if dry else "detach",
            indeterminate=True,
            cancellable=True,
        )
        if not dry:
            running = preflight.running_games()
            if running:
                raise RuntimeError(
                    f"检测到游戏或启动器正在运行（{', '.join(running)}），请先完全退出后再解除硬链接"
                )

        def _on_detach_progress(done_f: int, total_f: int, done_b: int, total_b: int) -> None:
            with job._lock:
                job.done_files = done_f
                job.total_files = total_f
                job.done_bytes = done_b
                job.total_bytes = total_b
                job.indeterminate = (total_b <= 0 and total_f <= 0)
                job.phase_args = {"kind": "detach", "done": done_f, "total": total_f}
                job.message = f"已独立化 {done_f:,}/{total_f:,}"

        res = hardlinks.detach(
            target,
            dry=dry,
            cancel_event=job.cancel_event,
            on_progress=_on_detach_progress,
        )
        if _stop_if_cancelled(job):
            return
        if res.failed:
            prefix = "扫描不完整，" if dry else ""
            raise RuntimeError(f"{prefix}{len(res.failed)} 个目录或文件处理失败")
        job.set_state(result={"detach": res.to_dict()})
        code = 0
    elif action == "lan-receive":
        job.set_state(phase="连接局域网发送端", phase_key="lan_connect", indeterminate=True, cancellable=True)
        url = str(payload.get("url") or "").strip()
        pin = str(payload.get("pin") or "").strip()
        workers, _max_bps = _resolve_download_options(payload)
        share_dirs: list[Path] = []
        for row in backend._install_rows():
            if row.get("installed") and row.get("game"):
                share_dirs.append(Path(row["game"]))
        entry = journal.Entry("lan-receive", target)

        def _on_lan_progress(phase: str, done_f: int, total_f: int,
                             done_b: int, total_b: int, msg: str) -> None:
            _apply_stage_progress(job, phase, done_f, total_f, done_b, total_b, msg)

        def _on_lan_rate(net_b: int, total_b: int, remain_b: int) -> None:
            with job._lock:
                job.update_rate(net_b, total_b, remain_bytes=remain_b)

        res = lan.receive_from_lan(
            url,
            pin,
            target,
            share_dirs=share_dirs,
            workers=min(32, workers),
            journal=entry,
            cache=out / "cache" / "crc64.json",
            cancel_event=job.cancel_event,
            on_progress=_on_lan_progress,
            on_rate=_on_lan_rate,
        )
        if _stop_if_cancelled(job):
            return
        if res.get("failed"):
            raise RuntimeError(f"局域网接收有 {res['failed']} 个文件失败，请重试")
        job.set_state(result={"lan_receive": res})
        code = 0
    elif action == "remove":
        dry = bool(payload.get("dry"))
        job.set_state(
            phase="预览删除" if dry else "移入回收站",
            phase_key="remove_preview" if dry else "remove",
            indeterminate=True,
            cancellable=False,
        )
        code = remove.run(target, base=base, yes=not dry, dry=dry, force=False,
                          trash=True, fallback=False)
        job.set_state(result={"remove": {"code": code, "dry": dry}})
    else:
        raise ValueError(f"未知操作：{action}")

    if code != 0:
        raise RuntimeError(f"操作返回 {code}")
    job.set_state(
        status="done",
        phase="完成",
        phase_key="done",
        message="已完成",
        indeterminate=False,
        cancellable=False,
        reset_rate=True,
    )
    job.log("操作完成。")