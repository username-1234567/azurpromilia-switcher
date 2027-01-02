const TOKEN = document.querySelector('meta[name="azp-token"]').content;
const META_VERSION = document.querySelector('meta[name="azp-version"]');
const META_SYS_LANG = document.querySelector('meta[name="azp-sys-lang"]');
const INITIAL_VERSION = META_VERSION && META_VERSION.content && META_VERSION.content !== "__AZP_VERSION__"
  ? META_VERSION.content
  : "";
const INITIAL_SYS_LANG = META_SYS_LANG && META_SYS_LANG.content && META_SYS_LANG.content !== "__AZP_SYS_LANG__"
  ? META_SYS_LANG.content
  : "";
const LANG_KEY = "azp-lang";
const state = {
  lang: "zh-CN",
  version: INITIAL_VERSION,
  userHome: "",
  installs: [],
  base: "",
  target: "",
  defaults: {},
  lastPlan: null,
  planId: "",
  channel: null,
  lastUpdate: null,
  versionChanges: [],
  jobId: "",
  jobKind: "",
  jobLogCount: 0,
  lastJobSnap: null,
  lastPct: 0,
  pollErrors: 0,
  cancelling: false,
  timer: null,
};

const $ = (id) => document.getElementById(id);

function i18nApi() {
  if (typeof AZP_I18N !== "undefined" && AZP_I18N) return AZP_I18N;
  if (typeof window !== "undefined" && window.AZP_I18N) return window.AZP_I18N;
  return null;
}

function t(key, vars) {
  const api = i18nApi();
  if (api && typeof api.translate === "function") {
    return api.translate(state.lang, key, vars);
  }
  return key;
}

function regionLabel(key, fallback) {
  if (key === "cn") return t("region_cn");
  if (key === "bili") return t("region_bili");
  if (key === "global") return t("region_global");
  if (key === "jp") return t("region_jp");
  return fallback || key || t("unknown");
}

function channelLabel(server, fallback) {
  if (server === "official") return t("ch_official");
  if (server === "bilibili") return t("ch_bilibili");
  return fallback || server || t("unknown");
}

function quickDirLabel(id, fallback) {
  if (id === "game") return t("qdir_game");
  if (id === "screenshot") return t("qdir_screenshot");
  if (id === "gameLog") return t("qdir_gameLog");
  if (id === "crashLog") return t("qdir_crashLog");
  return fallback || id || "";
}

function detectInitialLang() {
  const api = i18nApi();
  if (!api || typeof api.detectLang !== "function") return "zh-CN";
  let urlLang = "";
  try {
    if (typeof location !== "undefined" && location.search) {
      urlLang = new URLSearchParams(location.search).get("lang") || "";
    }
  } catch (err) {
  }
  const store = storage();
  const savedLang = store ? store.getItem(LANG_KEY) : "";
  const browserLangs = typeof navigator !== "undefined" && Array.isArray(navigator.languages)
    ? navigator.languages : [];
  const browserLang = typeof navigator !== "undefined" && navigator.language ? navigator.language : "";
  return api.detectLang({
    urlLang,
    savedLang,
    browserLangs,
    browserLang,
    sysLang: INITIAL_SYS_LANG,
  });
}

function applyI18n() {
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.lang = state.lang;
  }
  if ($("langSelect")) $("langSelect").value = state.lang;
  if (typeof document !== "undefined" && typeof document.querySelectorAll === "function") {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.placeholder = t(el.dataset.i18nPlaceholder);
    });
    document.querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });
    document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
      el.setAttribute("aria-label", t(el.dataset.i18nAria));
    });
  }
  if (typeof window !== "undefined") {
    window.azpThemeTitle = (light) => t(light ? "theme_to_dark" : "theme_to_light");
    if (typeof window.azpSyncThemeToggle === "function") window.azpSyncThemeToggle();
  }
}

function setLang(lang, persist = true) {
  const api = i18nApi();
  const next = (api && api.normalizeLang(lang)) || "zh-CN";
  state.lang = next;
  if (persist) {
    const store = storage();
    if (store) {
      try { store.setItem(LANG_KEY, next); } catch (err) {}
    }
  }
  applyI18n();
  if (state.lastUpdate) renderUpdate(state.lastUpdate);
  if (state.installs.length) {
    const launchers = state.installs.filter((x) => x.root);
    $("conn").textContent = t("conn_found", { count: launchers.length });
  }
  renderCards();
  renderTargets();
  renderMaintDirs();
  renderLaunchOptions();
  renderVersionChanges(state.versionChanges);
  if (state.lastPlan) {
    $("paths").textContent = t("paths_summary", {
      base: state.lastPlan.base.game,
      target: state.lastPlan.target.dir,
    });
    renderStats(state.lastPlan.stats);
    $("planBadge").textContent = t(state.lastPlan.env_ok ? "plan_ok" : "plan_fail");
  }
  if (state.lastJobSnap) {
    renderJobProgress(state.lastJobSnap);
  }
  syncFeedbackFields();
  syncLaunchState();
}

function log(text) {
  state.lastLog = text;
  const el = $("log");
  const line = `[${new Date().toLocaleTimeString()}] ${text}`;
  el.textContent = el.textContent ? `${el.textContent}\n${line}` : line;
  el.scrollTop = el.scrollHeight;
}

async function call(path, payload) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Azp-Token": TOKEN },
    body: JSON.stringify(payload || {}),
  });
  const data = await res.json();
  if (!data.ok) throw new Error(data.error || t("req_failed", { status: res.status }));
  return data;
}

function gib(n) {
  return `${(Number(n || 0) / 2 ** 30).toFixed(2)} GiB`;
}

function formatBytes(n) {
  const bytes = Math.max(0, Number(n || 0));
  if (bytes >= 2 ** 30) return `${(bytes / 2 ** 30).toFixed(2)} GiB`;
  if (bytes >= 2 ** 20) return `${(bytes / 2 ** 20).toFixed(1)} MiB`;
  if (bytes >= 2 ** 10) return `${(bytes / 2 ** 10).toFixed(1)} KiB`;
  return `${Math.round(bytes)} B`;
}

function formatSpeed(bps) {
  const rate = Number(bps || 0);
  if (!(rate > 0)) return "";
  if (rate >= 2 ** 20) return `${(rate / 2 ** 20).toFixed(2)} MiB/s`;
  if (rate >= 2 ** 10) return `${(rate / 2 ** 10).toFixed(0)} KiB/s`;
  return `${Math.round(rate)} B/s`;
}

function formatEtaLabel(sec) {
  const eta = Number(sec || 0);
  if (!(eta > 0)) return "";
  if (eta < 60) return t("eta_under_min");
  const mins = Math.ceil(eta / 60);
  if (mins < 60) return t("eta_mins", { mins });
  const hours = Math.floor(mins / 60);
  const rem = mins % 60;
  return t("eta_hours", { hours, mins: rem });
}

function renderUpdate(result) {
  state.lastUpdate = result;
  const status = $("updateStatus");
  const link = $("updateLink");
  status.className = "update-status";
  link.hidden = true;
  if (result.status === "update") {
    status.textContent = t("upd_available", { latest: result.latest });
    status.classList.add("available");
    link.href = result.url || "#";
    link.textContent = t(result.can_self_update ? "update_apply_short" : "update_download");
    link.hidden = false;
  } else if (result.status === "current") {
    status.textContent = t("upd_current", { ver: result.latest || result.current || "" }).trim();
  } else if (result.status === "checking") {
    status.textContent = t("upd_checking");
  } else if (result.status === "error") {
    status.textContent = result.error || t("upd_error");
  } else {
    status.textContent = "";
  }
}

const UPDATE_SKIP_KEY = "azp-skip-update";
const MIGRATE_SKIP_KEY = "azp-skip-migrate";
const WORKERS_KEY = "azp-workers";
const LIMIT_MBPS_KEY = "azp-limit-mbps";
const LAUNCH_OPTS_KEY = "azp-launch-options";

function storage() {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch (err) {
    return null;
  }
}

function loadLaunchOptions() {
  const store = storage();
  if (!store) return;
  try {
    const raw = store.getItem(LAUNCH_OPTS_KEY);
    if (!raw) return;
    const opts = JSON.parse(raw);
    if (!opts || typeof opts !== "object") return;
    if ($("optPopup")) $("optPopup").checked = Boolean(opts.popupwindow);
    if ($("optCustomRes")) $("optCustomRes").checked = Boolean(opts.custom_resolution);
    if ($("optWidth") && opts.width) $("optWidth").value = String(opts.width);
    if ($("optHeight") && opts.height) $("optHeight").value = String(opts.height);
    if ($("optExtraArgs") && typeof opts.extra_args === "string") $("optExtraArgs").value = opts.extra_args;
  } catch (err) {
  }
  syncResInputs();
}

function syncResInputs() {
  const enabled = Boolean($("optCustomRes") && $("optCustomRes").checked);
  if ($("optWidth")) $("optWidth").disabled = !enabled;
  if ($("optHeight")) $("optHeight").disabled = !enabled;
}

function saveLaunchOptions() {
  syncResInputs();
  const store = storage();
  if (!store) return;
  const payload = {
    popupwindow: Boolean($("optPopup") && $("optPopup").checked),
    custom_resolution: Boolean($("optCustomRes") && $("optCustomRes").checked),
    width: Number(($("optWidth") && $("optWidth").value) || 1920),
    height: Number(($("optHeight") && $("optHeight").value) || 1080),
    extra_args: String(($("optExtraArgs") && $("optExtraArgs").value) || "").trim(),
  };
  try {
    store.setItem(LAUNCH_OPTS_KEY, JSON.stringify(payload));
  } catch (err) {
  }
}

function readLaunchOptions() {
  const popup = Boolean($("optPopup") && $("optPopup").checked);
  const customRes = Boolean($("optCustomRes") && $("optCustomRes").checked);
  const extra = String(($("optExtraArgs") && $("optExtraArgs").value) || "").trim();
  if (!popup && !customRes && !extra) return null;
  const opts = {
    popupwindow: popup,
    custom_resolution: customRes,
    extra_args: extra,
  };
  if (customRes) {
    const width = Number(($("optWidth") && $("optWidth").value) || 0);
    const height = Number(($("optHeight") && $("optHeight").value) || 0);
    if (!Number.isInteger(width) || !Number.isInteger(height)
        || width < 640 || width > 7680 || height < 480 || height > 4320) {
      throw new Error(t("err_res_range"));
    }
    opts.width = width;
    opts.height = height;
  }
  return opts;
}

function loadDownloadSettings() {
  const store = storage();
  if (!store) return;
  const savedWorkers = store.getItem(WORKERS_KEY);
  const savedLimit = store.getItem(LIMIT_MBPS_KEY);
  if (savedWorkers !== null && savedWorkers !== "" && $("workers")) {
    $("workers").value = savedWorkers;
  }
  if (savedLimit !== null && savedLimit !== "" && $("limitMbps")) {
    $("limitMbps").value = savedLimit;
  }
}

function saveDownloadSettings() {
  const store = storage();
  if (!store) return;
  const workersVal = ($("workers").value || "").trim();
  const limitVal = ($("limitMbps").value || "").trim();
  if (workersVal !== "") store.setItem(WORKERS_KEY, workersVal);
  if (limitVal !== "") store.setItem(LIMIT_MBPS_KEY, limitVal);
}

function readDownloadOptions() {
  const opts = {};
  const workersRaw = ($("workers").value || "").trim();
  if (workersRaw !== "") {
    const workers = Number(workersRaw);
    if (!Number.isInteger(workers) || workers < 1 || workers > 64) {
      throw new Error(t("err_workers_range"));
    }
    opts.workers = workers;
  }
  const limitRaw = ($("limitMbps").value || "").trim();
  if (limitRaw !== "") {
    const limit = Number(limitRaw);
    if (!Number.isFinite(limit) || limit < 0 || limit > 10000) {
      throw new Error(t("err_limit_range"));
    }
    opts.limit_mbps = limit;
  }
  return opts;
}

