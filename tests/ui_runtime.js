const assert = require("assert");
const fs = require("fs");
const vm = require("vm");

function makeElement() {
  const classes = new Set();
  const attrs = new Map();
  return {
    disabled: false, hidden: true, textContent: "", innerHTML: "", value: "",
    style: {}, dataset: {}, selectedOptions: [], scrollHeight: 0, options: [],
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      toggle(c, force) {
        if (force === undefined) {
          if (classes.has(c)) { classes.delete(c); return false; }
          classes.add(c); return true;
        }
        if (force) classes.add(c); else classes.delete(c);
        return Boolean(force);
      },
      contains(c) { return classes.has(c); },
    },
    addEventListener() {},
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    querySelector: () => makeElement(),
    querySelectorAll: () => [],
    appendChild(child) {
      this.options.push(child);
      if (!this.value) this.value = child.value || "";
    },
  };
}
const elements = new Proxy({}, {
  get: (items, key) => items[key] || (items[key] = makeElement()),
});
const document = {
  querySelector: () => ({ content: "" }),
  getElementById: (id) => elements[id],
  createElement: () => makeElement(),
};
const requests = [];
let pickDirResponse = { ok: true, cancelled: false, path: "D:/Picked/AzurPromilia_TC_game" };
const pickDirRequests = [];
const launchRequests = [];
const openRequests = [];
const profileRequests = [];
const networkRequests = [];
const shortcutRequests = [];
const lanRequests = [];
const journalPreviewRequests = [];
let journalPreviewResponse = { ok: true, scope: "invalid", matched: 2, backups_matched: 3, channel_backups_matched: 2, bytes: 4096, names: ["20260101-gui.json", "20260102-gui.json"] };
let statusRequests = 0;
let stopRequests = 0;
let migrateRequests = 0;
let cancelRequests = 0;
let updateApplyRequests = 0;
let updateCancelRequests = 0;
let updateProgressQueue = [];
let runErrorOnce = "";
let jobPollHandler = null;
let launchStatusResp = { ok: true, running: false, games: [] };
const fetch = (path, options) => {
  if (path === "/api/update-apply") {
    updateApplyRequests += 1;
    const next = updateProgressQueue.length
      ? updateProgressQueue.shift()
      : { status: "downloading", downloaded: 1024, total: 4096, pct: 25, speed: 1024 };
    return Promise.resolve({ json: async () => ({ ok: true, ...next }) });
  }
  if (path === "/api/update-progress") {
    const next = updateProgressQueue.length
      ? updateProgressQueue.shift()
      : { status: "restarted", handoff_url: "http://127.0.0.1:59999/?token=next-token" };
    return Promise.resolve({ json: async () => ({ ok: true, ...next }) });
  }
  if (path === "/api/update-cancel") {
    updateCancelRequests += 1;
    return Promise.resolve({ json: async () => ({ ok: true, cancelled: true, status: "downloading" }) });
  }
  if (path === "/api/run") {
    if (runErrorOnce) {
      const errMsg = runErrorOnce;
      runErrorOnce = "";
      return Promise.resolve({ json: async () => ({ ok: false, error: errMsg }) });
    }
    requests.push(JSON.parse(options.body));
    return Promise.resolve({ json: async () => ({ ok: true, id: `job${requests.length}` }) });
  }
  if (path === "/api/job" && typeof jobPollHandler === "function") {
    return jobPollHandler(JSON.parse(options.body));
  }
  if (path === "/api/cancel") {
    cancelRequests += 1;
    return Promise.resolve({ json: async () => ({ ok: true, id: JSON.parse(options.body).id }) });
  }
  if (path === "/api/pick-dir") {
    pickDirRequests.push(JSON.parse(options.body));
    return Promise.resolve({ json: async () => pickDirResponse });
  }
  if (path === "/api/launch-status") {
    statusRequests += 1;
    return Promise.resolve({ json: async () => launchStatusResp });
  }
  if (path === "/api/stop-game") {
    stopRequests += 1;
    return Promise.resolve({ json: async () => ({ ok: true, stopped: ["AzurPromilia.exe"], running: false }) });
  }
  if (path === "/api/migrate-out") {
    migrateRequests += 1;
    return Promise.resolve({ json: async () => ({ ok: true, moved: 4, skipped: 0, errors: [], dest: "C:/AppData/azp" }) });
  }
  if (path === "/api/open") {
    openRequests.push(JSON.parse(options.body));
    return Promise.resolve({ json: async () => ({ ok: true, path: JSON.parse(options.body).path }) });
  }
  if (path === "/api/profiles") {
    profileRequests.push({ path, body: JSON.parse(options.body) });
    return Promise.resolve({ json: async () => ({ ok: true, region: "cn", profiles: [{ name: "acc1" }] }) });
  }
  if (path === "/api/profile-save" || path === "/api/profile-apply" || path === "/api/profile-delete") {
    const body = JSON.parse(options.body);
    profileRequests.push({ path, body });
    return Promise.resolve({ json: async () => ({ ok: true, name: body.name, profiles: [] }) });
  }
  if (path === "/api/network-config") {
    const body = JSON.parse(options.body);
    networkRequests.push({ path, body });
    return Promise.resolve({
      json: async () => ({
        ok: true,
        mode: body.mode || "system",
        url: body.url || "",
        auto_cdn: body.auto_cdn !== false,
      }),
    });
  }
  if (path === "/api/network-probe") {
    const body = JSON.parse(options.body);
    networkRequests.push({ path, body });
    return Promise.resolve({
      json: async () => ({
        ok: true,
        mode: body.mode || "custom",
        results: [{ host: "https://cdn-fast.example", ok: true, latency_ms: 42.3, status: 200 }],
      }),
    });
  }
  if (path === "/api/create-shortcut") {
    const body = JSON.parse(options.body);
    shortcutRequests.push(body);
    return Promise.resolve({
      json: async () => ({
        ok: true,
        name: "蓝色星原 - 国服",
        path: "C:/Desktop/蓝色星原 - 国服.lnk",
        profile: body.profile || "",
      }),
    });
  }
  if (path === "/api/lan-status") {
    return Promise.resolve({ json: async () => ({ ok: true, running: false }) });
  }
  if (path === "/api/lan-start") {
    const body = JSON.parse(options.body);
    lanRequests.push({ path, body });
    return Promise.resolve({
      json: async () => ({
        ok: true,
        running: true,
        url: "http://192.168.1.25:54321",
        pin: "482916",
        folder: "AzurPromilia_Game",
        file_count: 100,
        total_bytes: 2 * 2 ** 30,
        bytes_sent: 0,
      }),
    });
  }
  if (path === "/api/lan-stop") {
    lanRequests.push({ path });
    return Promise.resolve({ json: async () => ({ ok: true, running: false }) });
  }
  if (path === "/api/lan-probe") {
    const body = JSON.parse(options.body);
    lanRequests.push({ path, body });
    return Promise.resolve({
      json: async () => ({
        ok: true,
        url: "http://192.168.1.25:54321",
        folder: "AzurPromilia_TC_game",
        file_count: 50,
        total_bytes: 3 * 2 ** 30,
      }),
    });
  }
  if (path === "/api/detect") {
    return Promise.resolve({ json: async () => ({ ok: true, installs: [], defaults: {}, legacy_out: "", data_dir: "C:/AppData/azp", version_changes: [] }) });
  }
  if (path === "/api/journal-clean-preview") {
    const body = JSON.parse(options.body);
    journalPreviewRequests.push(body);
    return Promise.resolve({ json: async () => ({ ...journalPreviewResponse, scope: body.scope || "invalid" }) });
  }
  if (path === "/api/launch-game") {
    const body = JSON.parse(options.body);
    launchRequests.push(body);
    return Promise.resolve({
      json: async () => ({
        ok: true,
        exe: `${body.target}/AzurPromilia.exe`,
        args: ["-start=azurpromilia_launcher"],
        pid: 1234,
        running: true,
      }),
    });
  }
  return new Promise(() => {});
};
const context = { document, console, fetch, URLSearchParams, confirm: () => true, setTimeout: () => {}, clearTimeout: () => {} };
vm.createContext(context);
vm.runInContext(fs.readFileSync("azp/ui/static/i18n.js", "utf8"), context);
vm.runInContext(fs.readFileSync("azp/ui/static/app.js", "utf8"), context);

