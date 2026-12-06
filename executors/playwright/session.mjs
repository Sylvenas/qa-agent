// qa-agent：AI 按用例执行网页用例时的浏览器会话。由 scripts/web.py open 在后台起，一直开着，直到 web.py close。
// 每一步的操作写成一个小脚本交给它（web.py step / run），它在同一个页面上接着执行，step 还会自动取证。
//
//   node session.mjs <会话配置.json>
//
// 会话配置（web.py 写）：{ env, role, origin, device, url, runDir, runId, test, name, headed, mock, trace, hosts, helpers, settleMs }
// 起好后写 <runDir>/.web/<name>.json：{ pid, port, auth, url }。只听 127.0.0.1。
//
// 步骤脚本（项目里的 .mjs，不用 import 任何包）：
//   export default async ({ page, context, ev, h, data, env, run, test, usePage }) => {
//     await page.getByRole("button", { name: "+ New" }).click();   // page 是 Playwright 的 Page（另外有 fetch / cdp）
//     return { 任何想一起存进证据的东西 };
//   };
// step 的取证：操作前开始记请求和提示条，操作后等页面停下来（请求都返回、不转圈、文字不再变），
// 留下截图、这一步的请求和返回、页面状态（evidence.mjs 的 recorder）。
// again：刚做完的那一步证据不全（settled 为 false）时，不重做操作、只接着等页面停下来，重新取证（覆盖这一步的证据文件）。
// 项目有造数接口时，每一步的请求里认出的「页面上建、删的数据」记进 runs/<id>/data.json（data.mjs 的 adopt）。

import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { launch, roleContext, wrap, saveState } from "./host.mjs";
import * as ev from "../web/evidence.mjs";

const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const { env } = cfg;
const webDir = path.join(cfg.runDir, ".web");
fs.mkdirSync(webDir, { recursive: true });
const infoFile = path.join(webDir, `${cfg.name}.json`);
const fail = (msg) => { fs.writeFileSync(infoFile, JSON.stringify({ pid: process.pid, error: msg }, null, 2)); process.exit(1); };

let browser;
let context;
let auth;
try {
  browser = await launch({ headed: !!cfg.headed });
  ({ context, auth } = await roleContext(browser, env, { role: cfg.role, origin: cfg.origin, device: cfg.device }));
} catch (e) {
  await browser?.close().catch(() => {});
  fail(`开浏览器或核对登录时出错：${String(e?.message || e).split("\n")[0]}（测试环境慢或连不上时等一会儿再开）`);
}
if (!context) { await browser.close(); fail(`角色 ${cfg.role} 登录不了：${auth.problem}`); }
if (cfg.trace) await context.tracing.start({ screenshots: true, snapshots: true, sources: false });

let page = await wrap(await context.newPage());
let rec = ev.recorder(page, cfg.runDir, cfg.test, { hosts: cfg.hosts });
const usePage = async (p) => { page = await wrap(p.raw || p); rec = ev.recorder(page, cfg.runDir, cfg.test, { hosts: cfg.hosts }); await page.bringToFront(); return page; };
context.on("page", async (p) => { await wrap(p); }); // 新开的标签页也能取请求；要切过去用 usePage(context.pages().at(-1))

let mock = null;
if (cfg.mock) {
  const m = await import(pathToFileURL(path.join(env.engine, "executors/web/mock.mjs")).href);
  mock = await m.start(page, cfg.mock);
}
let helpers = {};
if (cfg.helpers) {
  try {
    const mod = await import(pathToFileURL(cfg.helpers).href);
    helpers = typeof mod.default === "function" ? mod.default({ get page() { return page; } }) : mod;
  } catch (e) { console.error(`项目的 helpers（${cfg.helpers}）载入失败：${e.message}`); }
}
let dataMod = null;
const data = async () => {
  if (!env.data?.adapter) throw new Error("项目没有造数接口（config.yaml 的 data.adapter）");
  dataMod ??= await import(pathToFileURL(path.join(env.engine, "executors/web/data.mjs")).href);
  return dataMod.load(page, { runId: cfg.runId, runDir: cfg.runDir, test: cfg.test, prefix: env.data.prefix, user: env.user, adapter: env.data.adapter });
};

// 起始页：只等 DOM 加载完（测试环境慢时整页 load 要很久，后面的操作 Playwright 会自己等元素），超时再试一次
if (cfg.url) {
  const url = cfg.url.startsWith("http") ? cfg.url : cfg.origin + cfg.url;
  for (let i = 1; ; i++) {
    try { await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 }); break; } catch (e) {
      if (i < 2 && /Timeout|TIMED_OUT/i.test(String(e?.message))) continue;
      await browser.close().catch(() => {});
      fail(`打开起始页 ${url} 失败（试了 ${i} 次，每次最多等 45 秒）：${String(e?.message || e).split("\n")[0]}。测试环境可能很慢或挂了：等一会儿再开，或者先用 --url 开一个轻的页面`);
    }
  }
}

const ctx = () => ({ page, context, ev, h: helpers, data, env, run: cfg.runId, test: cfg.test, usePage, name: (label = "") => `${env.data?.prefix || "AI-QA"} ${cfg.runId}${label ? ` ${label}` : ""}` });