function escapeRegExp(text) {
  return String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function sanitizePathText(text) {
  let out = String(text ?? "");
  if (state.userHome) {
    const normalized = String(state.userHome).replace(/[\\/]+$/, "");
    const m = normalized.match(/^(.*[\\/])([^\\/]+)$/);
    if (m) {
      const parentWin = m[1].replace(/\//g, "\\");
      const parentPosix = m[1].replace(/\\/g, "/");
      const homeWin = normalized.replace(/\//g, "\\");
      const homePosix = normalized.replace(/\\/g, "/");
      out = out.replace(new RegExp(escapeRegExp(homeWin), "gi"), `${parentWin}<USER>`);
      out = out.replace(new RegExp(escapeRegExp(homePosix), "gi"), `${parentPosix}<USER>`);
    }
  }
  out = out.replace(
    /([A-Za-z]:[\\/]+Users[\\/]+)([^\\/\r\n"'`<>|，。；：、（）()[\]]+)/gi,
    "$1<USER>",
  );
  out = out.replace(
    /((?:^|[\s"'(\[=:])[\\/]+Users[\\/]+)([^\\/\r\n"'`<>|，。；：、（）()[\]]+)/gi,
    "$1<USER>",
  );
  out = out.replace(/([?&]token=)[^\s&"']+/gi, "$1<REDACTED>");
  return out;
}

function buildDiagnosticReport() {
  const lines = [
    "=== azurpromilia-switcher 诊断报告 ===",
    `版本：${state.version || "未知"}`,
    `时间：${new Date().toISOString()}`,
    `当前路线：源区=${state.base || "未选择"} -> 目标区=${state.target || "未选择"}`,
  ];
  const customDir = ($("targetDir").value || "").trim();
  if (customDir) lines.push(`目标目录输入：${customDir}`);
  const workersVal = ($("workers").value || "").trim() || "16";
  const limitVal = ($("limitMbps").value || "").trim() || "0";
  lines.push(`下载设置：并发=${workersVal}，限速=${limitVal} MB/s`);

  lines.push("", "[客户端摘要]");
  if (state.installs.length) {
    for (const item of state.installs) {
      const status = item.installed ? "游戏已安装" : item.root ? "启动器已安装" : "未安装";
      lines.push(
        `- ${item.label || item.key || "未知"} (${item.key || "-"}) | ${status}`
        + ` | root=${item.root || "无"} | game=${item.game || "无"}`,
      );
    }
  } else {
    lines.push("- 未检测到客户端");
  }

  lines.push("", "[环境检查摘要]");
  if (state.lastPlan) {
    const p = state.lastPlan;
    if (p.stats) {
      lines.push(
        `- 计划摘要：硬链接 ${Number(p.stats.link_files || 0)}，已就绪 ${Number(p.stats.ready_files || 0)}`
        + `，需下载 ${Number(p.stats.download_files || 0)} (${gib(p.stats.download_bytes)})`,
      );
    }
    const envItems = p.env || [];
    if (envItems.length) {
      for (const item of envItems) {
        lines.push(`- [${item.status}] ${item.name}: ${item.detail || item.status}`);
      }
    } else {
      lines.push("- 无环境检查项");
    }
  } else {
    lines.push("- 未计算计划");
  }

  const logText = ($("log").textContent || "").trim();
  lines.push("", "[最近日志]", logText || "（无日志）");
  return sanitizePathText(lines.join("\n"));
}

const REPO_URL = "https://github.com/username-1234567/azurpromilia-switcher";
const MAX_FEEDBACK_URL_LEN = 5500;

function buildFeedbackUrl(opts = {}) {
  const kind = opts.kind || "bug";
  if (kind === "discussion") {
    return { url: `${REPO_URL}/discussions`, diagCopiedNeeded: false, fullDiag: "" };
  }
  const summary = sanitizePathText((opts.summary || "").trim());
  const body = sanitizePathText((opts.body || "").trim());
  const includeDiag = Boolean(opts.includeDiag);

  if (kind === "feature") {
    const params = new URLSearchParams();
    params.set("template", "feature_request.yml");
    if (summary) {
      params.set("title", `[Feature] ${summary}`);
      params.set("summary", summary);
    }
    if (body) params.set("extra", body);
    return {
      url: `${REPO_URL}/issues/new?${params.toString()}`,
      diagCopiedNeeded: false,
      fullDiag: "",
    };
  }

  const fullDiag = includeDiag ? buildDiagnosticReport() : "";
  const makeUrl = (logsText) => {
    const params = new URLSearchParams();
    params.set("template", "bug_report.yml");
    if (summary) params.set("title", `[Bug] ${summary}`);
    if (state.version) params.set("version", `azp ${state.version}`);
    if (body) params.set("steps", body);
    if (logsText) params.set("logs", logsText);
    return `${REPO_URL}/issues/new?${params.toString()}`;
  };

  if (!includeDiag) {
    return { url: makeUrl(""), diagCopiedNeeded: false, fullDiag: "" };
  }
  const direct = makeUrl(fullDiag);
  if (direct.length <= MAX_FEEDBACK_URL_LEN) {
    return { url: direct, diagCopiedNeeded: false, fullDiag };
  }
  const placeholder = "（诊断报告较长，已复制到剪贴板，请按 Ctrl+V 粘贴；如未复制，点「复制诊断信息」）";
  return { url: makeUrl(placeholder), diagCopiedNeeded: true, fullDiag };
}

function syncFeedbackFields() {
  const kind = $("fbKind") ? $("fbKind").value : "bug";
  const isDiscussion = kind === "discussion";
  const isBug = kind === "bug";
  if ($("fbSummaryRow")) $("fbSummaryRow").hidden = isDiscussion;
  if ($("fbBodyRow")) $("fbBodyRow").hidden = isDiscussion;
  if ($("fbDiagRow")) $("fbDiagRow").hidden = !isBug;
  if ($("fbSubmit")) {
    $("fbSubmit").textContent = t(isDiscussion ? "fb_open_discussion" : "fb_submit");
  }
}

function openFeedbackDialog() {
  const dlg = $("feedbackDlg");
  if (!dlg || typeof dlg.showModal !== "function") {
    const built = buildFeedbackUrl({ kind: "bug", includeDiag: true });
    if (built.diagCopiedNeeded) copyDiagnosticReport();
    if (typeof window !== "undefined" && typeof window.open === "function") {
      window.open(built.url, "_blank", "noopener");
    }
    return;
  }
  syncFeedbackFields();
  dlg.showModal();
  if ($("fbKind")) $("fbKind").focus();
}

async function submitFeedback() {
  const kind = $("fbKind") ? $("fbKind").value : "bug";
  const summary = $("fbSummary") ? $("fbSummary").value : "";
  const body = $("fbBody") ? $("fbBody").value : "";
  const includeDiag = $("fbIncludeDiag") ? Boolean($("fbIncludeDiag").checked) : false;
  const built = buildFeedbackUrl({ kind, summary, body, includeDiag });

  if (built.diagCopiedNeeded) {
    await copyDiagnosticReport();
    toast(t("fb_diag_copied_toast"), "ok");
  }
  if (typeof window !== "undefined" && typeof window.open === "function") {
    window.open(built.url, "_blank", "noopener");
  }
  const dlg = $("feedbackDlg");
  if (dlg && typeof dlg.close === "function") dlg.close("submitted");
}

function downloadDiagnosticFile(text) {
  if (typeof Blob === "undefined" || typeof URL === "undefined"
      || typeof URL.createObjectURL !== "function") {
    return false;
  }
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "azp-diagnostic.txt";
  if (document.body && typeof document.body.appendChild === "function") {
    document.body.appendChild(a);
    if (typeof a.click === "function") a.click();
    if (typeof a.remove === "function") a.remove();
  }
  setTimeout(() => {
    if (typeof URL.revokeObjectURL === "function") URL.revokeObjectURL(url);
  }, 1000);
  return true;
}

async function copyDiagnosticReport() {
  const report = buildDiagnosticReport();
  if (typeof navigator !== "undefined" && navigator.clipboard
      && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(report);
      toast(t("diag_copied_toast"), "ok");
      log(t("diag_copied_log"));
      return "clipboard";
    } catch (err) {
    }
  }
  try {
    if (document.body && typeof document.body.appendChild === "function"
        && typeof document.execCommand === "function") {
      const ta = document.createElement("textarea");
      ta.value = report;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const copied = document.execCommand("copy");
      if (typeof ta.remove === "function") ta.remove();
      if (copied) {
        toast(t("diag_copied_toast"), "ok");
        log(t("diag_copied_log"));
        return "execCommand";
      }
    }
  } catch (err) {
  }
  if (downloadDiagnosticFile(report)) {
    toast(t("diag_download_toast"), "ok");
    log(t("diag_download_log"));
    return "download";
  }
  toast(t("diag_copy_fail_toast"), "fail");
  log(t("diag_copy_fail_log"));
  return "failed";
}

async function pickDir(inputId, btnId, opts = {}) {
  const input = $(inputId);
  const btn = $(btnId);
  const initial = (input.value || "").trim() || opts.fallbackInitial || "";
  if (btn) btn.disabled = true;
  try {
    const r = await call("/api/pick-dir", { initial, title: opts.title || t("pick_folder_title") });
    if (r.cancelled || !r.path) return;
    input.value = r.path;
    if (typeof opts.onPicked === "function") opts.onPicked(r.path);
    log(t("pick_done_log", { path: r.path }));
  } catch (err) {
    log(t("pick_fail", { error: err.message }));
    toast(t("pick_fail", { error: err.message }), "fail");
  } finally {
    if (btn) btn.disabled = false;
  }
}

let _updatePollTimer = null;
let _updateApplying = false;
let _updateLocked = false;
let _closeLifecycleStream = null;

function _stopUpdatePoll() {
  if (_updatePollTimer) {
    clearTimeout(_updatePollTimer);
    _updatePollTimer = null;
  }
}

function _configureUpdateDialogIdle(result) {
  const canAuto = Boolean(result && result.can_self_update);
  const sizeText = canAuto && Number(result.asset_size) > 0 ? `（${formatBytes(result.asset_size)}）` : "";
  $("updateBody").textContent = t(canAuto ? "dlg_update_body_auto" : "dlg_update_body", {
    current: (result && result.current) || t("unknown"),
    latest: (result && result.latest) || "",
    size: sizeText,
  });
  const box = $("updateProgress");
  box.hidden = true;
  box.className = "update-progress";
  $("updateStage").textContent = "";
  $("updateMeta").textContent = "";
  $("updateFill").style.width = "0%";
  const errEl = $("updateError");
  errEl.hidden = true;
  errEl.textContent = "";

  $("updateSkip").hidden = false;
  $("updateSkip").disabled = false;
  $("updateLater").hidden = false;
  $("updateLater").disabled = false;
  $("updateCancelApply").hidden = true;
  $("updateCancelApply").disabled = false;

  const dlBtn = $("updateDownload");
  const applyBtn = $("updateApply");
  dlBtn.hidden = false;
  dlBtn.disabled = false;
  if (canAuto) {
    dlBtn.className = "ghost";
    dlBtn.textContent = t("dlg_update_manual");
    applyBtn.hidden = false;
    applyBtn.disabled = false;
    applyBtn.textContent = t("dlg_update_apply");
  } else {
    dlBtn.className = "primary";
    dlBtn.textContent = t("dlg_update_download");
    applyBtn.hidden = true;
  }
}

function renderSelfUpdateProgress(snap) {
  const st = (snap && snap.status) || "idle";
  const box = $("updateProgress");
  const trackEl = $("updateProgressBar");
  const stageEl = $("updateStage");
  const metaEl = $("updateMeta");
  const fillEl = $("updateFill");
  const errEl = $("updateError");
  const skipBtn = $("updateSkip");
  const laterBtn = $("updateLater");
  const cancelBtn = $("updateCancelApply");
  const dlBtn = $("updateDownload");
  const applyBtn = $("updateApply");

  box.hidden = false;
  box.className = "update-progress";
  errEl.hidden = true;
  errEl.textContent = "";

  const active = ["preparing", "downloading", "verifying", "replacing", "restarting"].includes(st);
  const cancellable = ["preparing", "downloading", "verifying"].includes(st);
  _updateApplying = active;
  _updateLocked = ["replacing", "restarting", "restarted"].includes(st);

  if (st === "downloading") {
    stageEl.textContent = t("upd_stage_downloading");
    const dl = Number(snap.downloaded || 0);
    const total = Number(snap.total || 0);
    const pct = total > 0 ? Math.min(100, Math.max(0, Number(snap.pct || (dl * 100 / total)))) : 0;
    const speed = formatSpeed(snap.speed);
    if (total > 0) {
      fillEl.style.width = `${pct.toFixed(1)}%`;
      metaEl.textContent = `${pct.toFixed(0)}% · ${formatBytes(dl)} / ${formatBytes(total)}${speed ? ` · ${speed}` : ""}`;
      if (trackEl) {
        trackEl.setAttribute("aria-valuenow", String(Math.round(pct)));
        trackEl.setAttribute("aria-valuetext", metaEl.textContent);
      }
    } else {
      box.classList.add("is-indeterminate");
      metaEl.textContent = dl > 0 ? `${formatBytes(dl)}${speed ? ` · ${speed}` : ""}` : "";
      if (trackEl) {
        if (typeof trackEl.removeAttribute === "function") trackEl.removeAttribute("aria-valuenow");
        trackEl.setAttribute("aria-valuetext", stageEl.textContent);
      }
    }
  } else if (st === "preparing" || st === "verifying" || st === "replacing" || st === "restarting") {
    stageEl.textContent = t(`upd_stage_${st}`);
    metaEl.textContent = "";
    box.classList.add("is-indeterminate");
    fillEl.style.width = "";
    if (trackEl) {
      if (typeof trackEl.removeAttribute === "function") trackEl.removeAttribute("aria-valuenow");
      trackEl.setAttribute("aria-valuetext", stageEl.textContent);
    }
  } else if (st === "restarted") {
    box.classList.add("is-done");
    stageEl.textContent = t(snap.handoff_url ? "upd_stage_restarted" : "upd_stage_restarted_tab");
    metaEl.textContent = "100%";
    fillEl.style.width = "100%";
    if (trackEl) {
      trackEl.setAttribute("aria-valuenow", "100");
      trackEl.setAttribute("aria-valuetext", "100%");
    }
  } else if (st === "cancelled") {
    stageEl.textContent = t("upd_stage_cancelled");
    metaEl.textContent = "";
    fillEl.style.width = "0%";
    if (trackEl) {
      trackEl.setAttribute("aria-valuenow", "0");
      trackEl.setAttribute("aria-valuetext", stageEl.textContent);
    }
  } else if (st === "error") {
    box.classList.add("is-error");
    stageEl.textContent = t("upd_stage_error");
    metaEl.textContent = "";
    fillEl.style.width = "100%";
    errEl.textContent = snap.error || t("upd_stage_error");
    errEl.hidden = false;
    if (trackEl) {
      trackEl.setAttribute("aria-valuenow", "0");
      trackEl.setAttribute("aria-valuetext", errEl.textContent);
    }
  }

  if (active) {
    skipBtn.hidden = true;
    laterBtn.hidden = true;
    dlBtn.hidden = true;
    applyBtn.hidden = true;
    cancelBtn.hidden = !cancellable;
    if (!cancelBtn.disabled) cancelBtn.textContent = t("dlg_update_cancel");
    cancelBtn.disabled = !cancellable || cancelBtn.disabled;
  } else if (st === "restarted") {
    skipBtn.hidden = true;
    laterBtn.hidden = true;
    cancelBtn.hidden = true;
    dlBtn.hidden = true;
    applyBtn.hidden = true;
  } else {
    skipBtn.hidden = false;
    laterBtn.hidden = false;
    cancelBtn.hidden = true;
    cancelBtn.disabled = false;
    cancelBtn.textContent = t("dlg_update_cancel");
    dlBtn.hidden = false;
    dlBtn.className = "ghost";
    dlBtn.textContent = t("dlg_update_manual");
    applyBtn.hidden = false;
    applyBtn.disabled = false;
    applyBtn.textContent = st === "error" ? t("dlg_update_retry") : t("dlg_update_apply");
  }
}

async function pollSelfUpdate() {
  _stopUpdatePoll();
  try {
    const snap = await call("/api/update-progress");
    renderSelfUpdateProgress(snap);
    if (["preparing", "downloading", "verifying", "replacing", "restarting"].includes(snap.status)) {
      _updatePollTimer = setTimeout(pollSelfUpdate, 250);
      return;
    }
    if (snap.status === "restarted") {
      if (typeof _closeLifecycleStream === "function") _closeLifecycleStream();
      if (snap.handoff_url && typeof window !== "undefined" && window.location
          && typeof window.location.replace === "function") {
        setTimeout(() => { window.location.replace(snap.handoff_url); }, 350);
      }
    }
  } catch (err) {
    if (_updateLocked) {
      // 旧服务已进入退出阶段，停止报错干扰
      return;
    }
    renderSelfUpdateProgress({ status: "error", error: err.message });
  }
}

async function startSelfUpdate() {
  if (_updateApplying) return;
  _stopUpdatePoll();
  renderSelfUpdateProgress({ status: "preparing" });
  try {
    const snap = await call("/api/update-apply");
    renderSelfUpdateProgress(snap);
    if (["preparing", "downloading", "verifying", "replacing", "restarting"].includes(snap.status)) {
      _updatePollTimer = setTimeout(pollSelfUpdate, 250);
    }
  } catch (err) {
    renderSelfUpdateProgress({ status: "error", error: err.message });
  }
}

async function cancelSelfUpdate() {
  const btn = $("updateCancelApply");
  btn.disabled = true;
  btn.textContent = t("btn_cancelling");
  try {
    await call("/api/update-cancel");
  } catch (err) {
    btn.disabled = false;
    btn.textContent = t("dlg_update_cancel");
  }
}

function openUpdateDialog(result, opts = {}) {
  if (!result || !result.latest) return;
  const force = Boolean(opts.force);
  const store = storage();
  if (!force) {
    if (state.updatePrompted) return;
    state.updatePrompted = true;
    if (store && store.getItem(UPDATE_SKIP_KEY) === result.latest) return;
  }
  const dlg = $("updateDlg");
  if (!dlg || typeof dlg.showModal !== "function") return;
  if (dlg.open) {
    if (!_updateApplying && !_updateLocked) _configureUpdateDialogIdle(result);
    return;
  }
  _stopUpdatePoll();
  _updateApplying = false;
  _updateLocked = false;
  _configureUpdateDialogIdle(result);
  dlg.returnValue = "";
  dlg.addEventListener("close", () => {
    _stopUpdatePoll();
    if (dlg.returnValue === "download" && result.url) {
      window.open(result.url, "_blank", "noopener");
    } else if (dlg.returnValue === "skip" && store) {
      store.setItem(UPDATE_SKIP_KEY, result.latest);
      log(t("upd_skipped_log", { ver: result.latest }));
    }
  }, { once: true });
  dlg.showModal();
  if (result.can_self_update) {
    $("updateApply").focus();
  } else {
    $("updateDownload").focus();
  }
}

// 启动时自动检查发现新版本：弹窗提示，每次启动最多一次；用户跳过的版本不再提示。
function promptUpdate(result) {
  openUpdateDialog(result, { force: false });
}

async function refreshUpdate(attempt = 0) {
  try {
    const result = await call("/api/update-status");
    renderUpdate(result);
    if (result.status === "update") {
      promptUpdate(result);
    } else if ((result.status === "checking" || result.status === "idle") && attempt < 10) {
      setTimeout(() => refreshUpdate(attempt + 1), 800);
    }
  } catch (err) {
  }
}

async function checkUpdate() {
  const button = $("updateCheck");
  button.disabled = true;
  renderUpdate({ status: "checking" });
  try {
    const res = await call("/api/update-check");
    renderUpdate(res);
    if (res && res.status === "update") {
      openUpdateDialog(res, { force: true });
    }
  } catch (err) {
    renderUpdate({ status: "error", error: err.message });
  } finally {
    button.disabled = false;
  }
}

// 自定义确认框；环境不支持 <dialog> 时退回浏览器原生 confirm。
function ask(message, opts = {}) {
  const dlg = $("confirmDlg");
  if (!dlg || typeof dlg.showModal !== "function") {
    return Promise.resolve(confirm(opts.title ? `${opts.title}\n\n${message}` : message));
  }
  if (dlg.open && typeof dlg.close === "function") {
    dlg.close("cancel");
  }
  $("confirmTitle").textContent = opts.title || t("dlg_confirm_title");
  $("confirmBody").textContent = message;
  const ok = $("confirmOk");
  ok.textContent = opts.okText || t("dlg_ok");
  ok.className = opts.danger ? "danger" : "primary";
  return new Promise((resolve) => {
    dlg.returnValue = "";
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok"), { once: true });
    dlg.showModal();
    (opts.danger ? $("confirmCancel") : ok).focus();
  });
}

function toast(text, kind = "") {
  const box = $("toasts");
  if (!box || typeof box.appendChild !== "function") return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = text;
  box.appendChild(el);
  setTimeout(() => {
    el.classList.add("out");
    setTimeout(() => el.remove(), 300);
  }, 4500);
}

function regionGroup(key) {
  if (key === "cn" || key === "bili") return "cn";
  if (key === "global" || key === "jp") return key;
  return "other";
}

function findBaseInstall() {
  if (!state.base) return null;
  const exact = state.installs.find((x) => x.key === state.base && x.installed);
  if (exact) return exact;
  if (state.base === "cn" || state.base === "bili") {
    const cnInstalled = state.installs.filter((x) => (x.key === "cn" || x.key === "bili") && x.installed);
    if (cnInstalled.length === 1) return cnInstalled[0];
  }
  return null;
}

function renderRoute() {
  const src = findBaseInstall() || state.installs.find((x) => x.key === state.base);
  const tgt = state.installs.find((x) => x.key === state.target);
  const srcNode = $("routeSource");
  const tgtNode = $("routeTarget");
  srcNode.dataset.region = src ? regionGroup(src.key) : "";
  srcNode.dataset.empty = src ? "" : "1";
  $("routeSourceName").textContent = src ? regionLabel(src.key, src.label) : t("unselected");
  $("routeSourcePath").textContent = src ? (src.game || src.root || "") : t("route_source_empty");
  tgtNode.dataset.region = tgt ? regionGroup(tgt.key) : "";
  tgtNode.dataset.empty = tgt ? "" : "1";
  $("routeTargetName").textContent = tgt ? regionLabel(tgt.key, tgt.label) : t("unselected");
  const custom = ($("targetDir").value || "").trim();
  const planned = state.lastPlan && state.lastPlan.target ? state.lastPlan.target.dir : "";
  $("routeTargetPath").textContent = tgt
    ? (custom || planned || state.defaults[tgt.key] || t("route_target_default"))
    : t("route_target_empty");
}

function updateSteps() {
  $("step1").dataset.state = state.base ? "done" : "current";
  $("step2").dataset.state = state.lastPlan ? "done" : state.base ? "current" : "";
  $("planPanel").dataset.state = state.lastPlan && state.lastPlan.env_ok && state.planId ? "current" : "";
}

function setBusy(busy) {
  $("route").dataset.busy = busy ? "1" : "";
  syncLaunchState();
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function renderCards() {
  const box = $("cards");
  box.innerHTML = "";
  if (!state.installs.length) {
    box.innerHTML = `<p class="empty">${escapeHtml(t("no_launcher_empty"))}</p>`;
    return;
  }
  const cnCardCount = state.installs.filter((x) => x.key === "cn" || x.key === "bili").length;
  for (const item of state.installs) {
    const group = item.key === "bili" ? "cn" : item.key;
    const active = group === "cn" && cnCardCount <= 1
      ? state.base === "cn" || state.base === "bili"
      : state.base === item.key;
    const card = document.createElement("article");
    card.className = "card" + (active ? " active" : "") + (item.root ? "" : " missing");
    card.dataset.region = regionGroup(item.key);
    const status = item.installed ? t("status_installed")
      : item.root ? t("status_launcher_only") : t("status_not_installed");
    const installer = !item.root && item.installer
      ? `<button class="ghost">${escapeHtml(t("open_installer"))}</button>`
      : "";
    const home = !item.root && !item.installer && item.homepage
      ? `<button class="ghost">${escapeHtml(t("open_homepage"))}</button>`
      : "";
    const currentChannel = state.channel ? state.channel.current : null;
    const variants = (item.variants || []).map((v) => (
      `<button class="seg${currentChannel === v.server ? " on" : ""}" data-key="${escapeHtml(v.key)}" data-server="${escapeHtml(v.server)}"${state.gameRunning || state.launching || state.stopping ? " disabled" : ""}>${escapeHtml(channelLabel(v.server, v.label))}</button>`
    )).join("");
    let channelHint = "";
    if (item.variants && item.variants.length && state.channel) {
      const src = state.channel.sources || {};
      const lch = state.channel.launchers || {};
      const offStatus = src.official ? t("ready_short") : (lch.official ? t("fetchable_short") : t("missing_short"));
      const biliStatus = src.bilibili ? t("ready_short") : (lch.bilibili ? t("fetchable_short") : t("missing_short"));
      channelHint = `<p class="hint">${escapeHtml(t("channel_line", {
        current: channelLabel(state.channel.current, state.channel.current_label),
        off: offStatus,
        bili: biliStatus,
      }))}</p>`;
      if (state.channel.consistent === false && state.channel.mismatch) {
        channelHint += `<p class="hint warn-text">${escapeHtml(state.channel.mismatch)}</p>`;
      }
    }
    const label = regionLabel(item.key, item.label);
    card.innerHTML = `
      <div class="card-head">
        <strong>${escapeHtml(label)}</strong>
        <span class="pill ${item.installed ? "ok" : "warn"}">${escapeHtml(status)}</span>
      </div>
      ${variants ? `<div class="segmented">${variants}</div>` : ""}
      <p class="path">${escapeHtml(item.game || item.root || t("launcher_not_installed"))}</p>
      ${channelHint}
      <div class="card-foot">
        <button class="ghost" ${item.installed && !active ? "" : "disabled"}>${escapeHtml(active ? t("current_source") : t("use_as_source"))}</button>
        ${installer}${home}
      </div>`;
    card.querySelector(".card-foot button").addEventListener("click", () => {
      if (!item.installed) return;
      invalidatePlan();
      state.base = item.key;
      renderCards();
      renderTargets();
      log(t("source_selected_log", { label }));
    });
    const actionBtn = card.querySelectorAll(".card-foot button")[1];
    if (actionBtn) {
      actionBtn.addEventListener("click", () => {
        if (item.installer) openInstaller(item.installer);
        else openHomepage(item.homepage);
      });
    }
    card.querySelectorAll(".seg").forEach((btn) => {
      btn.addEventListener("click", () => switchChannel(btn.dataset.server));
    });
    box.appendChild(card);
  }
  renderRoute();
  updateSteps();
}

async function loadChannelInfo() {
  const item = state.installs.find(
    (x) => x.installed && (x.key === "cn" || x.key === "bili") && x.game);
  if (!item) {
    state.channel = null;
    return;
  }
  try {
    state.channel = await call("/api/channel-info", { target: item.game });
  } catch (err) {
    state.channel = null;
    log(t("channel_load_fail", { error: err.message }));
  }
}

function cnSourcesDirLabel() {
  return state.dataDir ? `${state.dataDir}\\cn_sources` : "cn_sources";
}

async function switchChannel(to) {
  if (!await ensureGameNotRunning()) return;
  const info = state.channel;
  if (!info || !info.current) {
    log(t("channel_unknown_log"));
    return;
  }
  if (info.current === to && info.consistent !== false) return;
  const labels = info.labels || {};
  const fromLabel = channelLabel(info.current, labels[info.current] || info.current);
  const toLabel = channelLabel(to, labels[to] || to);
  const hasSource = Boolean(info.sources && info.sources[to]);
  const hasLauncher = Boolean(info.launchers && info.launchers[to]);
  if (!hasSource && !hasLauncher) {
    if (to === "bilibili") {
      $("maintHint").innerHTML = t("channel_missing_bili_html");
      log(t("channel_missing_bili_log"));
    } else {
      log(t("channel_missing_other_log", { label: toLabel, dir: cnSourcesDirLabel() }));
    }
    return;
  }
  const repairing = info.consistent === false;
  const fetchMissing = !hasSource && hasLauncher;
  const text = fetchMissing
    ? t("channel_fetch_switch_warn", { from: fromLabel, to: toLabel })
    : (repairing
      ? t("channel_repair_warn", { to: toLabel })
      : t("channel_switch_warn", { from: fromLabel, to: toLabel }));
  return runMaint(
    "channel-switch",
    t(repairing && !fetchMissing ? "channel_repair_title" : "channel_switch_title"),
    text,
    { from: info.current, to, fetch_missing: fetchMissing, target: info.target || "" },
  );
}

function renderTargets() {
  const select = $("target");
  const prevTarget = state.target || select.value || "";
  select.innerHTML = "";
  const baseGroup = state.base === "bili" ? "cn" : state.base;
  const available = [];
  for (const item of state.installs) {
    if (!item.key || item.key === "bili"
        || item.key === baseGroup || item.kind === "unknown") continue;
    const option = document.createElement("option");
    option.value = item.key;
    const label = regionLabel(item.key, item.label);
    option.textContent = item.installed
      ? t("opt_installed", { label })
      : item.root ? t("opt_launcher_only", { label }) : t("opt_need_launcher", { label });
    select.appendChild(option);
    available.push(item.key);
  }
  if (!select.options.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = t("no_other_region");
    select.appendChild(option);
  }
  if (prevTarget && available.includes(prevTarget)) {
    select.value = prevTarget;
    state.target = prevTarget;
  } else {
    state.target = select.value;
    if (available.length && prevTarget && prevTarget !== state.target) {
      invalidatePlan();
    }
  }
  updateTargetHint();
  select.onchange = () => {
    invalidatePlan();
    state.target = select.value;
    updateTargetHint();
  };
}

function canRunPlan() {
  const locked = Boolean(state.gameRunning || state.launching || state.stopping);
  const busy = Boolean($("route").dataset.busy);
  return Boolean(state.planId && state.lastPlan && state.lastPlan.env_ok && !locked && !busy);
}

function canCalc() {
  const locked = Boolean(state.gameRunning || state.launching || state.stopping);
  const busy = Boolean($("route").dataset.busy);
  if (locked || busy) return false;
  if (!state.installs.length) return true;
  const item = state.installs.find((x) => x.key === state.target);
  return Boolean(item && item.root);
}

function updateTargetHint() {
  const dir = state.defaults[state.target] || "";
  const item = state.installs.find((x) => x.key === state.target);
  $("targetDir").placeholder = dir || t("target_dir_ph");
  renderRoute();
  if (!item || !item.root) {
    $("targetHint").textContent = item
      ? t("target_no_launcher", { label: regionLabel(item.key, item.label) })
      : t("target_no_available");
    $("calc").disabled = true;
    return;
  }
  $("calc").disabled = !canCalc();
  $("targetHint").textContent = item.installed
    ? t("target_has_client", { game: item.game })
    : t("target_launcher_only");
}

async function detect() {
  $("conn").textContent = t("conn_detecting");
  $("conn").className = "badge";
  $("refresh").disabled = true;
  try {
    const data = await call("/api/detect");
    if (data.version) state.version = data.version;
    if (data.user_home) state.userHome = data.user_home;
    if (data.data_dir) state.dataDir = data.data_dir;
    state.installs = data.installs || [];
    state.defaults = data.defaults || {};
    const activeBase = findBaseInstall();
    if (activeBase) {
      state.base = activeBase.key;
    } else {
      const first = state.installs.find((x) => x.installed);
      state.base = first ? first.key : "";
    }
    await loadChannelInfo();
    renderCards();
    renderTargets();
    renderMaintDirs();
    renderLaunchOptions();
    refreshLaunchStatus();
    refreshRegions();
    const launchers = state.installs.filter((x) => x.root);
    $("conn").textContent = t("conn_found", { count: launchers.length });
    $("conn").className = "badge ok";
    log(t("detect_done_log", {
      list: launchers.map((x) => regionLabel(x.key, x.label)).join("、") || t("detect_none"),
    }));
    renderVersionChanges(data.version_changes || []);
    if (data.active_job && data.active_job.id && !state.jobId) {
      attachActiveJob(data.active_job);
    }
    if (data.legacy_out) {
      promptLegacyMigration(data.legacy_out, data.data_dir || "");
    }
  } catch (err) {
    $("conn").textContent = t("conn_failed");
    $("conn").className = "badge fail";
    $("cards").innerHTML = `<p class="empty">${escapeHtml(t("detect_failed_empty", { error: err.message }))}</p>`;
    log(t("detect_fail_log", { error: err.message }));
  } finally {
    $("refresh").disabled = false;
  }
}

async function promptLegacyMigration(legacyOut, dataDir) {
  if (!legacyOut || state.migratePrompted) return;
  const store = storage();
  if (store && store.getItem(MIGRATE_SKIP_KEY) === legacyOut) return;
  state.migratePrompted = true;
  const ok = await ask(
    t("migrate_body", { legacy: legacyOut, dest: dataDir }),
    { title: t("migrate_title"), okText: t("migrate_ok") },
  );
  if (!ok) {
    if (store) store.setItem(MIGRATE_SKIP_KEY, legacyOut);
    return;
  }
  log(t("migrate_running_log"));
  toast(t("migrate_running_toast"));
  try {
    const r = await call("/api/migrate-out");
    const extra = r.skipped ? t("migrate_skipped_part", { count: r.skipped }) : "";
    const msg = t("migrate_done_log", { moved: r.moved, extra, dest: r.dest });
    log(msg);
    if (r.errors && r.errors.length) {
      log(t("migrate_err_log", { count: r.errors.length, errors: r.errors.slice(0, 3).join("；") }));
      toast(t("migrate_err_toast", { count: r.errors.length }), "fail");
    } else {
      toast(t("migrate_ok_toast", { moved: r.moved }), "ok");
    }
    await detect();
  } catch (err) {
    log(t("migrate_fail_log", { error: err.message }));
    toast(t("migrate_fail_toast", { error: err.message }), "fail");
  }
}

async function openDataDir() {
  try {
    const r = await call("/api/open-data-dir");
    log(t("open_data_dir_log", { path: r.path }));
  } catch (err) {
    log(t("open_data_dir_fail_log", { error: err.message }));
    toast(t("open_fail_toast", { error: err.message }), "fail");
  }
}

async function addLauncher() {
  const input = $("launcherPath");
  const path = input.value.trim();
  if (!path) {
    log(t("launcher_path_empty"));
    return;
  }
  $("addLauncher").disabled = true;
  try {
    const r = await call("/api/add-launcher", { path });
    input.value = "";
    log(t("launcher_added_log", { path: r.launcher }));
    await detect();
  } catch (err) {
    log(t("launcher_add_fail", { error: err.message }));
  } finally {
    $("addLauncher").disabled = false;
  }
}

function renderStats(stats) {
  const n = (v) => Number(v || 0);
  const hasReuse = n(stats.reuse_files) > 0 || n(stats.reuse_bytes) > 0;
  const items = [
    [t("stat_link"), gib(stats.link_bytes), t("stat_files", { count: n(stats.link_files).toLocaleString() }), ""],
    ...(hasReuse ? [[t("stat_reuse"), gib(stats.reuse_bytes), t("stat_files", { count: n(stats.reuse_files).toLocaleString() }), ""]] : []),
    [t("stat_ready"), gib(stats.ready_bytes), t("stat_files", { count: n(stats.ready_files).toLocaleString() }), ""],
    [t("stat_download"), gib(stats.download_bytes), t("stat_files", { count: n(stats.download_files).toLocaleString() }), "key"],
    [t("stat_added"), gib(stats.download_bytes), t("stat_full_install", { size: gib(stats.total_bytes) }), ""],
  ];
  const parts = [
    ["c-link", t("stat_link"), n(stats.link_bytes)],
    ...(hasReuse ? [["c-reuse", t("stat_reuse"), n(stats.reuse_bytes)]] : []),
    ["c-ready", t("stat_ready"), n(stats.ready_bytes)],
    ["c-download", t("stat_download"), n(stats.download_bytes)],
  ];
  const sum = parts.reduce((acc, p) => acc + p[2], 0);
  const pct = (v) => (sum ? (v / sum) * 100 : 0);
  const fmtPct = (v) => {
    const p = pct(v);
    if (v > 0 && p < 0.1) return "<0.1%";
    return `${p.toFixed(1)}%`;
  };
  const compSummary = parts.map(([, name, v]) => `${name} ${fmtPct(v)}`).join("，");
  const compAria = `${t("stat_composition_aria")}：${compSummary}`;
  const composition = sum ? `
    <div class="composition">
      <div class="composition-bar" role="img" aria-label="${escapeHtml(compAria)}">
        ${parts.filter((p) => p[2] > 0).map(([cls, name, v]) =>
          `<span class="${cls}" style="flex:${pct(v).toFixed(3)} 1 0" title="${escapeHtml(name)} ${fmtPct(v)}"></span>`).join("")}
      </div>
      <div class="composition-legend">
        ${parts.map(([cls, name, v]) => `<span><i class="${cls}" aria-hidden="true"></i>${escapeHtml(name)}<b>${escapeHtml(fmtPct(v))}</b></span>`).join("")}
      </div>
    </div>` : "";
  $("stats").innerHTML = composition + `<div class="stat-grid">${items.map(([name, value, note, cls]) => `
    <div class="stat ${cls}">
      <span>${escapeHtml(name)}</span>
      <strong>${escapeHtml(value)}</strong>
      <em>${escapeHtml(note)}</em>
    </div>`).join("")}</div>`;
}

function invalidatePlan() {
  if (!state.planId && !state.lastPlan) return;
  state.planId = "";
  state.lastPlan = null;
  $("run").disabled = true;
  $("planPanel").hidden = true;
  $("envPanel").hidden = true;
  updateSteps();
}

function resetCalc() {
  $("calc").disabled = !canCalc();
  $("calc").textContent = t("calc_plan");
}

function showPlanError(message) {
  $("planPanel").hidden = false;
  $("envPanel").hidden = true;
  $("planBadge").textContent = t("plan_calc_fail");
  $("planBadge").className = "badge fail";
  $("notes").innerHTML = `<li>${escapeHtml(message)}</li>`;
  $("run").disabled = true;
  setBusy(false);
  setMaintDisabled(false);
  setProgressState({
    visible: true,
    status: "error",
    pct: 0,
    indeterminate: false,
    phase: t("plan_calc_fail"),
    meta: "",
    msg: `${t("plan_calc_fail")}：${message}`,
    cancellable: false,
    instant: true,
  });
  resetCalc();
  syncLaunchState();
}

function showPlan(data) {
  $("planPanel").hidden = false;
  $("envPanel").hidden = false;
  $("paths").textContent = t("paths_summary", { base: data.base.game, target: data.target.dir });
  renderStats(data.stats);
  $("planBadge").textContent = t(data.env_ok ? "plan_ok" : "plan_fail");
  $("planBadge").className = `badge ${data.env_ok ? "ok" : "fail"}`;
  $("notes").innerHTML = (data.notes || [])
    .map((n) => `<li>${escapeHtml(n)}</li>`).join("");
  $("env").innerHTML = (data.env || []).map((item) => `
    <li class="${item.status}">
      <span class="env-name">${escapeHtml(item.name)}</span>
      <span class="env-detail">${escapeHtml(item.detail || item.status)}</span>
    </li>`).join("");
  state.lastPlan = data;
  state.planId = data.env_ok ? (data.plan_id || "") : "";
  $("run").disabled = !canRunPlan();
  renderMaintDirs();
  $("maintDir").value = data.target.dir;
  $("maintBadge").textContent = regionLabel(data.target.key, data.target.label);
  $("maintBadge").className = "badge ok";
  resetCalc();
  renderRoute();
  updateSteps();
  if (typeof $("planPanel").scrollIntoView === "function") {
    $("planPanel").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  log(t("plan_done_log", {
    download: gib(data.stats.download_bytes),
    need: gib(data.need_bytes),
  }));
}

function snapshotRunningJob() {
  const running = Boolean(
    state.jobId
    && ((state.lastJobSnap && state.lastJobSnap.status === "running") || state.timer)
  );
  if (!running) return null;
  return {
    jobId: state.jobId,
    jobKind: state.jobKind,
    jobLogCount: state.jobLogCount,
    pollErrors: state.pollErrors,
    cancelling: state.cancelling,
    lastJobSnap: state.lastJobSnap,
  };
}

function restoreRunningJob(saved, errMsg) {
  if (!saved) return false;
  state.jobId = saved.jobId;
  state.jobKind = saved.jobKind;
  state.jobLogCount = saved.jobLogCount;
  state.pollErrors = saved.pollErrors;
  state.cancelling = saved.cancelling;
  state.lastJobSnap = saved.lastJobSnap;
  setBusy(true);
  setMaintDisabled(true);
  if (saved.lastJobSnap) {
    renderJobProgress(saved.lastJobSnap);
  }
  if (errMsg) toast(errMsg, "fail");
  pollJob();
  return true;
}

async function calc() {
  if (!await ensureGameNotRunning()) return;
  const target = $("target").value;
  if (!state.base || !target) {
    log(t("plan_need_regions"));
    return;
  }
  let dlOpts = {};
  try {
    dlOpts = readDownloadOptions();
  } catch (err) {
    log(t("err_dl_invalid", { error: err.message }));
    toast(err.message, "fail");
    return;
  }
  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.lastPlan = null;
  state.planId = "";
  state.jobKind = "plan";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  $("calc").disabled = true;
  $("calc").textContent = t("calc_running");
  $("planPanel").hidden = false;
  $("envPanel").hidden = true;
  $("planBadge").textContent = t("plan_fetching");
  $("planBadge").className = "badge";
  $("notes").innerHTML = "";
  $("run").disabled = true;
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t("phase_fetch_manifest"),
    meta: "",
    msg: t("plan_fetching_msg"),
    cancellable: false,
    instant: true,
  });
  try {
    const r = await call("/api/run", {
      action: "plan",
      base: state.base,
      target,
      target_dir: $("targetDir").value.trim(),
      ...dlOpts,
    });
    state.jobId = r.id;
    log(t("plan_started_log"));
    pollJob();
  } catch (err) {
    log(t("plan_calc_fail_log", { error: err.message }));
    if (restoreRunningJob(prevJob, err.message)) {
      resetCalc();
      return;
    }
    state.jobId = "";
    state.jobKind = "";
    showPlanError(err.message);
  }
}

async function runJob() {
  if (!await ensureGameNotRunning()) return;
  const p = state.lastPlan;
  const planId = state.planId;
  if (!p || !planId || !p.env_ok) {
    log(t("plan_expired_log"));
    return;
  }
  let dlOpts = {};
  try {
    dlOpts = readDownloadOptions();
  } catch (err) {
    log(t("err_dl_invalid", { error: err.message }));
    toast(err.message, "fail");
    return;
  }
  const body = t("exec_confirm_body", {
    dir: p.target.dir,
    link: p.stats.link_files.toLocaleString(),
    ready: p.stats.ready_files.toLocaleString(),
    download: p.stats.download_files.toLocaleString(),
    bytes: gib(p.stats.download_bytes),
  });
  if (!await ask(body, { title: t("exec_confirm_title"), okText: t("start_exec") })) return;
  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.jobKind = "switch";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  $("run").disabled = true;
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t("phase_prepare"),
    meta: "",
    msg: t("job_starting"),
    cancellable: true,
    instant: true,
  });
  try {
    const r = await call("/api/run", { plan_id: planId, ...dlOpts });
    state.planId = "";
    state.jobId = r.id;
    log(t("job_started_log", { id: r.id }));
    pollJob();
  } catch (err) {
    const msg = t("job_start_fail", { error: err.message });
    log(msg);
    if (restoreRunningJob(prevJob, msg)) return;
    state.jobId = "";
    state.jobKind = "";
    setBusy(false);
    setMaintDisabled(false);
    setProgressState({
      visible: true,
      status: "error",
      pct: 0,
      indeterminate: false,
      phase: t("phase_error"),
      meta: "",
      msg,
      cancellable: false,
      instant: true,
    });
    $("run").disabled = !canRunPlan();
    syncLaunchState();
  }
}

const CANCELLABLE_ACTIONS = new Set([
  "switch", "game-update", "repair", "verify", "audit", "dedupe", "detach", "manifests", "lan-receive",
  "channel-fetch", "channel-switch",
]);

function isActionCancellable(action) {
  return CANCELLABLE_ACTIONS.has(String(action || ""));
}

function stopJobPoll() {
  if (state.timer) {
    clearTimeout(state.timer);
    state.timer = null;
  }
}

function toggleClassSafe(el, cls, active) {
  if (!el || !el.classList) return;
  if (typeof el.classList.toggle === "function") {
    el.classList.toggle(cls, Boolean(active));
    return;
  }
  if (active && typeof el.classList.add === "function") {
    el.classList.add(cls);
  } else if (!active && typeof el.classList.remove === "function") {
    el.classList.remove(cls);
  }
}

function renderPctHtml(pct, indeterminate, showPct) {
  if (indeterminate) {
    return `<span class="pct-pill">${escapeHtml(t("progress_indeterminate"))}</span>`;
  }
  if (!showPct) return "";
  const clamped = Math.max(0, Math.min(100, Number(pct || 0)));
  if (clamped >= 99.95) {
    return `<span class="pct-num">100</span><span class="pct-unit">%</span>`;
  }
  if (clamped <= 0) {
    return `<span class="pct-num">0</span><span class="pct-unit">%</span>`;
  }
  const fixed = clamped.toFixed(1);
  const [whole, dec] = fixed.split(".");
  return `<span class="pct-num">${whole}</span><span class="pct-dec">.${dec}</span><span class="pct-unit">%</span>`;
}

function setProgressState(opts = {}) {
  const box = $("progressBox");
  const barTrack = $("progressBar");
  const barFill = $("bar");
  const phaseEl = $("jobPhase");
  const pctEl = $("jobPct");
  const metaEl = $("jobMeta");
  const msgEl = $("jobMsg");
  const cancelBtn = $("cancel");

  const visible = opts.visible !== false;
  const status = opts.status || "idle";
  const indeterminate = Boolean(opts.indeterminate);
  const pct = Math.max(0, Math.min(100, Number(opts.pct || 0)));
  const showPct = opts.showPct !== undefined
    ? Boolean(opts.showPct)
    : (status === "running" || status === "done" || pct > 0);
  const phase = opts.phase !== undefined ? String(opts.phase) : "";
  const metaText = indeterminate ? "" : (opts.meta !== undefined ? String(opts.meta) : "");
  const metaHtml = indeterminate ? "" : (opts.metaHtml !== undefined ? String(opts.metaHtml) : "");
  const msg = opts.msg !== undefined ? String(opts.msg) : "";
  const msgHtml = opts.msgHtml !== undefined ? String(opts.msgHtml) : "";
  const cancellable = Boolean(opts.cancellable);
  const cancelling = Boolean(opts.cancelling);

  state.lastPct = pct;

  const isBrowserDom = typeof document !== "undefined" && typeof document.createDocumentFragment === "function";

  if (box) {
    box.hidden = !visible;
    if (box.dataset) box.dataset.status = status;
  }
  if (phaseEl && phaseEl.textContent !== phase) phaseEl.textContent = phase;
  if (pctEl) {
    const nextHtml = renderPctHtml(pct, indeterminate, showPct);
    const nextText = indeterminate
      ? t("progress_indeterminate")
      : (showPct ? (pct >= 99.95 ? "100%" : (pct <= 0 ? "0%" : `${pct.toFixed(1)}%`)) : "");
    if (isBrowserDom) {
      if (pctEl.innerHTML !== nextHtml) pctEl.innerHTML = nextHtml;
    } else {
      pctEl.innerHTML = nextHtml;
      pctEl.textContent = nextText;
    }
  }
  if (metaEl) {
    const hasMeta = Boolean(metaHtml || metaText);
    metaEl.hidden = !hasMeta;
    if (isBrowserDom) {
      if (!hasMeta) {
        if (metaEl.innerHTML !== "") metaEl.innerHTML = "";
      } else if (metaHtml) {
        if (metaEl.innerHTML !== metaHtml) metaEl.innerHTML = metaHtml;
      } else if (metaEl.textContent !== metaText) {
        metaEl.textContent = metaText;
      }
    } else {
      metaEl.textContent = metaText;
      if (!hasMeta) metaEl.innerHTML = "";
    }
  }
  if (msgEl) {
    if (isBrowserDom) {
      if (msgHtml) {
        if (msgEl.innerHTML !== msgHtml) msgEl.innerHTML = msgHtml;
      } else if (msgEl.textContent !== msg) {
        msgEl.textContent = msg;
      }
    } else {
      msgEl.textContent = msg;
    }
  }

  if (barTrack) {
    if (opts.instant) toggleClassSafe(barTrack, "no-transition", true);
    toggleClassSafe(barTrack, "is-indeterminate", indeterminate);
    if (barFill) {
      barFill.style.width = indeterminate ? "38%" : `${pct.toFixed(1)}%`;
    }
    if (opts.instant) {
      if (typeof barTrack.offsetWidth === "number") void barTrack.offsetWidth;
      toggleClassSafe(barTrack, "no-transition", false);
    }
    if (indeterminate) {
      if (typeof barTrack.removeAttribute === "function") {
        barTrack.removeAttribute("aria-valuenow");
      }
      const valueText = phase ? `${phase} · ${t("progress_indeterminate")}` : t("progress_indeterminate");
      barTrack.setAttribute("aria-valuetext", valueText);
    } else {
      barTrack.setAttribute("aria-valuenow", String(Math.round(pct)));
      const pctLabel = pct >= 99.95 ? "100%" : (pct <= 0 ? "0%" : `${pct.toFixed(1)}%`);
      barTrack.setAttribute("aria-valuetext", metaText ? `${pctLabel} · ${metaText}` : pctLabel);
    }
  } else if (barFill) {
    barFill.style.width = indeterminate ? "38%" : `${pct.toFixed(1)}%`;
  }

  if (cancelBtn) {
    cancelBtn.hidden = !cancellable;
    cancelBtn.disabled = !cancellable || cancelling;
    cancelBtn.textContent = t(cancelling ? "btn_cancelling" : "btn_cancel");
  }
}

const ACTION_PHASE_KEYS = {
  plan: "calc_plan",
  switch: "start_exec",
  "game-update": "grp_game_update",
  repair: "phase_repair",
  verify: "phase_verify",
  manifests: "phase_manifests",
  "journal-clean": "phase_journal_clean",
  rollback: "phase_rollback",
  audit: "phase_audit",
  dedupe: "phase_dedupe",
  detach: "phase_detach",
  "lan-receive": "phase_lan_receive",
  remove: "grp_remove",
  "channel-extract": "phase_channel_extract",
  "channel-fetch": "phase_channel_fetch",
  "channel-switch": "phase_channel_switch",
  "channel-restore": "phase_channel_restore",
};

function formatActionLabel(s) {
  if (!s) return "";
  const act = String(s.action || s.kind || "");
  if (act === "game-update" && s.result && s.result.game_update && s.result.game_update.dry) {
    return t("btn_update_preview");
  }
  if (act === "dedupe" && s.result && s.result.dedupe && s.result.dedupe.dry) {
    return t("phase_dedupe_preview");
  }
  if (act === "detach" && s.result && s.result.detach && s.result.detach.dry) {
    return t("phase_detach_scan");
  }
  if (act === "remove" && s.result && s.result.remove && s.result.remove.dry) {
    return t("phase_remove_preview");
  }
  if (act === "rollback" && s.result && s.result.rollback && s.result.rollback.dry) {
    return t("btn_journal_preview");
  }
  const key = ACTION_PHASE_KEYS[act];
  if (key) {
    const label = t(key);
    if (label !== key) return label;
  }
  return "";
}

function isOutcomeWarn(s) {
  if (!s || s.status !== "done" || !s.result || typeof s.result !== "object") return false;
  const res = s.result;
  if (res.plan && res.plan.env_ok === false) return true;
  if (res.game_update && res.game_update.enough_space === false) return true;
  if (res.detach && res.detach.enough_space === false) return true;
  if (res.dedupe && Number(res.dedupe.eligible_dirs || 0) < 2) return true;
  if (res.verify && (res.verify.missing > 0 || res.verify.wrong > 0 || res.verify.bad > 0 || res.verify.blocked > 0)) return true;
  if (res.repair && res.repair.failed > 0) return true;
  return false;
}

function formatPhaseLabel(s) {
  if (!s) return "";
  let base = "";
  if (s.status === "done" && s.result && s.result.plan && s.result.plan.env_ok === false) {
    base = t("plan_fail");
  } else if (s.phase_key) {
    const key = `phase_${s.phase_key}`;
    const translated = t(key);
    if (translated !== key) base = translated;
  }
  if (!base) base = s.phase || "";
  if (s.status && s.status !== "running") {
    const actLabel = formatActionLabel(s);
    if (actLabel && base && actLabel !== base) {
      return `${actLabel} · ${base}`;
    }
    return actLabel || base;
  }
  return base;
}

function renderOutcomeItemsHtml(items) {
  return `<span class="job-msg-items">${items.map((item) => {
    if (Array.isArray(item)) {
      return `<span class="job-msg-item">${escapeHtml(item[0])} <strong>${escapeHtml(item[1])}</strong></span>`;
    }
    return `<span class="job-msg-item">${escapeHtml(item)}</span>`;
  }).join("")}</span>`;
}

function formatJobOutcomeHtml(s) {
  if (!s || s.status !== "done") return "";
  const res = (s.result && typeof s.result === "object") ? s.result : {};
  if (res.plan) {
    const p = res.plan;
    const dl = gib(p.stats && p.stats.download_bytes);
    const need = gib(p.need_bytes);
    return renderOutcomeItemsHtml([
      [t("stat_download"), dl],
      [t("stat_added"), need],
    ]);
  }
  if (res.audit) {
    const a = res.audit;
    const summary = formatJobOutcomeSummary(s);
    const segs = summary.split(/\s*·\s*/).filter(Boolean);
    if (segs.length > 1) return renderOutcomeItemsHtml(segs);
  }
  const summary = formatJobOutcomeSummary(s);
  if (summary && /[，、·]/.test(summary)) {
    const segs = summary.split(/[，、·]/).map((x) => x.trim()).filter(Boolean);
    if (segs.length > 1) return renderOutcomeItemsHtml(segs);
  }
  return "";
}

function formatJobOutcomeSummary(s) {
  if (!s) return "";
  if (s.status === "error") {
    return s.error || s.message || t("phase_error");
  }
  if (s.status === "cancelled") {
    return s.error || s.message || t("phase_cancelled");
  }
  const res = (s.result && typeof s.result === "object") ? s.result : {};
  if (res.plan) {
    const p = res.plan;
    return `${t("stat_download")} ${gib(p.stats && p.stats.download_bytes)} · ${t("stat_added")} ${gib(p.need_bytes)}`;
  }
  if (res.rollback) {
    const r = res.rollback;
    const verb = t(r.dry ? "rb_preview_verb" : "rb_run_verb");
    return t("rb_summary", { verb, deleted: r.deleted, restored: r.restored, kept: r.kept });
  }
  if (res.verify) {
    const v = res.verify;
    const tag = t(v.full ? "verify_full_tag" : "verify_sample_tag");
    return t("verify_summary", {
      tag, missing: v.missing, wrong: v.wrong, bad: v.bad, checked: v.checked,
    });
  }
  if (res.game_update) {
    const u = res.game_update;
    const ver = u.old_version && u.new_version && u.old_version !== u.new_version
      ? `（${u.old_version} → ${u.new_version}）`
      : (u.new_version ? `（${u.new_version}）` : "");
    const tag = t(u.dry ? "update_preview_tag" : "update_done_tag");
    const parts = [
      t("update_part_link", { count: u.linked_update }),
      t("update_part_dedup", {
        count: u.linked_dedup,
        freed: u.dedup_freed_bytes ? t("update_part_freed", { size: gib(u.dedup_freed_bytes) }) : "",
      }),
      t("update_part_dl", {
        count: u.downloaded,
        size: u.download_bytes ? `（${gib(u.download_bytes)}）` : "",
      }),
    ];
    if (u.obsolete_count) parts.push(t("update_part_obsolete", { count: u.obsolete_count }));
    const spaceWarn = u.enough_space === false
      ? t("update_space_short", { free: gib(u.free_bytes) }) : "";
    return `${tag}${ver}：${parts.join("，")}${spaceWarn}`;
  }
  if (res.repair) {
    const r = res.repair;
    return t("repair_summary", {
      linked: r.linked, downloaded: r.downloaded, failed: r.failed,
    });
  }
  if (res.journal_clean) {
    const c = res.journal_clean;
    const verb = t(c.dry ? "jclean_will" : "jclean_done");
    const noun = journalCleanScopeNoun(c.scope);
    const removed = Number(c.removed || 0);
    const backups = Number(c.backups_removed || 0);
    const chBackups = Number(c.channel_backups_removed || 0);
    const fail = Number(c.failed || 0) > 0 ? t("jclean_fail_part", { failed: c.failed }) : "";
    const parts = [];
    if (removed > 0 || (backups === 0 && chBackups === 0)) {
      parts.push(t("jclean_item_journals", { count: removed, noun }));
    }
    if (backups > 0) parts.push(t("jclean_item_backups", { backups }));
    if (chBackups > 0) parts.push(t("jclean_item_ch_backups", { count: chBackups }));
    return t("jclean_summary_joined", { verb, items: parts.join(t("jclean_sep")), fail });
  }
  if (res.remove) {
    return t(res.remove.dry ? "remove_preview_done" : "remove_done");
  }
  if (res.manifests) {
    return t("manifests_done");
  }
  if (res.audit) {
    const a = res.audit;
    return t("audit_summary", {
      saved: gib(a.saved_bytes),
      logical: gib(a.logical_bytes),
      physical: gib(a.physical_bytes),
      linked: Number(a.linked_files || 0).toLocaleString(),
      total: Number(a.total_files || 0).toLocaleString(),
    });
  }
  if (res.dedupe) {
    const d = res.dedupe;
    if (Number(d.eligible_dirs || 0) < 2) {
      return t("dedupe_no_pair_summary");
    }
    const count = Number(d.deduped_files || 0);
    const shared = Number(d.already_shared || 0);
    if (d.dry) {
      return count > 0
        ? t("dedupe_preview_summary", {
          count: count.toLocaleString(),
          freed: gib(d.freed_bytes),
          shared: shared.toLocaleString(),
        })
        : t("dedupe_preview_none", { shared: shared.toLocaleString() });
    }
    return count > 0
      ? t("dedupe_done_summary", {
        count: count.toLocaleString(),
        freed: gib(d.freed_bytes),
        shared: (shared + count).toLocaleString(),
      })
      : t("dedupe_done_none", { shared: shared.toLocaleString() });
  }
  if (res.detach) {
    const d = res.detach;
    return d.dry
      ? t("detach_preview_summary", {
        linked: Number(d.linked_files || 0).toLocaleString(),
        need: gib(d.need_bytes),
        free: gib(d.free_bytes),
        shortage: d.enough_space ? "" : t("detach_shortage"),
      })
      : t("detach_done_summary", {
        count: Number(d.detached_files || 0).toLocaleString(),
        bytes: gib(d.detached_bytes),
      });
  }
  if (res.lan_receive) {
    const l = res.lan_receive;
    return t("lan_recv_summary", {
      linked: Number(l.linked || 0).toLocaleString(),
      downloaded: Number(l.downloaded || 0).toLocaleString(),
      size: gib(l.downloaded_bytes),
      skipped: Number(l.skipped || 0).toLocaleString(),
    });
  }
  if (res.channel_extract) {
    const c = res.channel_extract;
    return `${t("phase_channel_extract")}：${channelLabel(c.server, c.server)}`;
  }
  if (res.channel_fetch) {
    const c = res.channel_fetch;
    return `${t("phase_channel_fetch")}：${channelLabel(c.server, c.server)}`;
  }
  if (res.channel_switch) {
    const c = res.channel_switch;
    return `${t("phase_channel_switch")}：${channelLabel(c.from, c.from)} → ${channelLabel(c.to, c.to)}`;
  }
  if (res.channel_restore) {
    return `${t("phase_channel_restore")} · ${t("job_done")}`;
  }
  if (res.target) {
    return `${t("job_done_log")} ${res.target}`;
  }
  return t("job_done");
}

function formatProgressDetail(s) {
  if (!s) return "";
  if (s.status && s.status !== "running") {
    return formatJobOutcomeSummary(s);
  }
  const args = s.phase_args;
  if (args && typeof args === "object" && args.kind) {
    if (args.kind === "link") {
      return t("pmsg_link", {
        created: Number(args.created || 0).toLocaleString(),
        skipped: Number(args.skipped || 0).toLocaleString(),
        failed: Number(args.failed || 0).toLocaleString(),
      });
    }
    if (args.kind === "download") {
      return t("pmsg_download", {
        done: Number(args.done || 0).toLocaleString(),
        total: Number(args.total || 0).toLocaleString(),
      });
    }
    if (args.kind === "files") {
      return t("pmsg_files", {
        done: Number(args.done || 0).toLocaleString(),
        total: Number(args.total || 0).toLocaleString(),
      });
    }
    if (args.kind === "detach") {
      return t("pmsg_detach", {
        done: Number(args.done || 0).toLocaleString(),
        total: Number(args.total || 0).toLocaleString(),
      });
    }
  }
  return s.message || "";
}

function formatProgressMetrics(s, indeterminate) {
  if (indeterminate) return { text: "", html: "" };
  const textParts = [];
  const htmlParts = [];
  const totalBytes = Number(s.total_bytes || 0);
  const doneBytes = Number(s.done_bytes || 0);
  const totalFiles = Number(s.total_files || 0);
  const doneFiles = Number(s.done_files || 0);

  if (totalBytes > 0) {
    const shownDone = s.status === "done" ? totalBytes : Math.min(doneBytes, totalBytes);
    const doneStr = formatBytes(shownDone);
    const totalStr = formatBytes(totalBytes);
    textParts.push(`${doneStr} / ${totalStr}`);
    htmlParts.push(
      `<span class="pm-ratio"><strong>${escapeHtml(doneStr)}</strong><span class="pm-sep">/</span><span>${escapeHtml(totalStr)}</span></span>`,
    );
  } else if (totalFiles > 0) {
    const shownDone = s.status === "done" ? totalFiles : Math.min(doneFiles, totalFiles);
    const doneStr = shownDone.toLocaleString();
    const totalStr = totalFiles.toLocaleString();
    textParts.push(`${doneStr} / ${totalStr}`);
    htmlParts.push(
      `<span class="pm-ratio"><strong>${escapeHtml(doneStr)}</strong><span class="pm-sep">/</span><span>${escapeHtml(totalStr)}</span></span>`,
    );
  }

  if (s.status === "running") {
    const speed = formatSpeed(s.speed_bps);
    if (speed) {
      textParts.push(speed);
      htmlParts.push(`<span class="pm-speed">${escapeHtml(speed)}</span>`);
    }
    const eta = formatEtaLabel(s.eta_sec);
    if (eta) {
      textParts.push(eta);
      htmlParts.push(`<span class="pm-eta">${escapeHtml(eta)}</span>`);
    }
  }
  return { text: textParts.join(" · "), html: htmlParts.join("") };
}

function renderJobProgress(s) {
  const running = s.status === "running";
  const hasCounts = Number(s.total_bytes || 0) > 0 || Number(s.total_files || 0) > 0;
  const indeterminate = running && (s.indeterminate === true || !hasCounts);
  const pct = s.status === "done" ? 100 : (indeterminate ? 0 : calcProgressPct(s));
  const phase = formatPhaseLabel(s);
  const detail = formatProgressDetail(s);
  const detailHtml = !running ? formatJobOutcomeHtml(s) : "";
  const metrics = formatProgressMetrics(s, indeterminate);
  const visualStatus = isOutcomeWarn(s) ? "warn" : (s.status || "running");
  const cancellable = running && (s.cancellable !== undefined ? Boolean(s.cancellable) : isActionCancellable(s.action));
  state.lastJobSnap = s;
  setProgressState({
    visible: true,
    status: visualStatus,
    pct,
    indeterminate,
    showPct: running || s.status === "done" || hasCounts,
    phase,
    meta: metrics.text,
    metaHtml: metrics.html,
    msg: detail,
    msgHtml: detailHtml,
    cancellable,
    cancelling: running && state.cancelling,
  });
}

function calcProgressPct(s) {
  const totalBytes = Number(s.total_bytes || 0);
  const doneBytes = Number(s.done_bytes || 0);
  if (totalBytes > 0) {
    return Math.max(0, Math.min(100, (doneBytes / totalBytes) * 100));
  }
  const totalFiles = Number(s.total_files || 0);
  const doneFiles = Number(s.done_files || 0);
  if (totalFiles > 0) {
    return Math.max(0, Math.min(100, (doneFiles / totalFiles) * 100));
  }
  return 0;
}

function formatSpeedEta(s) {
  const bps = Number(s.speed_bps || 0);
  if (!(bps > 0)) return "";
  const speed = `${(bps / 2 ** 20).toFixed(2)} MiB/s`;
  const eta = Number(s.eta_sec || 0);
  if (!(eta > 0)) return ` · ${speed}`;
  if (eta < 60) return ` · ${speed} · ${t("eta_under_min")}`;
  const mins = Math.ceil(eta / 60);
  if (mins < 60) return ` · ${speed} · ${t("eta_mins", { mins })}`;
  const hours = Math.floor(mins / 60);
  const rem = mins % 60;
  return ` · ${speed} · ${t("eta_hours", { hours, mins: rem })}`;
}

function appendJobLogs(logs, logOffset) {
  if (!Array.isArray(logs) || !logs.length) return;
  let start = 0;
  if (typeof logOffset === "number" && Number.isFinite(logOffset) && logOffset >= 0) {
    start = Math.max(0, state.jobLogCount - logOffset);
    state.jobLogCount = logOffset + logs.length;
  } else {
    start = logs.length >= state.jobLogCount ? state.jobLogCount : 0;
    state.jobLogCount = logs.length;
  }
  const fresh = logs.slice(start);
  if (!fresh.length) return;
  const el = $("log");
  const chunk = fresh.join("\n");
  el.textContent = el.textContent ? `${el.textContent}\n${chunk}` : chunk;
  el.scrollTop = el.scrollHeight;
}

function attachActiveJob(active) {
  if (!active || !active.id) return;
  stopJobPoll();
  state.jobId = active.id;
  state.jobKind = active.kind || "maint";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  $("calc").disabled = true;
  $("run").disabled = true;
  const cancellable = active.cancellable !== undefined
    ? Boolean(active.cancellable)
    : isActionCancellable(active.action);
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t("phase_prepare"),
    meta: "",
    msg: t("job_starting"),
    cancellable,
    instant: true,
  });
  log(t("job_reattached_log", { id: active.id }));
  pollJob();
}

const MAX_POLL_RETRIES = 3;

async function pollJob() {
  if (!state.jobId) return;
  try {
    const s = await call("/api/job", { id: state.jobId });
    state.pollErrors = 0;
    if (!state.jobKind && s.kind) state.jobKind = s.kind;
    setBusy(s.status === "running");
    renderJobProgress(s);
    appendJobLogs(s.logs || [], s.log_offset);
    if (s.status === "running") {
      state.timer = setTimeout(pollJob, 600);
      return;
    }
    stopJobPoll();
    state.cancelling = false;
    const finishedKind = state.jobKind;
    state.jobKind = "";
    state.jobId = "";
    state.jobLogCount = 0;
    $("run").disabled = !canRunPlan();
    setMaintDisabled(false);
    syncLaunchState();
    const willRedetect = s.status === "done" && (
      finishedKind === "switch"
      || (finishedKind === "maint" && s.result && (
        s.result.channel_switch
        || s.result.channel_restore
        || s.result.lan_receive
        || (s.result.remove && !s.result.remove.dry)
      ))
    );
    if (finishedKind === "maint" && !willRedetect) {
      loadChannelInfo().then(() => { renderCards(); renderLaunchOptions(); });
    }
    if (s.status === "done") {
      const outcomeSummary = formatJobOutcomeSummary(s);
      if (finishedKind === "plan" && s.result && s.result.plan) {
        showPlan(s.result.plan);
      } else if (finishedKind === "maint" && s.result && s.result.rollback) {
        const r = s.result.rollback;
        const verb = t(r.dry ? "rb_preview_verb" : "rb_run_verb");
        $("journalHint").textContent = outcomeSummary;
        log(t("rb_done_log", {
          verb, deleted: r.deleted, restored: r.restored, kept: r.kept,
        }));
        if (!r.dry) refreshJournals();
      } else if (finishedKind === "maint" && s.result && s.result.verify) {
        const v = s.result.verify;
        const tag = t(v.full ? "verify_full_tag" : "verify_sample_tag");
        $("maintHint").textContent = outcomeSummary;
        log(t("verify_done_log", {
          tag, missing: v.missing, wrong: v.wrong, bad: v.bad,
        }));
      } else if (finishedKind === "maint" && s.result && s.result.game_update) {
        const u = s.result.game_update;
        $("maintHint").textContent = outcomeSummary;
        log(outcomeSummary);
        if (!u.dry) refreshJournals();
      } else if (finishedKind === "maint" && s.result && s.result.repair) {
        const r = s.result.repair;
        $("maintHint").textContent = outcomeSummary;
        log(t("repair_done_log", {
          linked: r.linked, downloaded: r.downloaded, failed: r.failed,
        }));
        refreshJournals();
      } else if (finishedKind === "maint" && s.result && s.result.journal_clean) {
        const c = s.result.journal_clean;
        $("journalHint").textContent = outcomeSummary;
        log(t("jclean_log_summary", { summary: outcomeSummary }));
        if (!c.dry) refreshJournals();
      } else if (finishedKind === "maint" && s.result && s.result.remove) {
        const r = s.result.remove;
        $("maintHint").textContent = outcomeSummary;
        log(t(r.dry ? "remove_preview_log" : "remove_done"));
        if (!r.dry) {
          refreshJournals();
          detect();
        }
      } else if (finishedKind === "maint" && s.result && s.result.manifests) {
        $("maintHint").textContent = outcomeSummary;
        log(t("manifests_done"));
      } else if (finishedKind === "maint" && s.result && s.result.audit) {
        $("auditHint").textContent = outcomeSummary;
        log(t("audit_log", { summary: outcomeSummary }));
      } else if (finishedKind === "maint" && s.result && s.result.dedupe) {
        $("auditHint").textContent = outcomeSummary;
        log(t("dedupe_log", { summary: outcomeSummary }));
      } else if (finishedKind === "maint" && s.result && s.result.detach) {
        $("auditHint").textContent = outcomeSummary;
        log(t("detach_log", { summary: outcomeSummary }));
      } else if (finishedKind === "maint" && s.result && s.result.lan_receive) {
        if ($("lanHint")) $("lanHint").textContent = outcomeSummary;
        log(t("lan_recv_log", { summary: outcomeSummary }));
        refreshJournals();
        detect();
      } else if (finishedKind === "maint" && s.result && (s.result.channel_switch || s.result.channel_restore)) {
        log(outcomeSummary);
        refreshJournals();
        detect();
      } else if (finishedKind === "switch") {
        log(t("job_done_log"));
        refreshJournals();
        detect();
      } else {
        log(t("job_done_log"));
      }
    } else {
      const message = formatJobOutcomeSummary(s);
      if (finishedKind === "plan") {
        showPlanError(message);
      } else if ($("jobMsg")) {
        $("jobMsg").textContent = message;
      }
      log(t("job_fail_log", { error: message }));
    }
  } catch (err) {
    state.pollErrors = (state.pollErrors || 0) + 1;
    if (state.pollErrors < MAX_POLL_RETRIES && state.jobId) {
      $("jobMsg").textContent = t("job_poll_retrying", {
        attempt: state.pollErrors,
        max: MAX_POLL_RETRIES,
      });
      state.timer = setTimeout(pollJob, 1200);
      return;
    }
    stopJobPoll();
    state.pollErrors = 0;
    state.cancelling = false;
    state.lastJobSnap = null;
    setBusy(false);
    setMaintDisabled(false);
    resetCalc();
    syncLaunchState();
    const message = t("job_poll_fail", { error: err.message });
    if (state.jobKind === "plan") {
      showPlanError(message);
    } else {
      setProgressState({
        visible: true,
        status: "error",
        pct: state.lastPct,
        indeterminate: false,
        phase: t("phase_error"),
        meta: "",
        msg: message,
        cancellable: false,
      });
    }
    log(message);
    state.jobId = "";
    state.jobKind = "";
    state.jobLogCount = 0;
  }
}

async function cancelJob() {
  if (!state.jobId || state.cancelling) return;
  state.cancelling = true;
  if ($("cancel")) {
    $("cancel").disabled = true;
    $("cancel").textContent = t("btn_cancelling");
  }
  try {
    await call("/api/cancel", { id: state.jobId });
    log(t("job_cancel_req_log"));
  } catch (err) {
    state.cancelling = false;
    if ($("cancel") && state.jobId) {
      $("cancel").disabled = false;
      $("cancel").textContent = t("btn_cancel");
    }
    log(t("job_cancel_fail", { error: err.message }));
  }
}

async function openHomepage(url) {
  if (!url) return;
  try {
    await call("/api/open-url", { url });
    log(t("open_home_log", { url }));
  } catch (err) {
    log(t("open_home_fail", { error: err.message }));
  }
}

async function openInstaller(path) {
  if (!path) return;
  try {
    await call("/api/open-installer", { path });
    log(t("open_installer_log"));
  } catch (err) {
    log(t("open_installer_fail", { error: err.message }));
  }
}

const WRITE_MAINT_BUTTONS = [
  "btnGameUpdate", "btnRepair", "btnRepairFull",
  "btnRollback", "btnJournalRollback", "btnRemove", "btnChannelExtract", "btnDedupe", "btnDetach", "btnLanReceive",
];

function isWriteMaintAction(action, extra) {
  if (action === "verify" || action === "manifests" || action === "journal-clean" || action === "audit") return false;
  if ((action === "game-update" || action === "rollback" || action === "remove" || action === "detach" || action === "dedupe") && extra && extra.dry) {
    return false;
  }
  return true;
}

function renderVersionChanges(changes) {
  state.versionChanges = Array.isArray(changes) ? changes : [];
  const banner = $("versionBanner");
  const textEl = $("versionBannerText");
  if (!banner || !textEl) return;
  if (!state.versionChanges.length) {
    banner.hidden = true;
    return;
  }
  const parts = state.versionChanges.map((c) => `${regionLabel(c.key, c.label)} ${c.from} → ${c.to}`);
  textEl.textContent = t("version_changed", { parts: parts.join("，") });
  banner.hidden = false;
  log(textEl.textContent);
}

function syncLaunchState() {
  const select = $("launchDir");
  const btn = $("btnLaunchGame");
  const stopBtn = $("btnStopGame");
  const busy = Boolean($("route").dataset.busy);
  const hasDir = Boolean(select.value);
  const running = Boolean(state.gameRunning);
  const locked = Boolean(running || state.launching || state.stopping);
  select.disabled = locked || busy || !hasDir;
  btn.hidden = running;
  btn.disabled = locked || busy || !hasDir;
  btn.textContent = t(state.launching ? "btn_launching" : "btn_launch");
  stopBtn.hidden = !running;
  stopBtn.disabled = Boolean(state.stopping);
  stopBtn.textContent = t(state.stopping ? "btn_stopping" : "btn_stop");

  // 任务运行中禁止所有维护按钮；游戏运行时禁止计算计划、切服、切换渠道与维护写入操作
  $("calc").disabled = !canCalc();
  $("run").disabled = !canRunPlan();
  if (busy) {
    setMaintDisabled(true);
  } else {
    WRITE_MAINT_BUTTONS.forEach((id) => { $(id).disabled = locked; });
  }
  if ($("btnProfileApply")) $("btnProfileApply").disabled = locked || busy || !$("profileList").value;
  if ($("btnProfileDelete")) $("btnProfileDelete").disabled = busy || !$("profileList").value;
  if ($("btnProfileSave")) $("btnProfileSave").disabled = busy || !hasDir;
  if ($("btnCreateShortcut")) $("btnCreateShortcut").disabled = busy || !hasDir;
  if ($("optShortcutProfile")) {
    const hasProf = Boolean($("profileList") && $("profileList").value);
    $("optShortcutProfile").disabled = !hasProf;
    if (!hasProf) $("optShortcutProfile").checked = false;
  }
  const cards = $("cards");
  if (cards && typeof cards.querySelectorAll === "function") {
    cards.querySelectorAll(".seg").forEach((el) => { el.disabled = locked || busy; });
  }
}

function scheduleLaunchPoll() {
  if (state.launchTimer) {
    clearTimeout(state.launchTimer);
    state.launchTimer = null;
  }
  if (!state.gameRunning) return;
  state.launchTimer = setTimeout(() => {
    state.launchTimer = null;
    refreshLaunchStatus();
  }, 3000);
}

async function refreshLaunchStatus() {
  try {
    const r = await call("/api/launch-status");
    state.gameRunning = Boolean(r && r.running);
  } catch (err) {
    return;
  }
  syncLaunchState();
  scheduleLaunchPoll();
}

async function ensureGameNotRunning() {
  if (state.launching || state.stopping) {
    toast(t("launch_busy_toast"), "fail");
    return false;
  }
  await refreshLaunchStatus();
  if (state.gameRunning) {
    const msg = t("game_running_block");
    log(msg);
    toast(msg, "fail");
    return false;
  }
  return true;
}

function renderLaunchOptions() {
  const select = $("launchDir");
  const seenGames = new Set();
  const installed = state.installs.filter((x) => {
    if (!x.installed || !x.game) return false;
    const norm = String(x.game).toLowerCase();
    if (seenGames.has(norm)) return false;
    seenGames.add(norm);
    return true;
  });
  let saved = "";
  try { saved = localStorage.getItem("azp-launch-dir") || ""; } catch (e) {}
  const prev = select.value || saved;
  select.innerHTML = "";
  if (!installed.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = t("launch_none");
    select.appendChild(opt);
    renderQuickDirs();
    refreshProfiles();
    syncLaunchState();
    return;
  }
  for (const item of installed) {
    const opt = document.createElement("option");
    opt.value = item.game;
    const chLabel = (item.key === "cn" || item.key === "bili") && state.channel && state.channel.current
      ? channelLabel(state.channel.current, state.channel.current_label) : "";
    const baseLabel = regionLabel(item.key, item.label);
    const fullLabel = chLabel && !baseLabel.includes(chLabel) ? `${baseLabel} · ${chLabel}` : baseLabel;
    opt.textContent = fullLabel;
    opt.dataset.key = item.key || "";
    opt.dataset.label = fullLabel;
    select.appendChild(opt);
  }
  if (installed.some((x) => x.game === prev)) {
    select.value = prev;
  } else {
    select.value = installed[0].game;
  }
  renderQuickDirs();
  refreshProfiles();
  syncLaunchState();
}

function selectedLaunchItem() {
  const dir = $("launchDir").value;
  if (!dir) return null;
  return state.installs.find((x) => x.installed && x.game === dir) || null;
}

function renderQuickDirs() {
  const box = $("quickDirs");
  if (!box) return;
  const item = selectedLaunchItem();
  const dirs = item && Array.isArray(item.quick_dirs) ? item.quick_dirs : [];
  box.innerHTML = "";
  if (!dirs.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  for (const d of dirs) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ghost small";
    const lbl = quickDirLabel(d.id, d.label);
    btn.textContent = lbl;
    btn.title = d.exists ? d.path : t("qdir_not_created", { path: d.path });
    btn.addEventListener("click", () => openQuickDir(d.path, lbl));
    box.appendChild(btn);
  }
}

async function openQuickDir(path, label) {
  if (!path) return;
  const dirLabel = label || t("dir_fallback");
  try {
    await call("/api/open", { path });
    log(t("open_dir_log", { label: dirLabel, path }));
  } catch (err) {
    const msg = t("open_dir_fail", { label: dirLabel, error: err.message });
    log(msg);
    toast(msg, "fail");
  }
}

function profileRegion() {
  const item = selectedLaunchItem();
  const key = item ? (item.key || "cn") : "cn";
  return key === "bili" ? "cn" : key;
}

async function refreshProfiles() {
  const select = $("profileList");
  if (!select) return;
  const gen = (state.profileReqGen || 0) + 1;
  state.profileReqGen = gen;
  const item = selectedLaunchItem();
  if (!item) {
    select.innerHTML = `<option value="">${escapeHtml(t("profile_no_client"))}</option>`;
    if ($("profileHint")) $("profileHint").textContent = "";
    syncLaunchState();
    return;
  }
  const reqDir = item.game;
  const region = profileRegion();
  try {
    const r = await call("/api/profiles", { region, target: reqDir });
    if (gen !== state.profileReqGen || $("launchDir").value !== reqDir) return;
    const list = r.profiles || [];
    const prev = select.value;
    select.innerHTML = "";
    if (!list.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = t("profile_none");
      select.appendChild(opt);
      if ($("profileHint")) $("profileHint").textContent = "";
    } else {
      for (const p of list) {
        const opt = document.createElement("option");
        opt.value = p.name;
        opt.textContent = p.name;
        select.appendChild(opt);
      }
      if (list.some((p) => p.name === prev)) select.value = prev;
      if ($("profileHint")) $("profileHint").textContent = t("profile_count", { count: list.length });
    }
  } catch (err) {
    if (gen !== state.profileReqGen || $("launchDir").value !== reqDir) return;
    if ($("profileHint")) $("profileHint").textContent = err.message;
  }
  syncLaunchState();
}

async function saveProfile() {
  const input = $("profileName");
  const item = selectedLaunchItem();
  const region = profileRegion();
  const name = ((input && input.value) || "").trim();
  if (!name) {
    toast(t("profile_name_required"), "fail");
    return;
  }
  try {
    const r = await call("/api/profile-save", { region, name, target: item ? item.game : "" });
    if (input) input.value = "";
    log(t("profile_saved_log", { name: r.name }));
    toast(t("profile_saved_toast", { name: r.name }), "ok");
    await refreshProfiles();
    if ($("profileList")) $("profileList").value = r.name;
    syncLaunchState();
  } catch (err) {
    log(t("profile_save_fail_log", { error: err.message }));
    toast(t("profile_save_fail_toast", { error: err.message }), "fail");
  }
}

async function applyProfile() {
  if (!await ensureGameNotRunning()) return;
  const name = $("profileList").value;
  if (!name) return;
  const item = selectedLaunchItem();
  const region = profileRegion();
  const ok = await ask(
    t("profile_apply_body", { name }),
    { title: t("profile_apply_title"), okText: t("btn_profile_apply") },
  );
  if (!ok) return;
  try {
    await call("/api/profile-apply", { region, name, target: item ? item.game : "" });
    log(t("profile_applied_log", { name }));
    toast(t("profile_applied_toast", { name }), "ok");
  } catch (err) {
    log(t("profile_apply_fail_log", { error: err.message }));
    toast(t("profile_apply_fail_toast", { error: err.message }), "fail");
  }
}

async function deleteProfile() {
  const name = $("profileList").value;
  if (!name) return;
  const region = profileRegion();
  const ok = await ask(t("profile_delete_body", { name }), {
    title: t("profile_delete_title"), danger: true, okText: t("btn_profile_delete"),
  });
  if (!ok) return;
  try {
    await call("/api/profile-delete", { region, name });
    log(t("profile_deleted_log", { name }));
    toast(t("profile_deleted_toast", { name }), "ok");
    await refreshProfiles();
  } catch (err) {
    log(t("profile_delete_fail_log", { error: err.message }));
    toast(t("profile_delete_fail_toast", { error: err.message }), "fail");
  }
}

async function createDesktopShortcut() {
  const item = selectedLaunchItem();
  if (!item) {
    log(t("launch_no_client"));
    return;
  }
  let launchOpts = null;
  try {
    launchOpts = readLaunchOptions();
  } catch (err) {
    toast(err.message, "fail");
    log(t("err_launch_opts_invalid", { error: err.message }));
    return;
  }
  const bindProfile = Boolean($("optShortcutProfile") && $("optShortcutProfile").checked);
  const profName = bindProfile && $("profileList") ? ($("profileList").value || "") : "";
  const label = regionLabel(item.key, item.label);
  const profilePart = profName ? t("shortcut_confirm_profile_part", { name: profName }) : "";
  const ok = await ask(
    t("shortcut_confirm_body", { label, profile: profilePart }),
    { title: t("shortcut_confirm_title"), okText: t("shortcut_confirm_ok") },
  );
  if (!ok) return;
  try {
    const r = await call("/api/create-shortcut", {
      target: item.game,
      launch_options: launchOpts,
      profile: profName,
    });
    log(t("shortcut_ok_log", { path: r.path }));
    toast(t("shortcut_ok_toast", { name: r.name }), "ok");
  } catch (err) {
    log(t("shortcut_fail_log", { error: err.message }));
    toast(t("shortcut_fail_toast", { error: err.message }), "fail");
  }
}

function syncProxyUi() {
  const mode = $("proxyMode") ? ($("proxyMode").value || "system") : "system";
  if ($("proxyUrl")) $("proxyUrl").disabled = mode !== "custom";
}

async function loadNetworkConfig() {
  if (!$("proxyMode")) return;
  try {
    const r = await call("/api/network-config", {});
    $("proxyMode").value = r.mode || "system";
    if ($("proxyUrl")) $("proxyUrl").value = r.url || "";
    if ($("optAutoCdn")) $("optAutoCdn").checked = r.auto_cdn !== false;
    syncProxyUi();
  } catch (err) {
  }
}

async function saveNetworkConfig() {
  if (!$("proxyMode")) return;
  const mode = $("proxyMode").value || "system";
  const url = $("proxyUrl") ? ($("proxyUrl").value || "").trim() : "";
  const autoCdn = $("optAutoCdn") ? Boolean($("optAutoCdn").checked) : true;
  syncProxyUi();
  if (mode === "custom" && !url) return;
  try {
    const r = await call("/api/network-config", { save: true, mode, url, auto_cdn: autoCdn });
    if ($("proxyUrl") && r.url) $("proxyUrl").value = r.url;
    if ($("networkHint")) $("networkHint").textContent = t("net_saved_toast");
  } catch (err) {
    const msg = t("net_save_fail", { error: err.message });
    if ($("networkHint")) $("networkHint").textContent = msg;
    toast(msg, "fail");
  }
}

async function probeNetwork() {
  const btn = $("btnProbeNetwork");
  const hint = $("networkHint");
  const mode = $("proxyMode") ? ($("proxyMode").value || "system") : "system";
  const url = $("proxyUrl") ? ($("proxyUrl").value || "").trim() : "";
  if (btn) btn.disabled = true;
  if (hint) hint.textContent = t("net_probing");
  try {
    if (mode !== "custom" || url) {
      await call("/api/network-config", {
        save: true,
        mode,
        url,
        auto_cdn: $("optAutoCdn") ? Boolean($("optAutoCdn").checked) : true,
      });
    }
    const r = await call("/api/network-probe", { mode, url });
    const items = r.results || [];
    if (!items.length) {
      if (hint) hint.textContent = t("net_probe_none");
    } else {
      const parts = items.slice(0, 4).map((item) => {
        let host = item.host || "";
        try { host = new URL(host).host; } catch (e) {}
        return item.ok
          ? t("net_probe_ok_item", { host, ms: Math.round(item.latency_ms || 0) })
          : t("net_probe_bad_item", { host });
      });
      if (hint) hint.textContent = parts.join(" · ");
      log(parts.join(" · "));
    }
  } catch (err) {
    const msg = t("net_probe_fail", { error: err.message });
    if (hint) hint.textContent = msg;
    toast(msg, "fail");
  } finally {
    if (btn) btn.disabled = false;
  }
}

function stopLanSharePoll() {
  if (state.lanTimer) {
    clearTimeout(state.lanTimer);
    state.lanTimer = null;
  }
}

function scheduleLanSharePoll() {
  stopLanSharePoll();
  if (!state.lanShare) return;
  state.lanTimer = setTimeout(async () => {
    state.lanTimer = null;
    await refreshLanStatus();
    if (state.lanShare) scheduleLanSharePoll();
  }, 3000);
}

function renderLanShareState(info) {
  state.lanShare = info && info.running ? info : null;
  const running = Boolean(state.lanShare);
  if ($("lanStatusPill")) {
    $("lanStatusPill").textContent = t(running ? "lan_sharing" : "lan_idle");
    $("lanStatusPill").className = running ? "pill ok" : "pill";
  }
  if ($("btnLanStart")) $("btnLanStart").hidden = running;
  if ($("btnLanStop")) $("btnLanStop").hidden = !running;
  if ($("btnLanCopy")) $("btnLanCopy").hidden = !running;
  if ($("lanShareInfo")) {
    $("lanShareInfo").textContent = running
      ? t("lan_share_line", {
        url: info.url || "",
        pin: info.pin || "",
        count: Number(info.file_count || 0).toLocaleString(),
        size: gib(info.total_bytes),
        sent: formatBytes(info.bytes_sent || 0),
      })
      : "";
  }
  if (running) scheduleLanSharePoll();
  else stopLanSharePoll();
}

async function refreshLanStatus() {
  if (!$("lanStatusPill")) return;
  try {
    const r = await call("/api/lan-status", {});
    renderLanShareState(r);
  } catch (err) {
  }
}

async function startLanShare() {
  const dir = maintTarget();
  if (!dir) {
    const msg = t("maint_need_dir");
    if ($("lanShareInfo")) $("lanShareInfo").textContent = msg;
    log(msg);
    toast(msg, "fail");
    return;
  }
  const btn = $("btnLanStart");
  if (btn) btn.disabled = true;
  if ($("lanShareInfo")) $("lanShareInfo").textContent = t("lan_starting_msg");
  try {
    const r = await call("/api/lan-start", { target: dir });
    renderLanShareState(r);
    log(t("lan_share_started_log", { url: r.url, pin: r.pin }));
  } catch (err) {
    const msg = t("lan_share_fail", { error: err.message });
    if ($("lanShareInfo")) $("lanShareInfo").textContent = msg;
    log(msg);
    toast(msg, "fail");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function stopLanShare() {
  try {
    const r = await call("/api/lan-stop", {});
    renderLanShareState(r);
    log(t("lan_share_stopped_log"));
  } catch (err) {
    log(t("lan_share_fail", { error: err.message }));
  }
}

async function copyLanInfo() {
  if (!state.lanShare) return;
  const text = `${state.lanShare.url}  PIN: ${state.lanShare.pin}`;
  if (typeof navigator !== "undefined" && navigator.clipboard
      && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(text);
      toast(t("lan_copied_toast"), "ok");
      return;
    } catch (err) {}
  }
  toast(text, "ok");
}

async function probeLanSender() {
  const url = $("lanUrl") ? ($("lanUrl").value || "").trim() : "";
  const pin = $("lanPin") ? ($("lanPin").value || "").trim() : "";
  if (!url || !pin) {
    const msg = t("lan_recv_need_inputs");
    if ($("lanHint")) $("lanHint").textContent = msg;
    toast(msg, "fail");
    return null;
  }
  try {
    const r = await call("/api/lan-probe", { url, pin });
    state.lanRemote = r;
    if ($("lanTargetDir") && !($("lanTargetDir").value || "").trim() && r.folder) {
      const baseRow = (state.installs || []).find((i) => i.installed && i.game);
      if (baseRow && baseRow.game) {
        const sep = baseRow.game.includes("\\") ? "\\" : "/";
        const parts = baseRow.game.replace(/[\\/]+$/, "").split(/[\\/]/);
        const parent = parts.length > 2 ? parts.slice(0, -2).join(sep) : parts.slice(0, -1).join(sep);
        if (parent) $("lanTargetDir").value = `${parent}${sep}${r.folder}`;
      }
    }
    const msg = t("lan_probe_ok", {
      folder: r.folder || r.region || "",
      count: Number(r.file_count || 0).toLocaleString(),
      size: gib(r.total_bytes),
    });
    if ($("lanHint")) $("lanHint").textContent = msg;
    log(msg);
    return r;
  } catch (err) {
    const msg = t("lan_probe_fail", { error: err.message });
    if ($("lanHint")) $("lanHint").textContent = msg;
    toast(msg, "fail");
    return null;
  }
}

async function startLanReceive() {
  if (!await ensureGameNotRunning()) return;
  const url = $("lanUrl") ? ($("lanUrl").value || "").trim() : "";
  const pin = $("lanPin") ? ($("lanPin").value || "").trim() : "";
  if (!url || !pin) {
    const msg = t("lan_recv_need_inputs");
    if ($("lanHint")) $("lanHint").textContent = msg;
    toast(msg, "fail");
    return;
  }
  let targetDir = $("lanTargetDir") ? ($("lanTargetDir").value || "").trim() : "";
  if (!targetDir) {
    await probeLanSender();
    targetDir = $("lanTargetDir") ? ($("lanTargetDir").value || "").trim() : "";
  }
  if (!targetDir) {
    const msg = t("lan_recv_need_target");
    if ($("lanHint")) $("lanHint").textContent = msg;
    toast(msg, "fail");
    return;
  }
  let dlOpts = {};
  try {
    dlOpts = readDownloadOptions();
  } catch (err) {
    toast(err.message, "fail");
    return;
  }
  const ok = await ask(
    t("lan_recv_confirm_body", { url, target: targetDir }),
    { title: t("lan_recv_confirm_title"), okText: t("lan_recv_confirm_ok") },
  );
  if (!ok) return;

  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.jobKind = "maint";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t("phase_lan_connect"),
    meta: "",
    msg: t("lan_recv_starting_msg"),
    cancellable: true,
    instant: true,
  });
  try {
    const r = await call("/api/run", {
      action: "lan-receive",
      url,
      pin,
      target: targetDir,
      workers: dlOpts.workers,
    });
    state.jobId = r.id;
    log(t("maint_started_log", { id: r.id }));
    pollJob();
  } catch (err) {
    const msg = t("job_start_fail", { error: err.message });
    log(msg);
    if (restoreRunningJob(prevJob, msg)) return;
    state.jobId = "";
    state.jobKind = "";
    setBusy(false);
    setProgressState({
      visible: true,
      status: "error",
      pct: 0,
      indeterminate: false,
      phase: t("phase_error"),
      meta: "",
      msg,
      cancellable: false,
      instant: true,
    });
    setMaintDisabled(false);
    syncLaunchState();
  }
}

async function launchGame() {
  if (state.launching || state.stopping || state.gameRunning) return;
  const select = $("launchDir");
  const dir = select.value;
  if (!dir) {
    log(t("launch_no_client"));
    return;
  }
  let launchOpts = null;
  try {
    launchOpts = readLaunchOptions();
  } catch (err) {
    log(t("err_launch_opts_invalid", { error: err.message }));
    toast(err.message, "fail");
    return;
  }
  const opt = select.selectedOptions[0];
  const label = (opt && opt.dataset.label) || t("game_fallback");
  state.launching = true;
  syncLaunchState();
  try {
    const req = { target: dir };
    if (launchOpts) req.launch_options = launchOpts;
    const r = await call("/api/launch-game", req);
    const argsText = (r.args || []).length ? ` ${(r.args || []).join(" ")}` : "";
    state.gameRunning = true;
    log(t("launch_ok_log", { label, exe: r.exe, args: argsText }));
    toast(t("launch_ok_toast", { label }), "ok");
    scheduleLaunchPoll();
  } catch (err) {
    log(t("launch_fail_log", { error: err.message }));
    toast(t("launch_fail_toast", { error: err.message }), "fail");
    refreshLaunchStatus();
  } finally {
    state.launching = false;
    syncLaunchState();
  }
}

async function stopGame() {
  if (state.stopping || !state.gameRunning) return;
  state.stopping = true;
  syncLaunchState();
  try {
    await call("/api/stop-game");
    state.gameRunning = false;
    scheduleLaunchPoll();
    log(t("stop_ok_log"));
    toast(t("stop_ok_toast"), "ok");
  } catch (err) {
    log(t("stop_fail_log", { error: err.message }));
    toast(t("stop_fail_toast", { error: err.message }), "fail");
    refreshLaunchStatus();
  } finally {
    state.stopping = false;
    syncLaunchState();
  }
}

function updateMaintBadge() {
  const option = $("maintDir").selectedOptions[0];
  const label = option ? option.dataset.label : "";
  $("maintBadge").textContent = label || t("maint_unknown_region");
  $("maintBadge").className = `badge ${option && option.dataset.key ? "ok" : "fail"}`;
}

function renderMaintDirs() {
  const select = $("maintDir");
  const items = new Map();
  for (const item of state.installs) {
    if (item.installed && item.game) {
      const norm = String(item.game).toLowerCase();
      if (!items.has(norm)) {
        items.set(norm, {
          dir: item.game, key: item.key, base: "", label: regionLabel(item.key, item.label),
        });
      }
    }
  }
  if (state.lastPlan && state.lastPlan.target.dir) {
    const p = state.lastPlan;
    items.set(String(p.target.dir).toLowerCase(), {
      dir: p.target.dir,
      key: p.target.key,
      base: p.base.game,
      label: t("maint_target_prefix", { label: regionLabel(p.target.key, p.target.label) }),
    });
  }
  const current = select.value;
  select.innerHTML = "";
  if (!items.size) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = t("maint_no_dir");
    select.appendChild(opt);
    updateMaintBadge();
    return;
  }
  for (const item of items.values()) {
    const opt = document.createElement("option");
    opt.value = item.dir;
    opt.textContent = `${item.label}  ${item.dir}`;
    opt.dataset.key = item.key || "";
    opt.dataset.base = item.base || "";
    opt.dataset.label = item.label;
    select.appendChild(opt);
  }
  const currentNorm = String(current || "").toLowerCase();
  if (currentNorm && items.has(currentNorm)) {
    select.value = items.get(currentNorm).dir;
  }
  select.onchange = () => {
    updateMaintBadge();
    refreshJournals();
  };
  updateMaintBadge();
  refreshJournals();
}

function maintTarget() {
  return $("maintDir").value || (state.lastPlan ? state.lastPlan.target.dir : "");
}

function maintContext() {
  const option = $("maintDir").selectedOptions[0];
  return {
    dir: maintTarget(),
    key: option ? option.dataset.key || "" : "",
    base: option ? option.dataset.base || "" : "",
  };
}


const MAINT_BUTTONS = [
  "btnGameUpdatePreview", "btnGameUpdate", "btnVerify", "btnVerifyFull",
  "btnRepair", "btnRepairFull", "btnRollback", "btnJournalPreview", "btnJournalRollback",
  "btnRemovePreview", "btnRemove", "btnJournalClean", "btnManifests",
  "btnChannelExtract", "btnAudit", "btnDedupePreview", "btnDedupe", "btnDetachPreview", "btnDetach",
  "btnLanReceive",
];

function setMaintDisabled(disabled) {
  MAINT_BUTTONS.forEach((id) => {
    const el = $(id);
    if (el) el.disabled = disabled;
  });
}

async function refreshRegions() {
  try {
    const data = await call("/api/regions");
    const list = $("regionList");
    list.innerHTML = (data.regions || []).map((r) => `
      <li class="ok">
        <span class="env-name">${escapeHtml(r.key)} · ${escapeHtml(regionLabel(r.key, r.label))}</span>
        <span class="env-detail">${escapeHtml(r.app_id || "—")} / ${escapeHtml(r.folder || "—")}</span>
      </li>`).join("");
  } catch (err) {
    log(t("regions_load_fail", { error: err.message }));
  }
}


function journalSelected() {
  return $("journalList").value || "";
}

async function refreshJournals() {
  const select = $("journalList");
  const dir = maintTarget();
  if (!dir) {
    select.innerHTML = `<option value="">${escapeHtml(t("maint_no_dir"))}</option>`;
    $("journalHint").textContent = t("journal_no_dir");
    return;
  }
  try {
    const data = await call("/api/journals", { target: dir });
    const entries = data.entries || [];
    const current = select.value;
    select.innerHTML = "";
    if (!entries.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = t("journal_none");
      select.appendChild(opt);
      $("journalHint").textContent = "";
      return;
    }
    for (const item of entries) {
      const opt = document.createElement("option");
      opt.value = item.id;
      const when = new Date(item.time * 1000).toLocaleString();
      opt.textContent = t("journal_item", {
        when,
        cmd: item.cmd,
        created: item.created_files,
        backup: item.backup_files,
      });
      select.appendChild(opt);
    }
    if (entries.some((x) => x.id === current)) select.value = current;
    $("journalHint").textContent = t("journal_count", { count: entries.length });
  } catch (err) {
    $("journalHint").textContent = t("journals_load_fail", { error: err.message });
  }
}

async function runManifests() {
  const base = state.base;
  const target = $("target").value;
  if (!base || !target) {
    log(t("plan_need_regions"));
    return;
  }
  if (!await ask(t("manifests_confirm_body", { base, target }),
    { title: t("btn_manifests") })) return;
  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.jobKind = "maint";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t("phase_manifests"),
    meta: "",
    msg: t("manifests_starting_msg"),
    cancellable: true,
    instant: true,
  });
  try {
    const r = await call("/api/run", { action: "manifests", keys: [base, target] });
    state.jobId = r.id;
    pollJob();
  } catch (err) {
    const msg = t("job_start_fail", { error: err.message });
    log(msg);
    if (restoreRunningJob(prevJob, msg)) return;
    state.jobId = "";
    state.jobKind = "";
    setBusy(false);
    setProgressState({
      visible: true,
      status: "error",
      pct: 0,
      indeterminate: false,
      phase: t("phase_error"),
      meta: "",
      msg,
      cancellable: false,
      instant: true,
    });
    setMaintDisabled(false);
    syncLaunchState();
  }
}

async function runAudit() {
  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.jobKind = "maint";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t("phase_audit"),
    meta: "",
    msg: t("audit_starting_msg"),
    cancellable: true,
    instant: true,
  });
  try {
    const r = await call("/api/run", { action: "audit" });
    state.jobId = r.id;
    pollJob();
  } catch (err) {
    const msg = t("audit_start_fail", { error: err.message });
    log(msg);
    if (restoreRunningJob(prevJob, msg)) return;
    state.jobId = "";
    state.jobKind = "";
    setBusy(false);
    setProgressState({
      visible: true,
      status: "error",
      pct: 0,
      indeterminate: false,
      phase: t("phase_error"),
      meta: "",
      msg,
      cancellable: false,
      instant: true,
    });
    setMaintDisabled(false);
    syncLaunchState();
  }
}