async function main() {
  vm.runInContext(`
    state.lastPlan = {
      target: { key: "global", dir: "D:/confirmed" },
      base: { game: "D:/old-source" },
      stats: { link_files: 0, ready_files: 0, download_files: 0, download_bytes: 0 },
      env_ok: true,
    };
    state.planId = "confirmed-id";
    state.base = "cn";
    state.target = "global";
  `, context);
  elements.target.value = "jp";
  elements.targetDir.value = "D:/tampered";
  await context.runJob();
  assert.deepStrictEqual(requests[0], { plan_id: "confirmed-id" });

  vm.runInContext(`state.lastPlan = {
    target: { key: "global", dir: "D:/old-target" },
    base: { game: "D:/old-source" },
  };`, context);
  elements.maintDir.value = "D:/current-cn";
  elements.maintDir.selectedOptions = [{ dataset: { key: "cn", base: "D:/current-source" } }];
  await context.runMaint("verify", "校验", "", { full: false });
  assert.strictEqual(requests[1].target, "D:/current-cn");
  assert.strictEqual(requests[1].key, "cn");
  assert.strictEqual(requests[1].base, "D:/current-source");

  elements.maintDir.selectedOptions = [{ dataset: { key: "", base: "" } }];
  await context.runMaint("repair", "修复", "", {});
  assert.strictEqual(requests.length, 2);

  await context.runMaint("game-update", "游戏更新到最新版", "", { dry: false });
  assert.strictEqual(requests.length, 2);

  elements.maintDir.value = "D:/current-cn";
  elements.maintDir.selectedOptions = [{ dataset: { key: "cn", base: "D:/current-source" } }];
  await context.runMaint("game-update", "游戏更新到最新版", "", { dry: true });
  assert.strictEqual(requests.length, 3);
  assert.strictEqual(requests[2].action, "game-update");
  assert.strictEqual(requests[2].target, "D:/current-cn");
  assert.strictEqual(requests[2].key, "cn");
  assert.strictEqual(requests[2].dry, true);

  vm.runInContext(`state.planId = "stale"; state.lastPlan = {};`, context);
  context.invalidatePlan();
  assert.strictEqual(elements.run.disabled, true);
  assert.strictEqual(elements.planPanel.hidden, true);

  context.showPlanError("offline");
  assert.strictEqual(elements.calc.disabled, false);
  assert.strictEqual(elements.calc.textContent, "计算计划");
  assert.strictEqual(elements.planBadge.textContent, "计算失败");
  assert.strictEqual(elements.run.disabled, true);

  vm.runInContext(`
    state.base = "cn";
    state.defaults = {};
    state.installs = [
      { key: "cn", label: "国服", root: "D:/cn", game: "D:/cn/game", installed: true, kind: "manjuu" },
      { key: "jp", label: "日服", root: "F:/PlayStation/AzurPromilia/YostarGames/AZUPRO_JP_Gamelauncher", game: "", installed: false, kind: "yostar" },
      { key: "global", label: "台服", root: "", game: "", installed: false, kind: "manjuu" },
    ];
  `, context);
  elements.target.options = [];
  elements.target.value = "";
  context.renderTargets();
  assert.strictEqual(elements.target.value, "jp");
  assert.strictEqual(elements.calc.disabled, false);
  assert.match(elements.target.options[0].textContent, /启动器已安装/);
  assert.match(elements.targetHint.textContent, /尚未安装游戏/);

  vm.runInContext(`state.target = "global";`, context);
  context.updateTargetHint();
  assert.strictEqual(elements.calc.disabled, true);
  assert.match(elements.targetHint.textContent, /未检测到启动器/);

  const storeMap = new Map();
  context.localStorage = {
    getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
    setItem: (k, v) => storeMap.set(k, String(v)),
  };
  let shown = 0;
  let closeCb = null;
  elements.updateDlg.showModal = () => { shown += 1; };
  elements.updateDlg.addEventListener = (ev, cb) => { if (ev === "close") closeCb = cb; };
  elements.updateDownload.focus = () => {};
  context.promptUpdate({ status: "update", current: "1.4.0", latest: "v1.5.0", url: "https://example.com" });
  assert.strictEqual(shown, 1);
  assert.match(elements.updateBody.textContent, /1\.4\.0.*v1\.5\.0/);
  context.promptUpdate({ status: "update", current: "1.4.0", latest: "v1.5.0", url: "https://example.com" });
  assert.strictEqual(shown, 1);
  elements.updateDlg.returnValue = "skip";
  closeCb();
  assert.strictEqual(storeMap.get("azp-skip-update"), "v1.5.0");
  vm.runInContext(`state.updatePrompted = false;`, context);
  context.promptUpdate({ status: "update", current: "1.4.0", latest: "v1.5.0", url: "https://example.com" });
  assert.strictEqual(shown, 1);

  // 下载设置：持久化、校验与透传
  elements.workers.value = "8";
  elements.limitMbps.value = "5.5";
  context.saveDownloadSettings();
  assert.strictEqual(storeMap.get("azp-workers"), "8");
  assert.strictEqual(storeMap.get("azp-limit-mbps"), "5.5");
  elements.workers.value = "";
  elements.limitMbps.value = "";
  context.loadDownloadSettings();
  assert.strictEqual(elements.workers.value, "8");
  assert.strictEqual(elements.limitMbps.value, "5.5");
  assert.deepStrictEqual({ ...context.readDownloadOptions() }, { workers: 8, limit_mbps: 5.5 });

  elements.workers.value = "99";
  assert.throws(() => context.readDownloadOptions(), /并发数/);
  elements.workers.value = "8";
  elements.limitMbps.value = "-1";
  assert.throws(() => context.readDownloadOptions(), /限速/);
  elements.limitMbps.value = "5.5";

  vm.runInContext(`
    state.base = "cn";
    state.target = "global";
    state.planId = "dl-plan";
    state.lastPlan = {
      target: { key: "global", dir: "D:/confirmed" },
      base: { game: "D:/src" },
      stats: { link_files: 1, ready_files: 0, download_files: 2, download_bytes: 1024 },
      env_ok: true,
    };
  `, context);
  await context.runJob();
  assert.deepStrictEqual(requests[requests.length - 1], {
    plan_id: "dl-plan",
    workers: 8,
    limit_mbps: 5.5,
  });

  // 目录选择弹窗回填并失效计划
  vm.runInContext(`state.planId = "before-pick"; state.lastPlan = { target: { dir: "D:/old" } };`, context);
  elements.targetDir.value = "D:/old";
  pickDirResponse = { ok: true, cancelled: false, path: "D:/Picked/AzurPromilia_TC_game" };
  await context.pickDir("targetDir", "pickTargetDir", {
    title: "选择目标目录",
    onPicked: () => { context.invalidatePlan(); context.renderRoute(); },
  });
  assert.strictEqual(elements.targetDir.value, "D:/Picked/AzurPromilia_TC_game");
  assert.strictEqual(elements.run.disabled, true);
  assert.strictEqual(pickDirRequests[0].initial, "D:/old");

  pickDirResponse = { ok: true, cancelled: true, path: "" };
  await context.pickDir("targetDir", "pickTargetDir", {});
  assert.strictEqual(elements.targetDir.value, "D:/Picked/AzurPromilia_TC_game");

  // 路径脱敏与诊断报告生成
  vm.runInContext(`
    state.version = "0.3.2";
    state.userHome = "D:\\\\CustomProfiles\\\\SecretName";
    state.installs = [
      { key: "cn", label: "国服", root: "C:\\\\Users\\\\Alice\\\\Games\\\\CN", game: "C:\\\\Users\\\\Alice\\\\Games\\\\CN\\\\AzurPromilia_Game", installed: true },
    ];
    state.lastPlan = {
      stats: { link_files: 10, ready_files: 2, download_files: 3, download_bytes: 1048576 },
      env: [{ name: "同卷检查", status: "ok", detail: "c:/users/Bob_01/Games 位于 NTFS" }],
    };
  `, context);
  elements.log.textContent =
    "[12:00:00] 启动器：C:\\Users\\John Doe\\Desktop\\launcher.exe\n"
    + "[12:00:01] 家目录：D:\\CustomProfiles\\SecretName\\out\n"
    + "[12:00:02] http://127.0.0.1:8000/?token=topsecret123";
  const report = context.buildDiagnosticReport();
  assert.match(report, /版本：0\.3\.2/);
  assert.match(report, /C:\\Users\\<USER>\\Games\\CN/);
  assert.match(report, /c:\/users\/<USER>\/Games/);
  assert.match(report, /C:\\Users\\<USER>\\Desktop\\launcher\.exe/);
  assert.match(report, /D:\\CustomProfiles\\<USER>\\out/);
  assert.match(report, /\?token=<REDACTED>/);
  assert.ok(!report.includes("Alice"));
  assert.ok(!report.includes("Bob_01"));
  assert.ok(!report.includes("John Doe"));
  assert.ok(!report.includes("SecretName"));
  assert.ok(!report.includes("topsecret123"));

  let copiedText = "";
  context.navigator = {
    clipboard: {
      writeText: async (text) => { copiedText = text; },
    },
  };
  const copyMode = await context.copyDiagnosticReport();
  assert.strictEqual(copyMode, "clipboard");
  assert.strictEqual(
    copiedText.replace(/^时间：.*$/m, "时间：<TS>"),
    report.replace(/^时间：.*$/m, "时间：<TS>"),
  );

  // 反馈 URL 预填与超长降级
  const bugBuilt = context.buildFeedbackUrl({
    kind: "bug",
    summary: "计算计划卡住",
    body: "路径 C:\\Users\\Alice\\test",
    includeDiag: true,
  });
  const bugUrl = new URL(bugBuilt.url);
  assert.strictEqual(bugUrl.searchParams.get("template"), "bug_report.yml");
  assert.strictEqual(bugUrl.searchParams.get("title"), "[Bug] 计算计划卡住");
  assert.strictEqual(bugUrl.searchParams.get("version"), "azp 0.3.2");
  assert.strictEqual(bugUrl.searchParams.get("source_region"), null);
  assert.strictEqual(bugUrl.searchParams.get("target_region"), null);
  assert.strictEqual(bugUrl.searchParams.get("filesystem"), null);
  assert.strictEqual(bugUrl.searchParams.get("steps"), "路径 C:\\Users\\<USER>\\test");
  assert.ok(!bugUrl.searchParams.get("logs").includes("Alice"));
  assert.strictEqual(bugBuilt.diagCopiedNeeded, false);

  elements.log.textContent = "x".repeat(8000);
  const longBuilt = context.buildFeedbackUrl({ kind: "bug", summary: "超长日志", includeDiag: true });
  assert.strictEqual(longBuilt.diagCopiedNeeded, true);
  assert.ok(longBuilt.url.length <= 5500);
  assert.match(new URL(longBuilt.url).searchParams.get("logs"), /剪贴板/);

  const featBuilt = context.buildFeedbackUrl({ kind: "feature", summary: "支持限速", body: "晚间看视频" });
  const featUrl = new URL(featBuilt.url);
  assert.strictEqual(featUrl.searchParams.get("template"), "feature_request.yml");
  assert.strictEqual(featUrl.searchParams.get("title"), "[Feature] 支持限速");
  assert.strictEqual(featUrl.searchParams.get("summary"), "支持限速");
  assert.strictEqual(featUrl.searchParams.get("extra"), "晚间看视频");

  const discBuilt = context.buildFeedbackUrl({ kind: "discussion" });
  assert.strictEqual(discBuilt.url, "https://github.com/username-1234567/azurpromilia-switcher/discussions");

  // 启动游戏面板：填充已安装区、启动后锁定防多开、游戏退出后恢复
  vm.runInContext(`
    state.channel = { current_label: "官服" };
    state.gameRunning = false;
    state.launching = false;
    state.installs = [
      { key: "cn", label: "国服", game: "D:/CN/AzurPromilia_Game", installed: true },
      { key: "jp", label: "日服", game: "", installed: false },
    ];
  `, context);
  elements.launchDir.options = [];
  elements.launchDir.value = "";
  elements.route.dataset.busy = "";
  context.renderLaunchOptions();
  assert.strictEqual(elements.launchDir.value, "D:/CN/AzurPromilia_Game");
  assert.strictEqual(elements.btnLaunchGame.disabled, false);
  assert.strictEqual(elements.launchDir.disabled, false);
  elements.launchDir.selectedOptions = [{ dataset: { label: "国服 · 官服" } }];
  // 启动后自动切换为停止按钮并锁定切服/写入按钮
  await context.launchGame();
  assert.strictEqual(launchRequests.length, 1);
  assert.strictEqual(launchRequests[0].target, "D:/CN/AzurPromilia_Game");
  assert.strictEqual(elements.btnLaunchGame.hidden, true);
  assert.strictEqual(elements.btnStopGame.hidden, false);
  assert.strictEqual(elements.btnStopGame.disabled, false);
  assert.strictEqual(elements.launchDir.disabled, true);
  assert.strictEqual(elements.calc.disabled, true);
  assert.strictEqual(elements.run.disabled, true);
  assert.strictEqual(elements.btnGameUpdate.disabled, true);
  assert.strictEqual(elements.btnRepair.disabled, true);
  assert.strictEqual(elements.btnRemove.disabled, true);
  await context.launchGame();
  assert.strictEqual(launchRequests.length, 1);

  // 游戏运行期间计算计划、切服与写入操作均被拦截
  launchStatusResp = { ok: true, running: true, games: ["AzurPromilia.exe"] };
  const reqCountBeforeBlocked = requests.length;
  elements.target.value = "jp";
  vm.runInContext(`state.base = "cn"; state.planId = "blocked-plan"; state.lastPlan = {
    target: { key: "global", dir: "D:/t" }, base: { game: "D:/s" },
    stats: { link_files: 1, ready_files: 0, download_files: 0, download_bytes: 0 },
  };`, context);
  await context.calc();
  await context.runJob();
  await context.runMaint("repair", "修复", "", {});
  assert.strictEqual(requests.length, reqCountBeforeBlocked);
  // 只读预览仍允许执行
  await context.runMaint("verify", "校验", "", { full: false });
  assert.strictEqual(requests.length, reqCountBeforeBlocked + 1);
  elements.route.dataset.busy = "";
  vm.runInContext(`state.jobId = ""; state.jobKind = "";`, context);

  // 点击停止按钮后调用 /api/stop-game 并恢复启动与写入按钮
  launchStatusResp = { ok: true, running: false, games: [] };
  await context.stopGame();
  assert.strictEqual(stopRequests, 1);
  assert.strictEqual(elements.btnLaunchGame.hidden, false);
  assert.strictEqual(elements.btnStopGame.hidden, true);
  assert.strictEqual(elements.btnLaunchGame.disabled, false);
  assert.strictEqual(elements.launchDir.disabled, false);
  assert.strictEqual(elements.btnGameUpdate.disabled, false);
  assert.strictEqual(elements.btnLaunchGame.textContent, "启动");

  // 旧版 out 目录迁移弹窗：取消后记录跳过，确认后调用 /api/migrate-out
  vm.runInContext(`state.migratePrompted = false;`, context);
  context.confirm = () => false;
  await context.promptLegacyMigration("D:/Old/out", "C:/AppData/azp");
  assert.strictEqual(migrateRequests, 0);
  assert.strictEqual(storeMap.get("azp-skip-migrate"), "D:/Old/out");
  vm.runInContext(`state.migratePrompted = false;`, context);
  context.confirm = () => true;
  await context.promptLegacyMigration("D:/Old/out", "C:/AppData/azp");
  assert.strictEqual(migrateRequests, 0); // 已跳过不再重复弹窗
  storeMap.delete("azp-skip-migrate");
  await context.promptLegacyMigration("D:/Old/out", "C:/AppData/azp");
  assert.strictEqual(migrateRequests, 1);

  // Unity 启动参数持久化、校验与透传
  elements.optPopup.checked = true;
  elements.optCustomRes.checked = true;
  elements.optWidth.value = "2560";
  elements.optHeight.value = "1440";
  elements.optExtraArgs.value = "-screen-fullscreen 0";
  context.saveLaunchOptions();
  elements.optPopup.checked = false;
  elements.optCustomRes.checked = false;
  elements.optWidth.value = "1920";
  elements.optHeight.value = "1080";
  elements.optExtraArgs.value = "";
  context.loadLaunchOptions();
  assert.strictEqual(elements.optPopup.checked, true);
  assert.strictEqual(elements.optCustomRes.checked, true);
  assert.strictEqual(elements.optWidth.value, "2560");
  assert.strictEqual(elements.optHeight.value, "1440");
  assert.strictEqual(elements.optExtraArgs.value, "-screen-fullscreen 0");
  assert.deepStrictEqual(
    { ...context.readLaunchOptions() },
    { popupwindow: true, custom_resolution: true, width: 2560, height: 1440, extra_args: "-screen-fullscreen 0" },
  );

  vm.runInContext(`state.gameRunning = false; state.launching = false; state.stopping = false;`, context);
  elements.launchDir.value = "D:/CN/AzurPromilia_Game";
  elements.launchDir.selectedOptions = [{ dataset: { label: "国服" } }];
  await context.launchGame();
  assert.deepStrictEqual(launchRequests[launchRequests.length - 1].launch_options, {
    popupwindow: true,
    custom_resolution: true,
    width: 2560,
    height: 1440,
    extra_args: "-screen-fullscreen 0",
  });

  // 快捷目录打开与版本变化提醒条
  await context.openQuickDir("D:/CN/Shots", "截图");
  assert.strictEqual(openRequests.length, 1);
  assert.strictEqual(openRequests[0].path, "D:/CN/Shots");
  context.renderVersionChanges([{ key: "cn", label: "国服", from: "1.0.1", to: "1.0.2" }]);
  assert.strictEqual(elements.versionBanner.hidden, false);
  assert.match(elements.versionBannerText.textContent, /1\.0\.1.*1\.0\.2/);
  context.renderVersionChanges([]);
  assert.strictEqual(elements.versionBanner.hidden, true);

  // 硬链接体检与解除硬链接
  const beforeAudit = requests.length;
  await context.runAudit();
  assert.strictEqual(requests[beforeAudit].action, "audit");

  elements.maintDir.value = "D:/current-global";
  elements.maintDir.selectedOptions = [{ dataset: { key: "global", base: "D:/current-cn" } }];
  await context.runMaint("detach", "预览解除硬链接", "", { dry: true });
  assert.strictEqual(requests[requests.length - 1].action, "detach");
  assert.strictEqual(requests[requests.length - 1].dry, true);

  // 本地配置快照保存与删除
  vm.runInContext(`
    state.gameRunning = false;
    state.installs = [{ key: "cn", label: "国服", game: "D:/CN/AzurPromilia_Game", installed: true }];
  `, context);
  elements.launchDir.value = "D:/CN/AzurPromilia_Game";
  elements.profileName.value = "main_acc";
  await context.saveProfile();
  assert.ok(profileRequests.some((r) => r.path === "/api/profile-save" && r.body.name === "main_acc"));
  elements.profileList.value = "main_acc";
  await context.applyProfile();
  assert.ok(profileRequests.some((r) => r.path === "/api/profile-apply" && r.body.name === "main_acc"));
  await context.deleteProfile();
  assert.ok(profileRequests.some((r) => r.path === "/api/profile-delete" && r.body.name === "main_acc"));

  // 系统/浏览器多语言自动识别与切换（zh-CN / zh-TW / ja）
  const i18n = context.AZP_I18N;
  assert.strictEqual(i18n.detectLang({ browserLangs: ["ja-JP", "en-US"], sysLang: "zh-CN" }), "ja");
  assert.strictEqual(i18n.detectLang({ browserLangs: ["zh-HK"], sysLang: "zh-CN" }), "zh-TW");
  assert.strictEqual(i18n.detectLang({ browserLangs: ["en-US"], sysLang: "ja" }), "ja");
  assert.strictEqual(i18n.detectLang({ browserLangs: ["en-US"], sysLang: "zh-TW" }), "zh-TW");
  assert.strictEqual(i18n.detectLang({ urlLang: "ja", savedLang: "zh-TW", browserLang: "zh-CN" }), "ja");
  assert.strictEqual(i18n.detectLang({ savedLang: "zh-TW", browserLang: "ja-JP" }), "zh-TW");
  assert.strictEqual(i18n.detectLang({ browserLang: "en-US", sysLang: "" }), "zh-CN");

  context.setLang("ja", true);
  assert.strictEqual(storeMap.get("azp-lang"), "ja");
  assert.strictEqual(elements.langSelect.value, "ja");
  assert.strictEqual(context.regionLabel("jp", "日服"), "日本版");
  assert.strictEqual(elements.btnLaunchGame.textContent, "起動");
  context.renderVersionChanges([{ key: "jp", label: "日服", from: "1.0", to: "1.1" }]);
  assert.match(elements.versionBannerText.textContent, /バージョン更新を検出.*日本版 1\.0 → 1\.1/);

  context.setLang("zh-TW", true);
  assert.strictEqual(storeMap.get("azp-lang"), "zh-TW");
  assert.strictEqual(context.regionLabel("cn", "国服"), "國服");
  assert.strictEqual(elements.btnLaunchGame.textContent, "啟動");

  // 切换语言时必须保留已选中的 target，避免与已计算计划不一致
  vm.runInContext(`
    state.base = "cn";
    state.target = "jp";
    state.planId = "jp-plan";
    state.lastPlan = {
      base: { game: "D:/cn" },
      target: { key: "jp", label: "日服", dir: "D:/AZUPRO_JP" },
      stats: { link_files: 1, ready_files: 0, download_files: 0, download_bytes: 0, total_bytes: 10 },
      env_ok: true,
    };
    state.installs = [
      { key: "cn", label: "国服", root: "D:/cn", game: "D:/cn", installed: true, kind: "manjuu" },
      { key: "global", label: "台服", root: "D:/gl", game: "", installed: false, kind: "manjuu" },
      { key: "jp", label: "日服", root: "D:/jp", game: "", installed: false, kind: "yostar" },
    ];
  `, context);
  context.setLang("ja", false);
  assert.strictEqual(vm.runInContext("state.target", context), "jp");
  assert.strictEqual(elements.target.value, "jp");
  assert.strictEqual(vm.runInContext("state.planId", context), "jp-plan");

  // i18n 三语词条完整度校验（zh-CN / zh-TW / ja 键集合完全一致且非空）
  const cnKeys = Object.keys(i18n.MESSAGES["zh-CN"]).sort();
  for (const locale of ["zh-TW", "ja"]) {
    const locKeys = Object.keys(i18n.MESSAGES[locale]).sort();
    assert.deepStrictEqual(locKeys, cnKeys, `locale ${locale} key mismatch`);
    for (const k of cnKeys) {
      assert.ok(String(i18n.MESSAGES[locale][k]).length > 0, `empty ${locale}.${k}`);
    }
  }

  // 字节进度优先 + 速率与 ETA 格式化
  assert.strictEqual(context.calcProgressPct({ done_bytes: 50, total_bytes: 200, done_files: 9, total_files: 10 }), 25);
  assert.strictEqual(context.calcProgressPct({ done_bytes: 0, total_bytes: 0, done_files: 3, total_files: 10 }), 30);
  const rateTextCn = context.formatSpeedEta({ speed_bps: 10 * 2 ** 20, eta_sec: 120 });
  assert.match(rateTextCn, /10\.00 MiB\/s/);
  assert.match(rateTextCn, /2/);

  // 增量追加日志：不覆盖先前本地日志
  elements.log.textContent = "[10:00:00] 已有本地日志";
  vm.runInContext("state.jobLogCount = 0;", context);
  context.appendJobLogs(["line1", "line2"]);
  assert.strictEqual(elements.log.textContent, "[10:00:00] 已有本地日志\nline1\nline2");
  context.appendJobLogs(["line1", "line2", "line3"]);
  assert.strictEqual(elements.log.textContent, "[10:00:00] 已有本地日志\nline1\nline2\nline3");

  // setMaintDisabled 必须覆盖提取渠道源与账本回滚按钮
  context.setMaintDisabled(true);
  assert.strictEqual(elements.btnChannelExtract.disabled, true);
  assert.strictEqual(elements.btnJournalPreview.disabled, true);
  assert.strictEqual(elements.btnJournalRollback.disabled, true);
  context.setMaintDisabled(false);
  assert.strictEqual(elements.btnChannelExtract.disabled, false);
  assert.strictEqual(elements.btnJournalPreview.disabled, false);
  assert.strictEqual(elements.btnJournalRollback.disabled, false);

  // 页面刷新自动接管后台运行中任务
  vm.runInContext(`state.jobId = ""; state.jobKind = "";`, context);
  context.attachActiveJob({ id: "running-job-99", kind: "maint", action: "verify" });
  assert.strictEqual(vm.runInContext("state.jobId", context), "running-job-99");
  assert.strictEqual(vm.runInContext("state.jobKind", context), "maint");
  assert.strictEqual(elements.cancel.disabled, false);
  assert.strictEqual(elements.progressBox.hidden, false);

  // 配置快照接口携带 target 目录，便于后端读取 app.info 识别真实注册表键
  assert.ok(profileRequests.some((r) => r.path === "/api/profile-save" && r.body.target === "D:/CN/AzurPromilia_Game"));
  assert.ok(profileRequests.some((r) => r.path === "/api/profile-apply" && r.body.target === "D:/CN/AzurPromilia_Game"));

  context.setLang("zh-CN", false);

  // 进度条不定态 / 确定态 / 终态 / ARIA / 语义状态与 i18n 切换
  context.renderJobProgress({
    id: "j-indet", kind: "maint", action: "audit", status: "running",
    phase: "硬链接体检", phase_key: "audit", message: "正在扫描…",
    done_files: 0, total_files: 0, done_bytes: 0, total_bytes: 0,
    indeterminate: true, cancellable: true,
  });
  assert.strictEqual(elements.progressBox.hidden, false);
  assert.strictEqual(elements.progressBox.dataset.status, "running");
  assert.strictEqual(elements.progressBar.classList.contains("is-indeterminate"), true);
  assert.strictEqual(elements.progressBar.getAttribute("aria-valuenow"), null);
  assert.strictEqual(elements.jobPct.textContent, "进行中…");
  assert.strictEqual(elements.jobMeta.hidden, true);
  assert.strictEqual(elements.cancel.hidden, false);
  assert.strictEqual(elements.cancel.disabled, false);

  context.renderJobProgress({
    id: "j-dl", kind: "switch", action: "switch", status: "running",
    phase: "下载差异", phase_key: "download",
    phase_args: { kind: "download", done: 12, total: 100 },
    message: "下载 12/100",
    done_files: 12, total_files: 100, done_bytes: 512 * 2 ** 20, total_bytes: 1024 * 2 ** 20,
    indeterminate: false, cancellable: true, speed_bps: 10 * 2 ** 20, eta_sec: 50,
  });
  assert.strictEqual(elements.progressBar.classList.contains("is-indeterminate"), false);
  assert.strictEqual(elements.bar.style.width, "50.0%");
  assert.strictEqual(elements.progressBar.getAttribute("aria-valuenow"), "50");
  assert.strictEqual(elements.jobPct.textContent, "50.0%");
  assert.strictEqual(elements.jobMeta.hidden, false);
  assert.match(elements.jobMeta.textContent, /512\.0 MiB \/ 1\.00 GiB/);
  assert.match(elements.jobMeta.textContent, /10\.00 MiB\/s/);
  assert.match(elements.jobMsg.textContent, /下载 12\/100/);
  assert.ok(!elements.jobMsg.textContent.includes("[下载差异]"));

  // 切换到日语时实时刷新进度阶段与明细文案
  context.setLang("ja", false);
  assert.strictEqual(elements.jobPhase.textContent, "差分ダウンロード");
  assert.match(elements.jobMsg.textContent, /取得 12\/100/);
  context.setLang("zh-CN", false);

  // 无字节统计的任务完成时进度条满格 100%、展示具体任务结果摘要且不弹右下角 toast
  const toastsBefore = elements.toasts.options.length;
  context.renderJobProgress({
    id: "j-done", kind: "maint", action: "audit", status: "done",
    phase: "完成", phase_key: "done", message: "已完成",
    done_files: 0, total_files: 0, done_bytes: 0, total_bytes: 0,
    indeterminate: false, cancellable: false,
    result: {
      audit: {
        saved_bytes: 2 * 2 ** 30,
        logical_bytes: 5 * 2 ** 30,
        physical_bytes: 3 * 2 ** 30,
        linked_files: 120,
        total_files: 200,
      },
    },
  });
  assert.strictEqual(elements.progressBox.dataset.status, "done");
  assert.strictEqual(elements.jobPhase.textContent, "硬链接体检 · 已完成");
  assert.match(elements.jobMsg.textContent, /已节省 2\.00 GiB/);
  assert.strictEqual(elements.bar.style.width, "100.0%");
  assert.strictEqual(elements.jobPct.textContent, "100%");
  assert.strictEqual(elements.jobMeta.hidden, true);
  assert.strictEqual(elements.progressBar.classList.contains("is-indeterminate"), false);
  assert.strictEqual(elements.progressBar.getAttribute("aria-valuenow"), "100");
  assert.strictEqual(elements.cancel.hidden, true);
  assert.strictEqual(elements.cancel.disabled, true);
  assert.strictEqual(elements.toasts.options.length, toastsBefore);

  // 任务完成后切换语言，任务面板里的任务名与具体结果摘要同步切换
  context.setLang("ja", false);
  assert.strictEqual(elements.jobPhase.textContent, "ハードリンク診断 · 完了");
  assert.match(elements.jobMsg.textContent, /節約容量 2\.00 GiB/);
  context.setLang("zh-CN", false);

  // 任务失败时在任务面板直接展示具体失败原因，且不弹右下角 toast
  vm.runInContext(`state.jobId = "job-err-1"; state.jobKind = "maint";`, context);
  jobPollHandler = () => Promise.resolve({
    json: async () => ({
      ok: true,
      id: "job-err-1",
      kind: "maint",
      action: "repair",
      status: "error",
      phase: "失败",
      phase_key: "error",
      error: "3 个文件修复失败，可运行 repair --full",
    }),
  });
  const toastsBeforeErr = elements.toasts.options.length;
  await context.pollJob();
  jobPollHandler = null;
  assert.strictEqual(elements.progressBox.dataset.status, "error");
  assert.strictEqual(elements.jobPhase.textContent, "按清单修复 · 失败");
  assert.strictEqual(elements.jobMsg.textContent, "3 个文件修复失败，可运行 repair --full");
  assert.strictEqual(elements.toasts.options.length, toastsBeforeErr);

  // 计算计划存在致命项时，卡片切为 warn 警告态，标题直标“有致命项”，不重复“计划完成：”
  context.renderJobProgress({
    id: "j-plan-warn", kind: "plan", action: "plan", status: "done",
    phase: "完成", phase_key: "done",
    result: {
      plan: {
        env_ok: false,
        need_bytes: 31.31 * 2 ** 30,
        stats: { download_bytes: 31.31 * 2 ** 30 },
      },
    },
  });
  assert.strictEqual(elements.progressBox.dataset.status, "warn");
  assert.strictEqual(elements.jobPhase.textContent, "计算计划 · 有致命项");
  assert.strictEqual(elements.jobMsg.textContent, "需下载 31.31 GiB · 新增占用 31.31 GiB");

  // 不可取消任务（journal-clean）不显示取消按钮
  await context.runJournalClean();
  assert.strictEqual(elements.cancel.hidden, true);
  assert.strictEqual(elements.cancel.disabled, true);

  // 启动失败时必须复位取消按钮并展示错误态（不能卡在“正在启动…”）
  runErrorOnce = "已有任务在运行";
  await context.runAudit();
  assert.strictEqual(elements.progressBox.dataset.status, "error");
  assert.strictEqual(elements.cancel.hidden, true);
  assert.strictEqual(elements.cancel.disabled, true);
  assert.match(elements.jobMsg.textContent, /已有任务在运行/);

  // 取消防连点：点击后立刻禁用并显示“取消中…”
  vm.runInContext(`state.jobId = "job-cancel-1"; state.cancelling = false;`, context);
  elements.cancel.hidden = false;
  elements.cancel.disabled = false;
  cancelRequests = 0;
  await context.cancelJob();
  await context.cancelJob();
  assert.strictEqual(cancelRequests, 1);
  assert.strictEqual(elements.cancel.disabled, true);
  assert.strictEqual(elements.cancel.textContent, "取消中…");

  // 轮询短暂失败自动重试，超过上限才进入错误态并清理取消按钮
  vm.runInContext(`state.jobId = "job-flaky"; state.jobKind = "maint"; state.pollErrors = 0; state.cancelling = false;`, context);
  elements.cancel.hidden = false;
  elements.cancel.disabled = false;
  jobPollHandler = () => Promise.reject(new Error("network blip"));
  await context.pollJob();
  assert.strictEqual(vm.runInContext("state.jobId", context), "job-flaky");
  assert.match(elements.jobMsg.textContent, /正在重试（1\/3）/);
  await context.pollJob();
  assert.match(elements.jobMsg.textContent, /正在重试（2\/3）/);
  await context.pollJob();
  assert.strictEqual(vm.runInContext("state.jobId", context), "");
  assert.strictEqual(elements.progressBox.dataset.status, "error");
  assert.strictEqual(elements.cancel.hidden, true);
  assert.strictEqual(elements.cancel.disabled, true);
  jobPollHandler = null;

  // 文件来源构成比例条：极小非零差异显示 <0.1% 而非 0.0%，且 aria-label 包含完整占比
  context.renderStats({
    link_files: 1000,
    link_bytes: 70 * 2 ** 30,
    reuse_files: 0,
    reuse_bytes: 0,
    ready_files: 0,
    ready_bytes: 0,
    download_files: 5,
    download_bytes: 20 * 2 ** 20,
    total_bytes: 70 * 2 ** 30 + 20 * 2 ** 20,
  });
  assert.match(elements.stats.innerHTML, /需下载<b>&lt;0\.1%<\/b>/);
  assert.ok(!elements.stats.innerHTML.includes("需下载<b>0.0%</b>"));
  assert.match(elements.stats.innerHTML, /aria-label="文件来源构成：[^"]*需下载 &lt;0\.1%/);

  // 环境检查存在致命项（env_ok=false）时，执行硬链接体检等维护任务后「开始执行」必须保持禁用且不可执行
  context.showPlan({
    plan_id: "fatal-plan-id",
    base: { key: "cn", label: "国服", game: "D:/CN/AzurPromilia_Game" },
    target: { key: "global", label: "台服", dir: "E:/Global/AzurPromilia_TC_game" },
    stats: { link_files: 0, link_bytes: 0, reuse_files: 0, reuse_bytes: 0, ready_files: 0, ready_bytes: 0, download_files: 1, download_bytes: 1024, total_bytes: 1024 },
    need_bytes: 1024,
    env_ok: false,
    env: [{ name: "同卷检查", status: "fail", detail: "源区与目标区不在同一分区" }],
    notes: [],
  });
  assert.strictEqual(elements.run.disabled, true);
  assert.strictEqual(vm.runInContext("state.planId", context), "");

  // 即使收到异常非空 planId，维护任务（如硬链接体检）结束后也不得放开执行按钮
  vm.runInContext(`state.planId = "stale-fatal-id";`, context);
  jobPollHandler = () => Promise.resolve({
    json: async () => ({
      ok: true,
      id: "audit-job-1",
      kind: "maint",
      action: "audit",
      status: "done",
      phase: "完成",
      phase_key: "done",
      message: "已完成",
      result: { audit: { saved_bytes: 0, logical_bytes: 0, physical_bytes: 0, linked_files: 0, total_files: 0 } },
    }),
  });
  await context.runAudit();
  await context.pollJob();
  jobPollHandler = null;
  context.syncLaunchState();
  assert.strictEqual(elements.run.disabled, true);
  const reqCountBeforeFatalRun = requests.length;
  await context.runJob();
  assert.strictEqual(requests.length, reqCountBeforeFatalRun);

  context.setLang("zh-CN", false);

  // 多端硬链接去重：不足 2 端拦截、预览免确认且带 anchor、执行受运行拦截、终态摘要与告警态
  vm.runInContext(`
    state.gameRunning = false;
    state.base = "cn";
    state.installs = [
      { key: "cn", label: "国服", game: "D:/CN/AzurPromilia_Game", installed: true },
    ];
  `, context);
  const reqBeforeDedupeShort = requests.length;
  await context.runDedupe(true);
  assert.strictEqual(requests.length, reqBeforeDedupeShort);
  assert.match(elements.auditHint.textContent, /2 个/);

  vm.runInContext(`
    state.installs = [
      { key: "cn", label: "国服", game: "D:/CN/AzurPromilia_Game", installed: true },
      { key: "global", label: "台服", game: "D:/GL/AzurPromilia_TC_game", installed: true },
      { key: "jp", label: "日服", game: "D:/JP/AZUPRO_JP", installed: true },
    ];
  `, context);
  await context.runDedupe(true);
  assert.deepStrictEqual(requests[requests.length - 1], {
    action: "dedupe",
    dry: true,
    anchor: "D:/CN/AzurPromilia_Game",
  });

  // 游戏运行时预览允许、正式去重被拦截
  launchStatusResp = { ok: true, running: true, games: ["AzurPromilia.exe"] };
  const reqBeforeDedupeRunBlocked = requests.length;
  await context.runDedupe(false);
  assert.strictEqual(requests.length, reqBeforeDedupeRunBlocked);
  launchStatusResp = { ok: true, running: false, games: [] };
  await context.runDedupe(false);
  assert.deepStrictEqual(requests[requests.length - 1], {
    action: "dedupe",
    dry: false,
    anchor: "D:/CN/AzurPromilia_Game",
  });

  // 去重结果摘要（正常完成 + 跨盘不足 2 端告警态 + 日语切换）
  context.renderJobProgress({
    id: "j-dedupe-done", kind: "maint", action: "dedupe", status: "done",
    phase: "完成", phase_key: "done",
    result: {
      dedupe: {
        eligible_dirs: 3, deduped_files: 120, freed_bytes: 5 * 2 ** 30,
        already_shared: 30, dry: false,
      },
    },
  });
  assert.strictEqual(elements.progressBox.dataset.status, "done");
  assert.strictEqual(elements.jobPhase.textContent, "硬链接去重 · 已完成");
  assert.match(elements.jobMsg.textContent, /已去重 120 个文件，释放 5\.00 GiB/);
  context.setLang("ja", false);
  assert.strictEqual(elements.jobPhase.textContent, "重複排除 · 完了");
  assert.match(elements.jobMsg.textContent, /120 件を重複排除し 5\.00 GiB 節約/);
  context.setLang("zh-CN", false);

  context.renderJobProgress({
    id: "j-dedupe-warn", kind: "maint", action: "dedupe", status: "done",
    phase: "完成", phase_key: "done",
    result: {
      dedupe: {
        eligible_dirs: 0, deduped_files: 0, freed_bytes: 0,
        already_shared: 0, dry: true,
      },
    },
  });
  assert.strictEqual(elements.progressBox.dataset.status, "warn");
  assert.match(elements.jobMsg.textContent, /同盘不足 2 个可用客户端/);

  // 代理配置与 CDN 测速
  elements.proxyMode.value = "custom";
  elements.proxyUrl.value = "socks5://127.0.0.1:1080";
  elements.optAutoCdn.checked = true;
  await context.saveNetworkConfig();
  assert.strictEqual(elements.proxyUrl.disabled, false);
  await context.probeNetwork();
  assert.ok(networkRequests.some((r) => r.path === "/api/network-probe" && r.body.url === "socks5://127.0.0.1:1080"));
  assert.match(elements.networkHint.textContent, /cdn-fast\.example 42ms/);

  // 桌面快捷方式生成（联动快照）
  vm.runInContext(`
    state.gameRunning = false;
    state.installs = [{ key: "cn", label: "国服", game: "D:/CN/AzurPromilia_Game", installed: true }];
  `, context);
  elements.launchDir.value = "D:/CN/AzurPromilia_Game";
  elements.profileList.value = "main_acc";
  elements.optShortcutProfile.checked = true;
  await context.createDesktopShortcut();
  assert.strictEqual(shortcutRequests.length, 1);
  assert.strictEqual(shortcutRequests[0].target, "D:/CN/AzurPromilia_Game");
  assert.strictEqual(shortcutRequests[0].profile, "main_acc");

  // 局域网快传：开启分享、校验远端、发起接收任务与结果渲染
  elements.maintDir.value = "D:/CN/AzurPromilia_Game";
  await context.startLanShare();
  assert.strictEqual(elements.btnLanStart.hidden, true);
  assert.strictEqual(elements.btnLanStop.hidden, false);
  assert.match(elements.lanShareInfo.textContent, /192\.168\.1\.25:54321/);
  await context.stopLanShare();
  assert.strictEqual(elements.btnLanStart.hidden, false);

  elements.lanUrl.value = "http://192.168.1.25:54321";
  elements.lanPin.value = "482916";
  elements.lanTargetDir.value = "";
  await context.probeLanSender();
  assert.strictEqual(elements.lanTargetDir.value, "D:/AzurPromilia_TC_game");
  await context.startLanReceive();
  const lanReq = requests[requests.length - 1];
  assert.strictEqual(lanReq.action, "lan-receive");
  assert.strictEqual(lanReq.pin, "482916");
  assert.strictEqual(lanReq.target, "D:/AzurPromilia_TC_game");

  context.renderJobProgress({
    id: "j-lan-done", kind: "maint", action: "lan-receive", status: "done",
    phase: "完成", phase_key: "done",
    result: {
      lan_receive: { linked: 80, downloaded: 12, downloaded_bytes: 2 * 2 ** 30, skipped: 5 },
    },
  });
  assert.match(elements.jobMsg.textContent, /硬链接复用 80/);

  // 程序内自更新：可自动更新弹窗、进度渲染、取消与同标签页无缝交接
  context.renderUpdate({
    status: "update",
    current: "0.5.0",
    latest: "v0.6.0",
    url: "https://github.com/username-1234567/azurpromilia-switcher/releases/tag/v0.6.0",
    can_self_update: true,
    asset_size: 16 * 1024 * 1024,
  });
  assert.strictEqual(elements.updateLink.textContent, "更新新版");

  elements.updateApply.focus = () => {};
  context.openUpdateDialog({
    status: "update",
    current: "0.5.0",
    latest: "v0.6.0",
    url: "https://github.com/username-1234567/azurpromilia-switcher/releases/tag/v0.6.0",
    can_self_update: true,
    asset_size: 16 * 1024 * 1024,
  }, { force: true });
  assert.strictEqual(elements.updateApply.hidden, false);
  assert.strictEqual(elements.updateDownload.className, "ghost");
  assert.strictEqual(elements.updateDownload.textContent, "手动下载");
  assert.match(elements.updateBody.textContent, /16\.0 MiB/);

  let replacedUrl = "";
  context.window = { location: { replace: (u) => { replacedUrl = u; } } };
  vm.runInContext(`_closeLifecycleStream = () => { globalThis.__streamClosed = true; };`, context);
  context.renderSelfUpdateProgress({
    status: "downloading",
    downloaded: 8 * 1024 * 1024,
    total: 16 * 1024 * 1024,
    pct: 50,
    speed: 4 * 1024 * 1024,
  });
  assert.strictEqual(elements.updateProgress.hidden, false);
  assert.strictEqual(elements.updateCancelApply.hidden, false);
  assert.match(elements.updateMeta.textContent, /50%/);

  await context.cancelSelfUpdate();
  assert.strictEqual(updateCancelRequests, 1);

  context.renderSelfUpdateProgress({ status: "error", error: "SHA-256 校验不匹配" });
  assert.strictEqual(elements.updateError.hidden, false);
  assert.match(elements.updateError.textContent, /SHA-256/);
  assert.strictEqual(elements.updateApply.textContent, "重试");
  assert.strictEqual(elements.updateDownload.hidden, false);

  updateProgressQueue = [
    { status: "downloading", downloaded: 1024, total: 4096, pct: 25, speed: 1024 },
    { status: "restarted", handoff_url: "http://127.0.0.1:59999/?token=next-token" },
  ];
  await context.startSelfUpdate();
  assert.strictEqual(updateApplyRequests, 1);
  const origTimeout = context.setTimeout;
  context.setTimeout = (fn) => { fn(); return 1; };
  try {
    await context.pollSelfUpdate();
  } finally {
    context.setTimeout = origTimeout;
  }
  assert.strictEqual(context.__streamClosed, true);
  assert.strictEqual(replacedUrl, "http://127.0.0.1:59999/?token=next-token");

  // 官服/B服自动按已装启动器拉取缺失渠道源并切换
  vm.runInContext(`
    state.gameRunning = false;
    state.launching = false;
    state.stopping = false;
    state.channel = {
      target: "D:/CN/AzurPromilia_Game",
      current: "official",
      current_label: "官服",
      consistent: true,
      sources: { official: true, bilibili: false },
      launchers: { official: true, bilibili: true },
      labels: { official: "官服", bilibili: "哔哩哔哩服" },
    };
  `, context);
  const prevReqCount = requests.length;
  await context.switchChannel("bilibili");
  assert.strictEqual(requests.length, prevReqCount + 1);
  const chReq = requests[requests.length - 1];
  assert.strictEqual(chReq.action, "channel-switch");
  assert.strictEqual(chReq.from, "official");
  assert.strictEqual(chReq.to, "bilibili");
  assert.strictEqual(chReq.fetch_missing, true);
  assert.strictEqual(chReq.target, "D:/CN/AzurPromilia_Game");

  // 回归：renderMaintDirs 必须保留 Windows 含大写字母的已选维护目录，不被重置回第 1 项
  vm.runInContext(`
    state.lastPlan = null;
    state.installs = [
      { key: "cn", label: "国服", game: "D:\\\\Games\\\\AzurPromilia_Game", installed: true },
      { key: "global", label: "台服", game: "D:\\\\Games\\\\AzurPromilia_TC_game", installed: true },
    ];
  `, context);
  elements.maintDir.options = [];
  elements.maintDir.value = "D:\\Games\\AzurPromilia_TC_game";
  context.renderMaintDirs();
  assert.strictEqual(elements.maintDir.value, "D:\\Games\\AzurPromilia_TC_game");

  // 回归：日志超过 400 行滚动截断后，依赖 log_offset 持续增量追加，不丢日志
  elements.log.textContent = "";
  vm.runInContext(`state.jobLogCount = 400;`, context);
  const rolledLogs = Array.from({ length: 400 }, (_, i) => `line-${i + 4}`);
  context.appendJobLogs(rolledLogs, 3);
  assert.strictEqual(elements.log.textContent, "line-401\nline-402\nline-403");
  assert.strictEqual(vm.runInContext("state.jobLogCount", context), 403);

  // 回归：主任务运行期间所有维护按钮禁用；即使并发触发 runAudit 失败也不得破坏运行中进度与取消按钮
  elements.route.dataset.busy = "";
  vm.runInContext(`
    state.gameRunning = false;
    state.launching = false;
    state.stopping = false;
    state.jobId = "active-dl-1";
    state.jobKind = "switch";
    state.jobLogCount = 12;
    state.lastJobSnap = {
      id: "active-dl-1",
      kind: "switch",
      action: "switch",
      status: "running",
      phase: "下载差异",
      phase_key: "download",
      done_files: 5,
      total_files: 10,
      done_bytes: 512 * 2 ** 20,
      total_bytes: 1024 * 2 ** 20,
      indeterminate: false,
      cancellable: true,
    };
  `, context);
  context.setBusy(true);
  assert.strictEqual(elements.btnAudit.disabled, true);
  assert.strictEqual(elements.btnVerify.disabled, true);
  runErrorOnce = "已有任务在运行";
  jobPollHandler = () => Promise.resolve({
    json: async () => ({
      ok: true,
      id: "active-dl-1",
      kind: "switch",
      action: "switch",
      status: "running",
      phase: "下载差异",
      phase_key: "download",
      done_files: 5,
      total_files: 10,
      done_bytes: 512 * 2 ** 20,
      total_bytes: 1024 * 2 ** 20,
      indeterminate: false,
      cancellable: true,
    }),
  });
  await context.runAudit();
  jobPollHandler = null;
  assert.strictEqual(vm.runInContext("state.jobId", context), "active-dl-1");
  assert.strictEqual(vm.runInContext("state.jobKind", context), "switch");
  assert.strictEqual(elements.progressBox.dataset.status, "running");
  assert.strictEqual(elements.cancel.hidden, false);
  assert.strictEqual(elements.cancel.disabled, false);

  // 回归：官服切换为 B 服后 key 变为 bili，renderRoute 仍能识别源区而非显示「未选择」
  vm.runInContext(`
    state.base = "cn";
    state.installs = [
      { key: "bili", label: "哔哩哔哩服", root: "D:/Bili", game: "D:/Games/AzurPromilia_Game", installed: true },
      { key: "global", label: "台服", root: "D:/GL", game: "", installed: false },
    ];
  `, context);
  context.renderRoute();
  assert.strictEqual(elements.routeSource.dataset.empty, "");
  assert.strictEqual(elements.routeSourcePath.textContent, "D:/Games/AzurPromilia_Game");

  // 回归：openUpdateDialog 在弹窗已打开时不重复调用 showModal，且自更新进度条更新 ARIA
  let modalOpenCount = 0;
  elements.updateDlg.open = true;
  elements.updateDlg.showModal = () => { modalOpenCount += 1; };
  context.openUpdateDialog({ status: "update", current: "0.5.0", latest: "v0.7.0", can_self_update: true }, { force: true });
  assert.strictEqual(modalOpenCount, 0);
  elements.updateDlg.open = false;
  context.renderSelfUpdateProgress({ status: "downloading", downloaded: 2048, total: 4096, pct: 50, speed: 1024 });
  assert.strictEqual(elements.updateProgressBar.getAttribute("aria-valuenow"), "50");

  // 回归：日语结果摘要按顿号「、」分段渲染
  context.setLang("ja", false);
  const jaHtml = context.formatJobOutcomeHtml({
    status: "done",
    result: { lan_receive: { linked: 10, downloaded: 2, downloaded_bytes: 2 ** 30, skipped: 1 } },
  });
  assert.match(jaHtml, /job-msg-items/);
  context.setLang("zh-CN", false);

  // 回归：B 服启动项标签不重复拼接「哔哩哔哩服 · 哔哩哔哩服」
  vm.runInContext(`
    state.channel = { current: "bilibili", current_label: "哔哩哔哩服" };
    state.installs = [{ key: "bili", label: "哔哩哔哩服", game: "D:/CN/AzurPromilia_Game", installed: true }];
  `, context);
  elements.launchDir.options = [];
  elements.launchDir.value = "";
  context.renderLaunchOptions();
  assert.strictEqual(elements.launchDir.options[0].textContent, "哔哩哔哩服");

  // 清理账本弹窗预览、范围切换、确认提交与结果摘要
  elements.maintDir.value = "D:/Games/AzurPromilia_TC_game";
  elements.journalList.value = "20260101-gui.json";
  elements.journalCleanScope.options = [
    { value: "invalid", disabled: false },
    { value: "id", disabled: false },
    { value: "target", disabled: false },
    { value: "all", disabled: false },
  ];
  let jcleanOpened = 0;
  elements.journalCleanDlg.open = false;
  elements.journalCleanDlg.showModal = () => { jcleanOpened += 1; elements.journalCleanDlg.open = true; };
  elements.journalCleanDlg.close = () => { elements.journalCleanDlg.open = false; };
  await context.openJournalCleanDialog();
  assert.strictEqual(jcleanOpened, 1);
  assert.strictEqual(elements.journalCleanScope.value, "invalid");
  assert.strictEqual(journalPreviewRequests[journalPreviewRequests.length - 1].scope, "invalid");
  assert.strictEqual(elements.journalCleanConfirm.disabled, false);
  assert.match(elements.journalCleanPreviewSummary.textContent, /2 条账本、3 个覆盖备份、2 份渠道备份/);

  // 仅有多余渠道备份时仍允许确认清理
  journalPreviewResponse = { ok: true, scope: "invalid", matched: 0, backups_matched: 0, channel_backups_matched: 4, bytes: 1024 * 1024, names: [] };
  await context.refreshJournalCleanPreview();
  assert.strictEqual(elements.journalCleanConfirm.disabled, false);
  assert.match(elements.journalCleanPreviewSummary.textContent, /4 份渠道备份/);

  // 切换到 target 范围且无匹配时禁用确认按钮
  elements.journalCleanScope.value = "target";
  journalPreviewResponse = { ok: true, scope: "target", matched: 0, backups_matched: 0, channel_backups_matched: 0, bytes: 0, names: [] };
  await context.refreshJournalCleanPreview();
  assert.strictEqual(journalPreviewRequests[journalPreviewRequests.length - 1].scope, "target");
  assert.strictEqual(journalPreviewRequests[journalPreviewRequests.length - 1].target, "D:/Games/AzurPromilia_TC_game");
  assert.strictEqual(elements.journalCleanConfirm.disabled, true);

  // 直接触发 runJournalClean(all / id) 发送正确的 /api/run 载荷
  const beforeCleanReq = requests.length;
  await context.runJournalClean({ scope: "all", skipConfirm: true });
  assert.strictEqual(requests.length, beforeCleanReq + 1);
  assert.strictEqual(requests[requests.length - 1].action, "journal-clean");
  assert.strictEqual(requests[requests.length - 1].scope, "all");

  await context.runJournalClean({ scope: "id", id: "20260101-gui.json", skipConfirm: true });
  assert.strictEqual(requests[requests.length - 1].scope, "id");
  assert.strictEqual(requests[requests.length - 1].id, "20260101-gui.json");

  // 多范围与多语言结果摘要（含覆盖备份与渠道备份）
  const jcZh = context.formatJobOutcomeSummary({
    status: "done",
    result: { journal_clean: { scope: "target", removed: 3, backups_removed: 2, channel_backups_removed: 0, failed: 0, dry: false } },
  });
  assert.strictEqual(jcZh, "已删除 3 条当前目录账本、2 个覆盖备份");
  const jcCh = context.formatJobOutcomeSummary({
    status: "done",
    result: { journal_clean: { scope: "invalid", removed: 0, backups_removed: 1, channel_backups_removed: 5, failed: 0, dry: false } },
  });
  assert.strictEqual(jcCh, "已删除 1 个覆盖备份、5 份渠道备份");
  const jcFail = context.formatJobOutcomeSummary({
    status: "done",
    result: { journal_clean: { scope: "all", removed: 4, backups_removed: 0, channel_backups_removed: 0, failed: 1, dry: false } },
  });
  assert.strictEqual(jcFail, "已删除 4 条历史账本，失败 1 项");
  context.setLang("ja", false);
  const jcJa = context.formatJobOutcomeSummary({
    status: "done",
    result: { journal_clean: { scope: "id", removed: 1, backups_removed: 2, channel_backups_removed: 0, failed: 0, dry: false } },
  });
  assert.strictEqual(jcJa, "選択ジャーナル 1 件・退避バックアップ 2 件 削除済み");
  context.setLang("zh-CN", false);

  console.log("UI runtime OK");
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});