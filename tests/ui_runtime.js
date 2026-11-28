const assert = require("assert");
const fs = require("fs");
const vm = require("vm");

const elements = new Proxy({}, {
  get: (items, key) => items[key] || (items[key] = {
    disabled: false, hidden: true, textContent: "", innerHTML: "", value: "",
    style: {}, dataset: {}, selectedOptions: [], scrollHeight: 0,
    classList: { add() {} }, addEventListener() {},
  }),
});
const document = {
  querySelector: () => ({ content: "" }),
  getElementById: (id) => elements[id],
  createElement: () => ({}),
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
  console.log("UI runtime OK");
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});