async function runDedupe(dry) {
  if (!dry && !await ensureGameNotRunning()) return;
  const installed = (state.installs || []).filter((i) => i.installed && i.game);
  if (installed.length < 2) {
    const msg = t("dedupe_need_two");
    if ($("auditHint")) $("auditHint").textContent = msg;
    log(msg);
    return;
  }
  if (!dry) {
    const ok = await ask(t("m_dedupe_run_warn"), {
      title: t("m_dedupe_run_title"),
      okText: t("maint_ok_dedupe"),
    });
    if (!ok) return;
  }
  const baseRow = findBaseInstall() || installed.find((i) => i.key === state.base);
  const anchor = baseRow ? baseRow.game : "";

  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.jobKind = "maint";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t(dry ? "phase_dedupe_preview" : "phase_dedupe"),
    meta: "",
    msg: t(dry ? "dedupe_preview_starting_msg" : "dedupe_starting_msg"),
    cancellable: true,
    instant: true,
  });
  try {
    const payload = { action: "dedupe", dry: Boolean(dry) };
    if (anchor) payload.anchor = anchor;
    const r = await call("/api/run", payload);
    state.jobId = r.id;
    pollJob();
  } catch (err) {
    const msg = t("dedupe_start_fail", { error: err.message });
    log(msg);
    if (restoreRunningJob(prevJob, msg)) return;
    state.jobId = "";
    state.jobKind = "";
    setBusy(false);
    setProgressState({
      visible: true,
      status: "error",
      pct: 0,
      indeterminate: false,
      phase: t("phase_error"),
      meta: "",
      msg,
      cancellable: false,
      instant: true,
    });
    setMaintDisabled(false);
    syncLaunchState();
  }
}

