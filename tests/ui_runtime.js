const assert = require("assert");
const fs = require("fs");
const vm = require("vm");

function makeElement() {
  return {
    disabled: false, hidden: true, textContent: "", innerHTML: "", value: "",
    style: {}, dataset: {}, selectedOptions: [], scrollHeight: 0, options: [],
    classList: { add() {} }, addEventListener() {},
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
const fetch = (path, options) => {
  if (path === "/api/run") {
    requests.push(JSON.parse(options.body));
    return Promise.resolve({ json: async () => ({ ok: true, id: `job${requests.length}` }) });
  }
  return new Promise(() => {});
};
const context = { document, console, fetch, confirm: () => true, setTimeout: () => {} };
vm.createContext(context);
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
  console.log("UI runtime OK");
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});