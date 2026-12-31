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
  if (!data.ok) throw new Error(data.error || `请求失败：${res.status}`);
  return data;
}

function gib(n) {
  return `${(Number(n || 0) / 2 ** 30).toFixed(2)} GiB`;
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
    link.href = result.url;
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
      throw new Error("分辨率需在 640×480 到 7680×4320 之间的整数");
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
      throw new Error("并发数需为 1 到 64 之间的整数");
    }
    opts.workers = workers;
  }
  const limitRaw = ($("limitMbps").value || "").trim();
  if (limitRaw !== "") {
    const limit = Number(limitRaw);
    if (!Number.isFinite(limit) || limit < 0 || limit > 10000) {
      throw new Error("下载限速需在 0 到 10000 MB/s 之间（0 表示不限速）");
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
    toast("诊断信息较长，已复制到剪贴板，请在页面中粘贴", "ok");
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
      toast("已复制诊断信息（已隐藏用户名）", "ok");
      log("已复制诊断信息到剪贴板（用户名已替换为 <USER>）。");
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
        toast("已复制诊断信息（已隐藏用户名）", "ok");
        log("已复制诊断信息到剪贴板（用户名已替换为 <USER>）。");
        return "execCommand";
      }
    }
  } catch (err) {
  }
  if (downloadDiagnosticFile(report)) {
    toast("剪贴板不可用，已导出 azp-diagnostic.txt", "ok");
    log("已导出诊断文件 azp-diagnostic.txt（用户名已替换为 <USER>）。");
    return "download";
  }
  toast("复制失败，请手动复制日志", "fail");
  log("复制诊断信息失败：当前环境不支持剪贴板或文件导出。");
  return "failed";
}

async function pickDir(inputId, btnId, opts = {}) {
  const input = $(inputId);
  const btn = $(btnId);
  const initial = (input.value || "").trim() || opts.fallbackInitial || "";
  if (btn) btn.disabled = true;
  try {
    const r = await call("/api/pick-dir", { initial, title: opts.title || "选择文件夹" });
    if (r.cancelled || !r.path) return;
    input.value = r.path;
    if (typeof opts.onPicked === "function") opts.onPicked(r.path);
    log(`已选择目录：${r.path}`);
  } catch (err) {
    log(`选择目录失败：${err.message}`);
    toast(`选择目录失败：${err.message}`, "fail");
  } finally {
    if (btn) btn.disabled = false;
  }
}