let journalCleanPreviewSeq = 0;

function journalCleanScopeNoun(scope) {
  const s = String(scope || "invalid").toLowerCase();
  if (s === "id") return t("jclean_noun_id");
  if (s === "target") return t("jclean_noun_target");
  if (s === "all") return t("jclean_noun_all");
  return t("jclean_noun_invalid");
}

function journalCleanPayloadForScope(scope, opts = {}) {
  const mode = String(scope || "invalid").toLowerCase();
  const payload = { scope: mode };
  if (mode === "id") {
    payload.id = opts.id || journalSelected();
  } else if (mode === "target") {
    payload.target = opts.target || maintTarget();
  }
  return payload;
}

async function refreshJournalCleanPreview() {
  const scopeEl = $("journalCleanScope");
  const summaryEl = $("journalCleanPreviewSummary");
  const listEl = $("journalCleanPreviewList");
  const boxEl = $("journalCleanPreviewBox");
  const confirmEl = $("journalCleanConfirm");
  if (!scopeEl || !summaryEl) return;

  const seq = ++journalCleanPreviewSeq;
  const scope = scopeEl.value || "invalid";
  const req = journalCleanPayloadForScope(scope);

  if (boxEl && boxEl.classList) boxEl.classList.remove("is-error");
  if (listEl) {
    listEl.innerHTML = "";
    listEl.hidden = true;
  }
  if (confirmEl) confirmEl.disabled = true;

  if (scope === "id" && !req.id) {
    summaryEl.textContent = t("jclean_need_id");
    return;
  }
  if (scope === "target" && !req.target) {
    summaryEl.textContent = t("jclean_need_dir");
    return;
  }

  summaryEl.textContent = t("jclean_preview_loading");
  try {
    const res = await call("/api/journal-clean-preview", req);
    if (seq !== journalCleanPreviewSeq) return;
    const count = Number(res.matched || 0);
    const backups = Number(res.backups_matched || 0);
    const chBackups = Number(res.channel_backups_matched || 0);
    if (count === 0 && backups === 0 && chBackups === 0) {
      summaryEl.textContent = t("jclean_preview_empty");
      if (confirmEl) confirmEl.disabled = true;
      return;
    }
    const size = formatBytes(res.bytes || 0);
    const parts = [];
    if (count > 0) parts.push(t("jclean_preview_part_journals", { count }));
    if (backups > 0) parts.push(t("jclean_item_backups", { backups }));
    if (chBackups > 0) parts.push(t("jclean_item_ch_backups", { count: chBackups }));
    summaryEl.textContent = t(count > 0 ? "jclean_preview_joined_list" : "jclean_preview_joined", {
      items: parts.join(t("jclean_sep")),
      size,
    });
    const names = Array.isArray(res.names) ? res.names : [];
    if (listEl && names.length) {
      const shown = names.slice(0, 8);
      for (const name of shown) {
        const li = document.createElement("li");
        li.textContent = name;
        listEl.appendChild(li);
      }
      if (count > shown.length) {
        const more = document.createElement("li");
        more.textContent = t("jclean_preview_more", { count: count - shown.length });
        listEl.appendChild(more);
      }
      listEl.hidden = false;
    }
    if (confirmEl) confirmEl.disabled = false;
  } catch (err) {
    if (seq !== journalCleanPreviewSeq) return;
    if (boxEl && boxEl.classList) boxEl.classList.add("is-error");
    summaryEl.textContent = t("jclean_preview_fail", { error: err.message });
    if (confirmEl) confirmEl.disabled = true;
  }
}