async function runScript(file) {
  const mod = await import(pathToFileURL(file).href + `?t=${Date.now()}`); // 同一个文件改了再跑，要重新载入
  if (typeof mod.default !== "function") throw new Error(`${file} 要 export default 一个函数：export default async ({ page }) => { … }`);
  return mod.default(ctx());
}

const short = (s, n = 400) => { if (s == null) return s; const t = typeof s === "string" ? s : JSON.stringify(s); return t.length > n ? `${t.slice(0, n)}…（共 ${t.length} 字符）` : t; };

// 这一步请求里认出的「页面上建、删的数据」记进账本；认不出、没有造数接口就算了
async function adopt(net) {
  if (!env.data?.adapter) return null;
  try { const r = await (await data()).adopt(net); return r.added || r.removed ? r : null; } catch { return null; }
}

let lastStep = null;
async function handle(req) {
  if (req.cmd === "step" || req.cmd === "again") {
    let result;
    let error = null;
    let r;
    if (req.cmd === "again") {
      if (lastStep !== req.step) return { ok: false, error: `只能重新取证刚做完的那一步（刚做完的是 ${lastStep ?? "没有，或者之后跑过 run"}）；别的步骤要重做就用 step` };
      r = await rec.again(req.step, { settleMs: req.settleMs ?? 30000 });
    } else {
      await rec.begin();
      try { result = await runScript(req.file); } catch (e) { error = e.message.split("\n").slice(0, 6).join("\n"); }
      r = await rec.end(req.step, { settleMs: req.settleMs ?? cfg.settleMs, control: req.control, waitMs: req.waitMs });
      lastStep = req.step;
      if (result !== undefined || error) {
        const name = `${cfg.test}-${req.step}.extra.json`;
        await ev.save(cfg.runDir, name, { result: result ?? null, error });
        r.evidence.push(name);
      }
    }
    const data_ = await adopt(r.net);
    const s = r.state;
    return {
      ok: !error, error, step: req.step, ...(req.cmd === "again" ? { again: true } : {}), evidence: r.evidence, settled: r.settled, settle: s.settle.settled ? undefined : s.settle,
      ...(data_ ? { data: `页面上建了 ${data_.added} 条、删了 ${data_.removed} 条数据，已记进 data.json` } : {}),
      url: s.url, dialogs: (s.dialogs || []).map((d) => ({ title: d.title, text: short(d.text, 600), buttons: d.buttons.map((b) => b.text + (b.disabled ? "（不能点）" : "")) })),
      alerts: s.alerts, toasts: s.toasts, invalid: s.invalid, text: s.text ? short(s.text, 800) : undefined,
      network: r.net.map((n) => ({ method: n.method, url: n.url.replace(/^https?:\/\/[^/]+/, ""), status: n.status, ...(n.pending ? { pending: true } : {}),
        ...(n.failed ? { failed: n.failed } : {}), ...(n.mocked ? { mocked: n.mocked } : {}), body: short(n.postData, 300), res: short(n.body, 300) })),
      result: result === undefined ? undefined : short(result, 1500),
    };
  }
  if (req.cmd === "run") {
    lastStep = null; // run 的操作不能算进上一步：之后不能再 --again 那一步
    try { return { ok: true, result: await runScript(req.file), url: page.url() }; } catch (e) { return { ok: false, error: e.message.split("\n").slice(0, 8).join("\n"), url: page.url() }; }
  }
  if (req.cmd === "close") {
    const out = { ok: true };
    if (mock) out.mock = await mock.stop(path.join(cfg.runDir, `${cfg.name}-mock-hits.json`));
    if (cfg.trace) { const t = path.join(cfg.runDir, `${cfg.name}.trace.zip`); await context.tracing.stop({ path: t }); out.trace = path.basename(t); }
    await saveState(env, cfg.role, context);
    setTimeout(async () => { await browser.close().catch(() => {}); fs.rmSync(infoFile, { force: true }); process.exit(0); }, 50);
    return out;
  }
  if (req.cmd === "ping") return { ok: true, url: page.url() };
  return { ok: false, error: `不认识的命令 ${req.cmd}` };
}

// 一次只处理一个命令
let queue = Promise.resolve();
const server = http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => { body += c; });
  req.on("end", () => {
    queue = queue.then(async () => {
      let out;
      try { out = await handle(JSON.parse(body || "{}")); } catch (e) { out = { ok: false, error: e.message }; }
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify(out));
    });
  });
});
server.listen(0, "127.0.0.1", () => {
  const who = auth.who ? `${auth.who.name ?? ""} / ${auth.who.email ?? ""} / ${auth.who.org ?? ""}` : auth.guest ? "访客（未登录）" : auth.skipped || "";
  fs.writeFileSync(infoFile, JSON.stringify({ pid: process.pid, port: server.address().port, role: cfg.role, who, switched: auth.switched,
    origin: cfg.origin, device: cfg.device, url: page.url(), started: new Date().toISOString() }, null, 2));
});
for (const sig of ["SIGTERM", "SIGINT"]) process.on(sig, async () => { await browser.close().catch(() => {}); fs.rmSync(infoFile, { force: true }); process.exit(0); });
