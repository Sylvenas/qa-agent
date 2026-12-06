// 取证（evidence.mjs 的 recorder）：提示条、弹窗、字段名。在本地站点的 /form 页上用 Playwright 跑，几秒钟。
// 用 known(…) 标的是已知问题：照常报出来，但不算失败；修好后去掉。
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { start } from "../fixtures/site/server.mjs";
import { launch, wrap } from "../../executors/playwright/host.mjs";
import { recorder } from "../../executors/web/evidence.mjs";

let site, browser, page, rec, dir;
let s1, s2;

before(async () => {
  site = await start();
  browser = await launch();
  const context = await browser.newContext({ baseURL: `http://127.0.0.1:${site.port}` });
  page = await wrap(await context.newPage());
  dir = await fs.mkdtemp(path.join(os.tmpdir(), "qa-agent-rt-ev-"));
  rec = recorder(page, dir, "t1");
  await page.goto("/form");
  await rec.begin();
  await page.getByRole("button", { name: "Notify" }).click();
  s1 = (await rec.end("s1", { settleMs: 3000 })).state;
  await rec.begin();
  await page.getByRole("button", { name: "Create" }).click();
  await page.getByRole("dialog", { name: "Create Rule" }).getByRole("button", { name: "Save" }).click();
  s2 = (await rec.end("s2", { settleMs: 3000 })).state;
});

after(async () => {
  await browser?.close();
  await site?.close();
});

test("固定定位、不在弹窗里的新内容记成提示条", () => {
  assert.deepEqual(s1.toasts, ["Rule saved"]);
});

test("弹窗里字段下面的报错不记成提示条", () => {
  assert.deepEqual(s2.toasts, []);
});

test("弹窗：标题、按钮、有 label 的字段", () => {
  assert.equal(s2.dialogs.length, 1);
  const d = s2.dialogs[0];
  assert.equal(d.title, "Create Rule");
  assert.ok(d.buttons.some((b) => b.text === "Save"));
  const labels = d.fields.map((f) => f.label);
  assert.ok(labels.includes("Name"), labels.join(" | "));
  assert.ok(labels.includes("Percentage (%)"), labels.join(" | "));
});

test("role=alert 的报错进 alerts", () => {
  assert.ok(s2.alerts.includes("The input must be between 0 to 100%"), JSON.stringify(s2.alerts));
});

test("证据文件写出来了", async () => {
  for (const f of ["t1-s2.png", "t1-s2.network.json", "t1-s2.state.json"]) await fs.access(path.join(dir, f));
});

test("没有 label 的输入框，不拿框下面的报错当字段名（role=alert、aria-describedby 指向的、什么关联都没有的）", () => {
  const nums = s2.dialogs[0].fields.filter((f) => f.kind === "number");
  assert.deepEqual(nums.map((f) => f.label), ["%", "pcs", "x"], JSON.stringify(nums));
});