function openJournalCleanDialog() {
  const dlg = $("journalCleanDlg");
  const scopeEl = $("journalCleanScope");
  if (!dlg || typeof dlg.showModal !== "function" || !scopeEl) {
    runJournalClean({ scope: "invalid" });
    return;
  }
  if (dlg.open && typeof dlg.close === "function") {
    dlg.close("cancel");
  }
  const hasId = Boolean(journalSelected());
  const hasTarget = Boolean(maintTarget());
  const opts = scopeEl.options || [];
  for (let i = 0; i < opts.length; i += 1) {
    if (opts[i].value === "id") opts[i].disabled = !hasId;
    if (opts[i].value === "target") opts[i].disabled = !hasTarget;
  }
  scopeEl.value = "invalid";
  dlg.showModal();
  if ($("journalCleanCancel") && typeof $("journalCleanCancel").focus === "function") {
    $("journalCleanCancel").focus();
  }
  return refreshJournalCleanPreview();
}

async function runJournalClean(opts = {}) {
  const scope = String(opts.scope || "invalid").toLowerCase();
  const dry = Boolean(opts.dry);
  const req = journalCleanPayloadForScope(scope, opts);
  if (scope === "id" && !req.id) {
    log(t("jclean_need_id"));
    return;
  }
  if (scope === "target" && !req.target) {
    log(t("jclean_need_dir"));
    return;
  }
  if (!opts.skipConfirm && !dry) {
    const bodyKey = scope === "all"
      ? "jclean_confirm_all"
      : (scope === "target"
        ? "jclean_confirm_target"
        : (scope === "id" ? "jclean_confirm_id" : "jclean_confirm_body"));
    const body = t(bodyKey, { id: req.id || "", dir: req.target || "" });
    if (!await ask(body, { title: t("dlg_jclean_title"), danger: true, okText: t("jclean_confirm_ok") })) {
      return;
    }
  }
  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.jobKind = "maint";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: t("phase_journal_clean"),
    meta: "",
    msg: t("jclean_starting_msg"),
    cancellable: false,
    instant: true,
  });
  try {
    const payload = { action: "journal-clean", ...req };
    if (dry) payload.dry = true;
    const r = await call("/api/run", payload);
    state.jobId = r.id;
    pollJob();
  } catch (err) {
    const msg = t("job_start_fail", { error: err.message });
    log(msg);
    if (restoreRunningJob(prevJob, msg)) return;
    state.jobId = "";
    state.jobKind = "";
    setBusy(false);
    setProgressState({
      visible: true,
      status: "error",
      pct: 0,
      indeterminate: false,
      phase: t("phase_error"),
      meta: "",
      msg,
      cancellable: false,
      instant: true,
    });
    setMaintDisabled(false);
    syncLaunchState();
  }
}

