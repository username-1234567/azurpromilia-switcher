const assert = require("assert");
const fs = require("fs");
const vm = require("vm");

function makeElement() {
  return {
    disabled: false, hidden: true, textContent: "", innerHTML: "", value: "",
    style: {}, dataset: {}, selectedOptions: [], scrollHeight: 0, options: [],
    classList: { add() {} }, addEventListener() {}, setAttribute() {},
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
let statusRequests = 0;
let stopRequests = 0;
let migrateRequests = 0;
let launchStatusResp = { ok: true, running: false, games: [] };
const fetch = (path, options) => {
  if (path === "/api/run") {
    requests.push(JSON.parse(options.body));
    return Promise.resolve({ json: async () => ({ ok: true, id: `job${requests.length}` }) });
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
  if (path === "/api/detect") {
    return Promise.resolve({ json: async () => ({ ok: true, installs: [], defaults: {}, legacy_out: "", data_dir: "C:/AppData/azp", version_changes: [] }) });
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

  console.log("UI runtime OK");
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});