// 启动时自动检查发现新版本：弹窗提示，每次启动最多一次；用户跳过的版本不再提示。
function promptUpdate(result) {
  if (state.updatePrompted || !result.latest) return;
  state.updatePrompted = true;
  const store = storage();
  if (store && store.getItem(UPDATE_SKIP_KEY) === result.latest) return;
  const dlg = $("updateDlg");
  if (!dlg || typeof dlg.showModal !== "function") return;
  $("updateBody").textContent = t("dlg_update_body", {
    current: result.current || t("unknown"),
    latest: result.latest,
  });
  dlg.returnValue = "";
  dlg.addEventListener("close", () => {
    if (dlg.returnValue === "download" && result.url) {
      window.open(result.url, "_blank", "noopener");
    } else if (dlg.returnValue === "skip" && store) {
      store.setItem(UPDATE_SKIP_KEY, result.latest);
      log(`已跳过版本 ${result.latest} 的更新提示。`);
    }
  }, { once: true });
  dlg.showModal();
  $("updateDownload").focus();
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
    renderUpdate(await call("/api/update-check"));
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
  $("confirmTitle").textContent = opts.title || "请确认";
  $("confirmBody").textContent = message;
  const ok = $("confirmOk");
  ok.textContent = opts.okText || "继续";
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

function renderRoute() {
  const src = state.installs.find((x) => x.key === state.base);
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
  $("planPanel").dataset.state = state.lastPlan && state.planId ? "current" : "";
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
  for (const item of state.installs) {
    const group = item.key === "bili" ? "cn" : item.key;
    const active = group === "cn"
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
      channelHint = `<p class="hint">${escapeHtml(t("channel_line", {
        current: channelLabel(state.channel.current, state.channel.current_label),
        off: src.official ? t("ready_short") : t("missing_short"),
        bili: src.bilibili ? t("ready_short") : t("missing_short"),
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
      log(`源区：${label}`);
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
    log(`读取渠道状态失败：${err.message}`);
  }
}

async function switchChannel(to) {
  if (!await ensureGameNotRunning()) return;
  const info = state.channel;
  if (!info || !info.current) {
    log("未识别到当前渠道，无法切换。");
    return;
  }
  if (info.current === to && info.consistent !== false) return;
  const labels = info.labels || {};
  if (!info.sources || !info.sources[to]) {
    if (to === "bilibili") {
      $("maintHint").innerHTML =
        '缺少 B 服渠道源。请先'
        + '<a href="https://www.biligame.com/detail/?id=111392" target="_blank" rel="noopener">'
        + '下载 B 服启动器</a>，安装后点「提取当前渠道源」。';
      log("缺少 B 服渠道源：先安装 B 服启动器，再提取渠道源。");
    } else {
      log(`缺少${labels[to] || to}渠道源。先在同渠道客户端提取，或放到 out/cn_sources。`);
    }
    return;
  }
  const repairing = info.consistent === false;
  const text = repairing
    ? `当前渠道文件不一致，将重新写入${labels[to] || to}渠道配置与登录组件并备份现状。`
    : `将从${labels[info.current] || info.current}切换为${labels[to] || to}。\n\n`
      + "会替换客户端里的渠道配置与登录组件，切换前自动刷新当前渠道源并备份原文件，请先关闭游戏。";
  runMaint("channel-switch", repairing ? "修复渠道" : "切换渠道", text, { from: info.current, to });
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
    if (!state.base) {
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
    log(`检测完成：${launchers.map((x) => x.label).join("、") || "无"}`);
    renderVersionChanges(data.version_changes || []);
    if (data.legacy_out) {
      promptLegacyMigration(data.legacy_out, data.data_dir || "");
    }
  } catch (err) {
    $("conn").textContent = t("conn_failed");
    $("conn").className = "badge fail";
    $("cards").innerHTML = `<p class="empty">${escapeHtml(t("detect_failed_empty", { error: err.message }))}</p>`;
    log(`检测失败：${err.message}`);
  } finally {
    $("refresh").disabled = false;
  }
}

async function promptLegacyMigration(legacyOut, dataDir) {
  if (!legacyOut || state.migratePrompted) return;
  const store = storage();
  if (store && store.getItem(MIGRATE_SKIP_KEY) === legacyOut) return;
  state.migratePrompted = true;
  const lines = [
    `检测到程序旁存在旧版 out 目录：\n${legacyOut}`,
    `是否将其中的清单、账本、备份、渠道源和启动器记录迁移到新的默认数据目录？\n${dataDir}`,
  ];
  const ok = await ask(lines.join("\n\n"), { title: "迁移旧版数据目录", okText: "立即迁移" });
  if (!ok) {
    if (store) store.setItem(MIGRATE_SKIP_KEY, legacyOut);
    return;
  }
  log("正在迁移旧版数据目录，请勿关闭页面…");
  toast("正在迁移旧版数据目录…");
  try {
    const r = await call("/api/migrate-out");
    const extra = r.skipped ? `，跳过已存在 ${r.skipped} 个` : "";
    const msg = `旧版数据迁移完成：已移动 ${r.moved} 个文件${extra} → ${r.dest}`;
    log(msg);
    if (r.errors && r.errors.length) {
      log(`迁移时有 ${r.errors.length} 个文件失败：${r.errors.slice(0, 3).join("；")}`);
      toast(`迁移完成但有 ${r.errors.length} 个文件失败`, "fail");
    } else {
      toast(`已迁移 ${r.moved} 个旧版数据文件`, "ok");
    }
    await detect();
  } catch (err) {
    log(`迁移旧版数据失败：${err.message}`);
    toast(`迁移失败：${err.message}`, "fail");
  }
}

async function openDataDir() {
  try {
    const r = await call("/api/open-data-dir");
    log(`已打开数据目录：${r.path}`);
  } catch (err) {
    log(`打开数据目录失败：${err.message}`);
    toast(`打开失败：${err.message}`, "fail");
  }
}

async function addLauncher() {
  const input = $("launcherPath");
  const path = input.value.trim();
  if (!path) {
    log("请填写启动器 exe 或安装目录。");
    return;
  }
  $("addLauncher").disabled = true;
  try {
    const r = await call("/api/add-launcher", { path });
    input.value = "";
    log(`已保存启动器位置：${r.launcher}`);
    await detect();
  } catch (err) {
    log(`添加启动器失败：${err.message}`);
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
  const composition = sum ? `
    <div class="composition">
      <div class="composition-bar" role="img" aria-label="${escapeHtml(t("stat_composition_aria"))}">
        ${parts.filter((p) => p[2] > 0).map(([cls, name, v]) =>
          `<span class="${cls}" style="flex:${pct(v).toFixed(3)} 1 0" title="${escapeHtml(name)} ${pct(v).toFixed(1)}%"></span>`).join("")}
      </div>
      <div class="composition-legend">
        ${parts.map(([cls, name, v]) => `<span><i class="${cls}"></i>${escapeHtml(name)} ${pct(v).toFixed(1)}%</span>`).join("")}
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
  $("progressBox").hidden = false;
  $("planBadge").textContent = t("plan_calc_fail");
  $("planBadge").className = "badge fail";
  $("jobMsg").textContent = `${t("plan_calc_fail")}：${message}`;
  $("notes").innerHTML = `<li>${escapeHtml(message)}</li>`;
  $("run").disabled = true;
  resetCalc();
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
  state.planId = data.plan_id || "";
  $("run").disabled = !data.env_ok;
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
  toast(t(data.env_ok ? "plan_ready_toast" : "plan_env_fail_toast"),
    data.env_ok ? "ok" : "fail");
  log(`计划完成：需下载 ${gib(data.stats.download_bytes)}，新增占用 ${gib(data.need_bytes)}`);
}

async function calc() {
  if (!await ensureGameNotRunning()) return;
  const target = $("target").value;
  if (!state.base || !target) {
    log("先选择一个源区和一个目标区。");
    return;
  }
  let dlOpts = {};
  try {
    dlOpts = readDownloadOptions();
  } catch (err) {
    log(`下载设置无效：${err.message}`);
    toast(err.message, "fail");
    return;
  }
  state.lastPlan = null;
  state.planId = "";
  state.jobKind = "plan";
  $("calc").disabled = true;
  $("calc").textContent = "计算中…";
  $("planPanel").hidden = false;
  $("envPanel").hidden = true;
  $("progressBox").hidden = false;
  $("planBadge").textContent = "正在获取清单";
  $("planBadge").className = "badge";
  $("notes").innerHTML = "";
  $("run").disabled = true;
  $("bar").style.width = "0%";
  $("jobMsg").textContent = "[获取清单] 正在查询远端版本…";
  try {
    const r = await call("/api/run", {
      action: "plan",
      base: state.base,
      target,
      target_dir: $("targetDir").value.trim(),
      ...dlOpts,
    });
    state.jobId = r.id;
    log("已启动计划计算。日服首次核对可能需要几分钟。");
    pollJob();
  } catch (err) {
    showPlanError(err.message);
    log(`计算失败：${err.message}`);
  }
}

async function runJob() {
  if (!await ensureGameNotRunning()) return;
  const p = state.lastPlan;
  const planId = state.planId;
  if (!p || !planId) {
    log("计划已失效，请重新计算。");
    return;
  }
  let dlOpts = {};
  try {
    dlOpts = readDownloadOptions();
  } catch (err) {
    log(`下载设置无效：${err.message}`);
    toast(err.message, "fail");
    return;
  }
  const lines = [
    `目标目录：${p.target.dir}`,
    `硬链接 ${p.stats.link_files.toLocaleString()} 个`,
    `已就绪 ${p.stats.ready_files.toLocaleString()} 个`,
    `下载 ${p.stats.download_files.toLocaleString()} 个 / ${gib(p.stats.download_bytes)}`,
  ];
  if (!await ask(lines.join("\n"), { title: "向目标目录写入文件", okText: "开始执行" })) return;
  state.jobKind = "switch";
  $("run").disabled = true;
  $("cancel").disabled = false;
  $("progressBox").hidden = false;
  $("bar").style.width = "0%";
  $("jobMsg").textContent = "正在启动…";
  try {
    const r = await call("/api/run", { plan_id: planId, ...dlOpts });
    state.planId = "";
    state.jobId = r.id;
    log(`任务已启动：${r.id}`);
    pollJob();
  } catch (err) {
    log(`启动失败：${err.message}`);
    $("run").disabled = false;
    $("cancel").disabled = true;
  }
}

async function pollJob() {
  if (!state.jobId) return;
  try {
    const s = await call("/api/job", { id: state.jobId });
    setBusy(s.status === "running");
    const pct = s.total_files ? Math.min(100, (s.done_files / s.total_files) * 100) : 0;
    $("bar").style.width = `${pct.toFixed(1)}%`;
    $("jobMsg").textContent = `[${s.phase}] ${s.message || ""}`;
    $("log").textContent = s.logs.join("\n");
    $("log").scrollTop = $("log").scrollHeight;
    if (s.status === "running") {
      state.timer = setTimeout(pollJob, 600);
      return;
    }
    $("run").disabled = !state.planId;
    $("cancel").disabled = true;
    ["btnGameUpdatePreview", "btnGameUpdate", "btnVerify", "btnVerifyFull",
     "btnRepair", "btnRepairFull", "btnRollback", "btnRemovePreview", "btnRemove",
     "btnJournalClean", "btnManifests", "btnChannelExtract",
     "btnAudit", "btnDetachPreview", "btnDetach"]
      .forEach((id) => { $(id).disabled = false; });
    syncLaunchState();
    if (state.jobKind === "maint") {
      loadChannelInfo().then(() => { renderCards(); renderLaunchOptions(); });
    }
    if (s.status === "done") {
      if (state.jobKind === "plan" && s.result && s.result.plan) {
        showPlan(s.result.plan);
      } else if (state.jobKind === "maint" && s.result && s.result.rollback) {
        const r = s.result.rollback;
        const verb = r.dry ? "预览" : "回滚";
        $("journalHint").textContent =
          `${verb}：删除 ${r.deleted}，还原 ${r.restored}，保留 ${r.kept}`;
        log(`${verb}完成：删除 ${r.deleted}，还原 ${r.restored}，保留 ${r.kept}`);
        if (!r.dry) refreshJournals();
      } else if (state.jobKind === "maint" && s.result && s.result.verify) {
        const v = s.result.verify;
        const tag = v.full ? "全量校验" : "抽检";
        $("maintHint").textContent =
          `${tag}：缺失 ${v.missing}，大小不符 ${v.wrong}，校验不符 ${v.bad}，已核对 ${v.checked}`;
        log(`${tag}完成：缺失 ${v.missing}，大小不符 ${v.wrong}，校验不符 ${v.bad}`);
      } else if (state.jobKind === "maint" && s.result && s.result.game_update) {
        const u = s.result.game_update;
        const ver = u.old_version && u.new_version && u.old_version !== u.new_version
          ? `（${u.old_version} → ${u.new_version}）`
          : (u.new_version ? `（${u.new_version}）` : "");
        const tag = u.dry ? "更新预览" : "游戏更新完成";
        const parts = [
          `硬链接更新 ${u.linked_update}`,
          `硬链接去重 ${u.linked_dedup}${u.dedup_freed_bytes ? `（释放 ${gib(u.dedup_freed_bytes)}）` : ""}`,
          `下载 ${u.downloaded}${u.download_bytes ? `（${gib(u.download_bytes)}）` : ""}`,
        ];
        if (u.obsolete_count) parts.push(`废弃包 ${u.obsolete_count}`);
        const summary = `${tag}${ver}：${parts.join("，")}`;
        $("maintHint").textContent = summary;
        log(summary);
        if (!u.dry) refreshJournals();
      } else if (state.jobKind === "maint" && s.result && s.result.repair) {
        const r = s.result.repair;
        $("maintHint").textContent =
          `修复：重建链接 ${r.linked}，下载 ${r.downloaded}，失败 ${r.failed}`;
        log(`修复完成：重建链接 ${r.linked}，下载 ${r.downloaded}，失败 ${r.failed}`);
      } else if (state.jobKind === "maint" && s.result && s.result.journal_clean) {
        const c = s.result.journal_clean;
        $("journalHint").textContent = `${c.dry ? "将删除" : "已删除"} ${c.removed} 条失效账本`;
        log(`失效账本：${c.dry ? "将删除" : "已删除"} ${c.removed} 条`);
        if (!c.dry) refreshJournals();
      } else if (state.jobKind === "maint" && s.result && s.result.remove) {
        const r = s.result.remove;
        $("maintHint").textContent = r.dry ? "删除预览完成，未改动文件。" : "已移入回收站。";
        log(r.dry ? "删除预览完成。" : "已移入回收站。");
      } else if (state.jobKind === "maint" && s.result && s.result.manifests) {
        $("maintHint").textContent = "清单已重抓，建议重新计算计划。";
        log("清单已重抓，建议重新计算计划。");
      } else if (state.jobKind === "maint" && s.result && s.result.audit) {
        const a = s.result.audit;
        const summary = t("audit_summary", {
          saved: gib(a.saved_bytes),
          logical: gib(a.logical_bytes),
          physical: gib(a.physical_bytes),
          linked: Number(a.linked_files || 0).toLocaleString(),
          total: Number(a.total_files || 0).toLocaleString(),
        });
        $("auditHint").textContent = summary;
        log(`硬链接体检：${summary}`);
      } else if (state.jobKind === "maint" && s.result && s.result.detach) {
        const d = s.result.detach;
        const summary = d.dry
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
        $("auditHint").textContent = summary;
        log(`解除硬链接：${summary}`);
      } else {
        $("jobMsg").textContent = "完成";
        log("执行完成。");
      }
      if (state.jobKind !== "plan") toast(state.lastLog || "任务完成。", "ok");
    } else {
      const message = s.error || s.message || s.phase;
      if (state.jobKind === "plan") {
        showPlanError(message);
      } else {
        $("jobMsg").textContent = message;
      }
      log(`任务失败：${message}`);
      toast(`任务失败：${message}`, "fail");
    }
    state.jobKind = "";
    state.jobId = "";
  } catch (err) {
    setBusy(false);
    const message = `读取任务进度失败：${err.message}`;
    if (state.jobKind === "plan") showPlanError(message);
    log(message);
    state.jobId = "";
    state.jobKind = "";
  }
}

async function cancelJob() {
  if (!state.jobId) return;
  try {
    await call("/api/cancel", { id: state.jobId });
    log("已请求取消，当前阶段结束后停止。");
  } catch (err) {
    log(`取消失败：${err.message}`);
  }
}

async function openHomepage(url) {
  if (!url) return;
  try {
    await call("/api/open-url", { url });
    log(`已打开官网：${url}`);
  } catch (err) {
    log(`打开官网失败：${err.message}`);
  }
}

async function openInstaller(path) {
  if (!path) return;
  try {
    await call("/api/open-installer", { path });
    log("已启动安装包，装完点「重新检测」。");
  } catch (err) {
    log(`打开安装包失败：${err.message}`);
  }
}

const WRITE_MAINT_BUTTONS = [
  "btnGameUpdate", "btnRepair", "btnRepairFull",
  "btnRollback", "btnJournalRollback", "btnRemove", "btnChannelExtract", "btnDetach",
];

function isWriteMaintAction(action, extra) {
  if (action === "verify" || action === "manifests" || action === "journal-clean" || action === "audit") return false;
  if ((action === "game-update" || action === "rollback" || action === "remove" || action === "detach") && extra && extra.dry) {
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

  // 游戏运行时禁止计算计划、切服、切换渠道与维护写入操作
  $("calc").disabled = !canCalc();
  $("run").disabled = !state.planId || locked || busy;
  if (!busy) {
    WRITE_MAINT_BUTTONS.forEach((id) => { $(id).disabled = locked; });
  }
  if ($("btnProfileApply")) $("btnProfileApply").disabled = locked || busy || !$("profileList").value;
  if ($("btnProfileDelete")) $("btnProfileDelete").disabled = busy || !$("profileList").value;
  if ($("btnProfileSave")) $("btnProfileSave").disabled = busy || !hasDir;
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
    toast("正在启动或停止游戏，请稍候", "fail");
    return false;
  }
  await refreshLaunchStatus();
  if (state.gameRunning) {
    const msg = "游戏正在运行，请先停止游戏后再执行切换或写入操作。";
    log(msg);
    toast(msg, "fail");
    return false;
  }
  return true;
}

function renderLaunchOptions() {
  const select = $("launchDir");
  const installed = state.installs.filter((x) => x.installed && x.game);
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
    const chTag = (item.key === "cn" || item.key === "bili") && state.channel && state.channel.current
      ? ` · ${channelLabel(state.channel.current, state.channel.current_label)}` : "";
    const baseLabel = regionLabel(item.key, item.label);
    opt.textContent = `${baseLabel}${chTag}`;
    opt.dataset.key = item.key || "";
    opt.dataset.label = `${baseLabel}${chTag}`;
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
  try {
    await call("/api/open", { path });
    log(`已打开${label || "目录"}：${path}`);
  } catch (err) {
    const msg = `无法打开${label || "目录"}：${err.message}`;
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
    const r = await call("/api/profiles", { region });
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
  const region = profileRegion();
  const name = ((input && input.value) || "").trim();
  if (!name) {
    toast("请输入快照名称", "fail");
    return;
  }
  try {
    const r = await call("/api/profile-save", { region, name });
    if (input) input.value = "";
    log(`已保存配置快照：${r.name}`);
    toast(`已保存快照 ${r.name}`, "ok");
    await refreshProfiles();
    if ($("profileList")) $("profileList").value = r.name;
    syncLaunchState();
  } catch (err) {
    log(`保存配置快照失败：${err.message}`);
    toast(`保存失败：${err.message}`, "fail");
  }
}

async function applyProfile() {
  if (!await ensureGameNotRunning()) return;
  const name = $("profileList").value;
  if (!name) return;
  const region = profileRegion();
  const ok = await ask(
    `将把本地注册表配置切换为快照「${name}」，切换前会自动备份当前配置。`,
    { title: "应用配置快照", okText: "应用" },
  );
  if (!ok) return;
  try {
    await call("/api/profile-apply", { region, name });
    log(`已应用配置快照：${name}`);
    toast(`已切换到快照 ${name}`, "ok");
  } catch (err) {
    log(`应用配置快照失败：${err.message}`);
    toast(`应用失败：${err.message}`, "fail");
  }
}

async function deleteProfile() {
  const name = $("profileList").value;
  if (!name) return;
  const region = profileRegion();
  const ok = await ask(`删除本地配置快照「${name}」，删除后无法恢复。`, {
    title: "删除快照", danger: true, okText: "删除",
  });
  if (!ok) return;
  try {
    await call("/api/profile-delete", { region, name });
    log(`已删除配置快照：${name}`);
    toast(`已删除快照 ${name}`, "ok");
    await refreshProfiles();
  } catch (err) {
    log(`删除配置快照失败：${err.message}`);
    toast(`删除失败：${err.message}`, "fail");
  }
}

async function launchGame() {
  if (state.launching || state.stopping || state.gameRunning) return;
  const select = $("launchDir");
  const dir = select.value;
  if (!dir) {
    log("没有可启动的已安装客户端。");
    return;
  }
  let launchOpts = null;
  try {
    launchOpts = readLaunchOptions();
  } catch (err) {
    log(`启动参数无效：${err.message}`);
    toast(err.message, "fail");
    return;
  }
  const opt = select.selectedOptions[0];
  const label = (opt && opt.dataset.label) || "游戏";
  state.launching = true;
  syncLaunchState();
  try {
    const req = { target: dir };
    if (launchOpts) req.launch_options = launchOpts;
    const r = await call("/api/launch-game", req);
    const argsText = (r.args || []).length ? ` ${(r.args || []).join(" ")}` : "";
    state.gameRunning = true;
    log(`已启动 ${label}：${r.exe}${argsText}`);
    toast(`已启动 ${label}`, "ok");
    scheduleLaunchPoll();
  } catch (err) {
    log(`启动失败：${err.message}`);
    toast(`启动失败：${err.message}`, "fail");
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
    log("已停止运行中的游戏。");
    toast("已停止游戏", "ok");
  } catch (err) {
    log(`停止游戏失败：${err.message}`);
    toast(`停止失败：${err.message}`, "fail");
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
      items.set(item.game, {
        dir: item.game, key: item.key, base: "", label: regionLabel(item.key, item.label),
      });
    }
  }
  if (state.lastPlan && state.lastPlan.target.dir) {
    const p = state.lastPlan;
    items.set(p.target.dir, {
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
  if (items.has(current)) select.value = current;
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


function setMaintDisabled(disabled) {
  ["btnGameUpdatePreview", "btnGameUpdate", "btnVerify", "btnVerifyFull",
   "btnRepair", "btnRepairFull", "btnRollback", "btnRemovePreview", "btnRemove",
   "btnJournalClean", "btnManifests", "btnAudit", "btnDetachPreview", "btnDetach"]
    .forEach((id) => { $(id).disabled = disabled; });
}

async function refreshRegions() {
  try {
    const data = await call("/api/regions");
    const list = $("regionList");
    list.innerHTML = (data.regions || []).map((r) => `
      <li class="ok">
        <span class="env-name">${escapeHtml(r.key)} · ${escapeHtml(r.label)}</span>
        <span class="env-detail">${escapeHtml(r.app_id || "—")} / ${escapeHtml(r.folder || "—")}</span>
      </li>`).join("");
  } catch (err) {
    log(`读取区服表失败：${err.message}`);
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
    $("journalHint").textContent = `读取账本失败：${err.message}`;
  }
}

async function runManifests() {
  const base = state.base;
  const target = $("target").value;
  if (!base || !target) {
    log("先选择源区和目标区。");
    return;
  }
  if (!await ask(`重新抓取 ${base} 与 ${target} 的清单，会重新查询版本并下载清单。`,
    { title: "重抓清单" })) return;
  state.jobKind = "maint";
  setMaintDisabled(true);
  $("cancel").disabled = false;
  $("progressBox").hidden = false;
  $("bar").style.width = "0%";
  $("jobMsg").textContent = "[重抓清单] 正在启动…";
  try {
    const r = await call("/api/run", { action: "manifests", keys: [base, target] });
    state.jobId = r.id;
    pollJob();
  } catch (err) {
    log(`启动失败：${err.message}`);
    setMaintDisabled(false);
  }
}

async function runAudit() {
  state.jobKind = "maint";
  setMaintDisabled(true);
  $("cancel").disabled = false;
  $("progressBox").hidden = false;
  $("bar").style.width = "0%";
  $("jobMsg").textContent = "[硬链接体检] 正在扫描各区客户端…";
  try {
    const r = await call("/api/run", { action: "audit" });
    state.jobId = r.id;
    pollJob();
  } catch (err) {
    log(`硬链接体检启动失败：${err.message}`);
    setMaintDisabled(false);
  }
}

async function runJournalClean() {
  if (!await ask("清理目标目录已不存在的账本，有效账本不会动。",
    { title: "清理失效账本", danger: true, okText: "确认清理" })) return;
  state.jobKind = "maint";
  setMaintDisabled(true);
  $("cancel").disabled = false;
  $("progressBox").hidden = false;
  $("bar").style.width = "0%";
  $("jobMsg").textContent = "[清理账本] 正在启动…";
  try {
    const r = await call("/api/run", { action: "journal-clean" });
    state.jobId = r.id;
    pollJob();
  } catch (err) {
    log(`启动失败：${err.message}`);
    setMaintDisabled(false);
  }
}

async function runMaint(action, title, warning, extra) {
  if (isWriteMaintAction(action, extra) && !await ensureGameNotRunning()) return;
  const context = maintContext();
  const dir = context.dir;
  if (!dir) {
    log("先指定维护目录。");
    return;
  }
  if ((action === "repair" || action === "verify" || action === "game-update") && !context.key) {
    $("maintHint").textContent = "无法识别该目录的区服，请重新计算计划后再维护。";
    log("维护已阻止：目录与区服未绑定。");
    return;
  }

  let dlOpts = {};
  if (action === "repair" || action === "game-update") {
    try {
      dlOpts = readDownloadOptions();
    } catch (err) {
      log(`下载设置无效：${err.message}`);
      toast(err.message, "fail");
      return;
    }
  }

  const lines = [`目录：${dir}`];
  if (warning) lines.push("", warning);
  const danger = (action === "remove" || action === "rollback") && !(extra && extra.dry);
  const okText = danger
    ? (action === "remove" ? "移入回收站" : "确认回滚")
    : (action === "game-update" && !(extra && extra.dry) ? "开始更新" : "继续");
  if (!await ask(lines.join("\n"), { title, danger, okText })) return;

  state.jobKind = "maint";
  setMaintDisabled(true);
  $("cancel").disabled = false;
  $("progressBox").hidden = false;
  $("bar").style.width = "0%";
  $("jobMsg").textContent = "正在启动…";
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
    log(`维护任务已启动：${r.id}`);
    pollJob();
  } catch (err) {
    log(`启动失败：${err.message}`);
    setMaintDisabled(false);
  }
}

$("refresh").addEventListener("click", detect);
$("addLauncher").addEventListener("click", addLauncher);
$("pickLauncher").addEventListener("click", () => pickDir(
  "launcherPath", "pickLauncher", { title: "选择启动器安装目录" }));
$("pickTargetDir").addEventListener("click", () => pickDir(
  "targetDir", "pickTargetDir", {
    title: "选择目标目录",
    fallbackInitial: state.defaults[state.target] || "",
    onPicked: () => { invalidatePlan(); renderRoute(); },
  }));
$("workers").addEventListener("change", saveDownloadSettings);
$("limitMbps").addEventListener("change", saveDownloadSettings);
$("copyDiag").addEventListener("click", copyDiagnosticReport);
$("feedbackBtn").addEventListener("click", openFeedbackDialog);
$("fbKind").addEventListener("change", syncFeedbackFields);
$("fbSubmit").addEventListener("click", submitFeedback);
$("fbExport").addEventListener("click", () => {
  const ok = downloadDiagnosticFile(buildDiagnosticReport());
  toast(ok ? "已导出脱敏诊断报告 azp-diagnostic.txt" : "当前环境不支持导出文件", ok ? "ok" : "fail");
});
$("openDataDir").addEventListener("click", openDataDir);
$("updateCheck").addEventListener("click", checkUpdate);
$("calc").addEventListener("click", calc);
$("targetDir").addEventListener("input", () => { invalidatePlan(); renderRoute(); });
$("run").addEventListener("click", runJob);
$("cancel").addEventListener("click", cancelJob);
$("btnGameUpdatePreview").addEventListener("click", () => runMaint(
  "game-update", "预览游戏更新",
  "强制拉取最新官方启动器清单，统计需更新、可硬链接共享与旧版废弃文件，不会改动磁盘。",
  { dry: true }));
$("btnGameUpdate").addEventListener("click", () => runMaint(
  "game-update", "游戏更新到最新版",
  "按最新官方启动器清单原地更新旧文件，与同盘其他已装区共享硬链接并更新启动器索引；不触碰热更新文件。请先退出游戏和启动器。",
  { dry: false }));
$("btnRepair").addEventListener("click", () => runMaint(
  "repair", "按清单修复", "会重新下载并覆盖校验不符的文件。"));
$("btnRollback").addEventListener("click", () => runMaint(
  "rollback", "回滚最近一次写入", "按账本删除新增文件，并还原被覆盖的备份。"));
$("btnJournalRefresh").addEventListener("click", refreshJournals);
$("btnJournalPreview").addEventListener("click", () => {
  const id = journalSelected();
  if (!id) {
    log("没有可回滚的账本。");
    return;
  }
  runMaint("rollback", "预览回滚",
    "只统计会删除与还原多少，不会改动文件。", { id, dry: true });
});
$("btnJournalRollback").addEventListener("click", () => {
  const id = journalSelected();
  if (!id) {
    log("没有可回滚的账本。");
    return;
  }
  runMaint("rollback", "回滚选中账本",
    "会删除本工具新建的文件，并还原被覆盖的备份。", { id });
});
$("btnRemove").addEventListener("click", () => runMaint(
  "remove", "删除客户端目录", "整个目录会移入回收站，不是彻底删除。"));
$("btnManifests").addEventListener("click", runManifests);
$("btnVerify").addEventListener("click", () => runMaint(
  "verify", "抽检目录", "按清单抽样核对 20 个文件，不改动文件。", { full: false }));
$("btnVerifyFull").addEventListener("click", () => runMaint(
  "verify", "全量校验", "逐个核对清单里的所有文件，耗时较长。", { full: true }));
$("btnRepairFull").addEventListener("click", () => runMaint(
  "repair", "全量修复", "重新下载所有与清单不符的文件。", { full: true }));
$("btnRemovePreview").addEventListener("click", () => runMaint(
  "remove", "预览删除", "只列出会删除的内容，不会真的删除。", { dry: true }));
$("btnJournalClean").addEventListener("click", runJournalClean);
$("btnAudit").addEventListener("click", runAudit);
$("btnDetachPreview").addEventListener("click", () => runMaint(
  "detach", "预览解除硬链接",
  "统计当前目录中需要解绑的硬链接文件数与所需磁盘空间，不会改动文件。",
  { dry: true }));
$("btnDetach").addEventListener("click", () => runMaint(
  "detach", "解除硬链接",
  "将当前目录中的共享硬链接复制为独立副本（源区不受影响）。操作前会检查剩余磁盘空间；完成后可用官方启动器独立更新。",
  { dry: false }));
$("btnChannelExtract").addEventListener("click", () => {
  const info = state.channel;
  if (!info || !info.current) {
    log("没有识别到当前渠道。");
    return;
  }
  runMaint("channel-extract", "提取当前渠道源",
    "把当前客户端的渠道配置与登录组件缓存到 out/cn_sources，供之后切换使用。",
    { server: info.current });
});
$("clear").addEventListener("click", () => { $("log").textContent = ""; });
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

state.lang = detectInitialLang();
applyI18n();
loadDownloadSettings();
loadLaunchOptions();
detect();
refreshUpdate();