async function runMaint(action, title, warning, extra) {
  if (isWriteMaintAction(action, extra) && !await ensureGameNotRunning()) return;
  const context = maintContext();
  const dir = (extra && extra.target) || context.dir;
  if (!dir) {
    log(t("maint_need_dir"));
    return;
  }
  if ((action === "repair" || action === "verify" || action === "game-update") && !context.key) {
    $("maintHint").textContent = t("maint_no_region_hint");
    log(t("maint_no_region_log"));
    return;
  }

  let dlOpts = {};
  if (
    action === "repair"
    || action === "game-update"
    || action === "channel-fetch"
    || (action === "channel-switch" && extra && extra.fetch_missing)
  ) {
    try {
      dlOpts = readDownloadOptions();
    } catch (err) {
      log(t("err_dl_invalid", { error: err.message }));
      toast(err.message, "fail");
      return;
    }
  }

  const lines = [t("maint_dir_line", { dir })];
  if (warning) lines.push("", warning);
  const danger = (action === "remove" || action === "rollback") && !(extra && extra.dry);
  const okText = danger
    ? t(action === "remove" ? "maint_ok_remove" : "maint_ok_rollback")
    : t(action === "game-update" && !(extra && extra.dry) ? "maint_ok_update" : "dlg_ok");
  if (!await ask(lines.join("\n"), { title, danger, okText })) return;

  const prevJob = snapshotRunningJob();
  stopJobPoll();
  state.jobKind = "maint";
  state.jobLogCount = 0;
  state.pollErrors = 0;
  state.cancelling = false;
  state.lastJobSnap = null;
  setBusy(true);
  setMaintDisabled(true);
  setProgressState({
    visible: true,
    status: "running",
    pct: 0,
    indeterminate: true,
    phase: title || t("phase_prepare"),
    meta: "",
    msg: t("job_starting"),
    cancellable: isActionCancellable(action),
    instant: true,
  });
  try {
    const r = await call("/api/run", {
      action,
      target: dir,
      base: context.base,
      key: context.key,
      ...dlOpts,
      ...(extra || {}),
    });
    state.jobId = r.id;
    log(t("maint_started_log", { id: r.id }));
    pollJob();
  } catch (err) {
    const msg = t("job_start_fail", { error: err.message });
    log(msg);
    if (restoreRunningJob(prevJob, msg)) return;
    state.jobId = "";
    state.jobKind = "";
    setBusy(false);
    setProgressState({
      visible: true,
      status: "error",
      pct: 0,
      indeterminate: false,
      phase: t("phase_error"),
      meta: "",
      msg,
      cancellable: false,
      instant: true,
    });
    setMaintDisabled(false);
    syncLaunchState();
  }
}

$("refresh").addEventListener("click", detect);
$("addLauncher").addEventListener("click", addLauncher);
$("pickLauncher").addEventListener("click", () => pickDir(
  "launcherPath", "pickLauncher", { title: t("pick_launcher_title") }));
$("pickTargetDir").addEventListener("click", () => pickDir(
  "targetDir", "pickTargetDir", {
    title: t("pick_target_title"),
    fallbackInitial: state.defaults[state.target] || "",
    onPicked: () => { invalidatePlan(); renderRoute(); },
  }));
$("workers").addEventListener("change", saveDownloadSettings);
$("limitMbps").addEventListener("change", saveDownloadSettings);
if ($("proxyMode")) $("proxyMode").addEventListener("change", saveNetworkConfig);
if ($("proxyUrl")) $("proxyUrl").addEventListener("change", saveNetworkConfig);
if ($("optAutoCdn")) $("optAutoCdn").addEventListener("change", saveNetworkConfig);
if ($("btnProbeNetwork")) $("btnProbeNetwork").addEventListener("click", probeNetwork);
if ($("btnCreateShortcut")) $("btnCreateShortcut").addEventListener("click", createDesktopShortcut);
if ($("btnLanStart")) $("btnLanStart").addEventListener("click", startLanShare);
if ($("btnLanStop")) $("btnLanStop").addEventListener("click", stopLanShare);
if ($("btnLanCopy")) $("btnLanCopy").addEventListener("click", copyLanInfo);
if ($("btnLanProbe")) $("btnLanProbe").addEventListener("click", probeLanSender);
if ($("btnLanReceive")) $("btnLanReceive").addEventListener("click", startLanReceive);
if ($("pickLanTargetDir")) {
  $("pickLanTargetDir").addEventListener("click", () => pickDir(
    "lanTargetDir", "pickLanTargetDir", { title: t("pick_lan_target_title") }));
}
$("copyDiag").addEventListener("click", copyDiagnosticReport);
$("feedbackBtn").addEventListener("click", openFeedbackDialog);
$("fbKind").addEventListener("change", syncFeedbackFields);
$("fbSubmit").addEventListener("click", submitFeedback);
$("fbExport").addEventListener("click", () => {
  const ok = downloadDiagnosticFile(buildDiagnosticReport());
  toast(t(ok ? "fb_export_ok" : "fb_export_fail"), ok ? "ok" : "fail");
});
$("openDataDir").addEventListener("click", openDataDir);
$("updateCheck").addEventListener("click", checkUpdate);
$("updateApply").addEventListener("click", startSelfUpdate);
$("updateCancelApply").addEventListener("click", cancelSelfUpdate);
$("updateLink").addEventListener("click", (ev) => {
  if (state.lastUpdate && state.lastUpdate.status === "update" && state.lastUpdate.can_self_update) {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
    openUpdateDialog(state.lastUpdate, { force: true });
  }
});
$("updateDlg").addEventListener("cancel", (ev) => {
  if (_updateApplying || _updateLocked) {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
  }
});
$("calc").addEventListener("click", calc);
$("targetDir").addEventListener("input", () => { invalidatePlan(); renderRoute(); });
$("run").addEventListener("click", runJob);
$("cancel").addEventListener("click", cancelJob);
$("btnGameUpdatePreview").addEventListener("click", () => runMaint(
  "game-update", t("m_update_preview_title"), t("m_update_preview_warn"), { dry: true }));
$("btnGameUpdate").addEventListener("click", () => runMaint(
  "game-update", t("m_update_run_title"), t("m_update_run_warn"), { dry: false }));
$("btnRepair").addEventListener("click", () => runMaint(
  "repair", t("m_repair_title"), t("m_repair_warn")));
$("btnRollback").addEventListener("click", () => runMaint(
  "rollback", t("m_rollback_latest_title"), t("m_rollback_latest_warn")));
$("btnJournalRefresh").addEventListener("click", refreshJournals);
$("btnJournalPreview").addEventListener("click", () => {
  const id = journalSelected();
  if (!id) {
    log(t("journal_none_selected"));
    return;
  }
  runMaint("rollback", t("m_rollback_preview_title"), t("m_rollback_preview_warn"), { id, dry: true });
});
$("btnJournalRollback").addEventListener("click", () => {
  const id = journalSelected();
  if (!id) {
    log(t("journal_none_selected"));
    return;
  }
  runMaint("rollback", t("m_rollback_selected_title"), t("m_rollback_selected_warn"), { id });
});
$("btnRemove").addEventListener("click", () => runMaint(
  "remove", t("m_remove_title"), t("m_remove_warn")));
$("btnManifests").addEventListener("click", runManifests);
$("btnVerify").addEventListener("click", () => runMaint(
  "verify", t("m_verify_title"), t("m_verify_warn"), { full: false }));
$("btnVerifyFull").addEventListener("click", () => runMaint(
  "verify", t("m_verify_full_title"), t("m_verify_full_warn"), { full: true }));
$("btnRepairFull").addEventListener("click", () => runMaint(
  "repair", t("m_repair_full_title"), t("m_repair_full_warn"), { full: true }));
$("btnRemovePreview").addEventListener("click", () => runMaint(
  "remove", t("m_remove_preview_title"), t("m_remove_preview_warn"), { dry: true }));
$("btnJournalClean").addEventListener("click", openJournalCleanDialog);
if ($("journalCleanScope")) {
  $("journalCleanScope").addEventListener("change", refreshJournalCleanPreview);
}
if ($("journalCleanConfirm")) {
  $("journalCleanConfirm").addEventListener("click", () => {
    const dlg = $("journalCleanDlg");
    const scope = ($("journalCleanScope") && $("journalCleanScope").value) || "invalid";
    const req = journalCleanPayloadForScope(scope);
    if (dlg && typeof dlg.close === "function") dlg.close("ok");
    runJournalClean({ ...req, skipConfirm: true });
  });
}
$("btnAudit").addEventListener("click", runAudit);
$("btnDedupePreview").addEventListener("click", () => runDedupe(true));
$("btnDedupe").addEventListener("click", () => runDedupe(false));
$("btnDetachPreview").addEventListener("click", () => runMaint(
  "detach", t("m_detach_preview_title"), t("m_detach_preview_warn"), { dry: true }));
$("btnDetach").addEventListener("click", () => runMaint(
  "detach", t("m_detach_run_title"), t("m_detach_run_warn"), { dry: false }));
$("btnChannelExtract").addEventListener("click", () => {
  const info = state.channel;
  if (!info || !info.current) {
    log(t("channel_unknown_extract"));
    return;
  }
  runMaint("channel-extract", t("channel_extract_title"),
    t("channel_extract_warn", { dir: cnSourcesDirLabel() }),
    { server: info.current, target: info.target || "" });
});
$("clear").addEventListener("click", () => { $("log").textContent = ""; });
if ($("logFold")) {
  $("logFold").addEventListener("toggle", () => {
    if ($("logFold").open && $("log")) {
      $("log").scrollTop = $("log").scrollHeight;
    }
  });
}
$("btnLaunchGame").addEventListener("click", launchGame);
$("btnStopGame").addEventListener("click", stopGame);
$("launchDir").addEventListener("change", () => {
  try { localStorage.setItem("azp-launch-dir", $("launchDir").value || ""); } catch (e) {}
  renderQuickDirs();
  refreshProfiles();
  syncLaunchState();
});
$("optPopup").addEventListener("change", saveLaunchOptions);
$("optCustomRes").addEventListener("change", saveLaunchOptions);
$("optWidth").addEventListener("change", saveLaunchOptions);
$("optHeight").addEventListener("change", saveLaunchOptions);
$("optExtraArgs").addEventListener("change", saveLaunchOptions);
$("btnProfileSave").addEventListener("click", saveProfile);
$("btnProfileApply").addEventListener("click", applyProfile);
$("btnProfileDelete").addEventListener("click", deleteProfile);
$("versionBannerClose").addEventListener("click", () => { $("versionBanner").hidden = true; });
if ($("langSelect")) {
  $("langSelect").addEventListener("change", () => setLang($("langSelect").value, true));
}
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("focus", () => { refreshLaunchStatus(); });
}

function startLifecycleStream() {
  if (typeof EventSource !== "function" || !TOKEN) return;
  let es = null;
  const openStream = () => {
    if (es) return;
    try {
      es = new EventSource(`/api/events?token=${encodeURIComponent(TOKEN)}`);
    } catch (err) {
      es = null;
    }
  };
  const closeStream = () => {
    if (!es) return;
    try { es.close(); } catch (err) {}
    es = null;
  };
  _closeLifecycleStream = closeStream;
  openStream();
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("pagehide", closeStream);
    window.addEventListener("beforeunload", closeStream);
    window.addEventListener("pageshow", (ev) => {
      if (ev && ev.persisted) openStream();
    });
  }
}

state.lang = detectInitialLang();
applyI18n();
loadDownloadSettings();
loadLaunchOptions();
loadNetworkConfig();
refreshLanStatus();
startLifecycleStream();
detect();
refreshUpdate();