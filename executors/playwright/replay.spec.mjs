// qa-agent：回放一条 Playwright 录制（replays/<平台>/<功能>/<用例>.json 里 driver: "playwright"，代码在同名 .spec.mjs）。
// 由 scripts/replay.py 用 Playwright Test 跑（replay.config.mjs），作业从环境变量 QA_JOB 指的文件读。不要直接跑。
//
// 录制的代码（项目里的 .spec.mjs，不用 import 任何包）：
//   export default async ({ page, step, expect, net, api, snap, name, run, h, cleanup, setup }) => {
//     await step("s1", async () => {
//       const m = net.mark();
//       await page.getByRole("button", { name: "+ New" }).click();
//       await expect(page.getByRole("dialog", { name: "Add Tax Rates Option" })).toBeVisible();
//       const [r] = await net.wait(m, "/tax_group/add/");
//       expect(r.body).toMatchObject({ name: name("Group") });
//     });
//   };
// 每个 step 的编号对上录制 JSON 的 steps；一步里先操作，再用 expect 检查（每步至少一个）。
// 结论：expect 不过是 fail；找不到元素、点不了（等超时、不唯一）是 miss；别的错是 error。失败那步之后的不再跑。
// 录制 JSON 的 pending 里的步骤（用例里写了 conflict、等人拍板的）：失败信息对得上 detail_contains 判 pending（待拍板仍在），
// 接着跑后面的步骤（写了 stop: true 的才停）；这一步反而过了，整条判 resolved?。
// 用例有 setup 的，先按 setup 造数（造出来的在 setup.<as> 里），测完和界面上建的一起按 teardown 删。
// 失败时留截图、这一步的请求、trace（npx playwright show-trace 打开）。

import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { test, expect } from "@playwright/test";
import { roleContext, wrap, saveState } from "./host.mjs";
import { netLog } from "./net.mjs";
import { loadSnapshots, makeApi, doRestore, getPath } from "../web/replay-runtime.mjs";

const job = JSON.parse(fs.readFileSync(process.env.QA_JOB, "utf8"));
const { rec, env, runDir, testId } = job;

// expect 不过 → fail；等元素、点不了 → miss；别的 → error
function classify(e) {
  const m = String(e?.message || e);
  if (e?.matcherResult || /^\s*(Error: )?expect[.(]/m.test(m) || /waitForResponse|waitForRequest|waitForURL|等请求 .* 超时/.test(m)) return "fail";
  if (e?.name === "TimeoutError" || /strict mode violation|Timeout \d+ms exceeded/.test(m)) return "miss";
  return "error";
}
// 打开起始页：只等 DOM 加载完（测试环境慢时整页 load 可能要很久），超时再试一次
async function gotoStart(page, url) {
  for (let i = 1; ; i++) {
    try { await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 }); return; } catch (e) {
      if (i >= 2 || !/Timeout|TIMED_OUT/i.test(String(e?.message))) throw new Error(`打开起始页 ${url} 失败（${i} 次）：${String(e?.message || e).split("\n")[0]}`);
    }
  }
}
// 起始页里的 {{<as>.<字段>}}（也可以写 {{setup.<as>.<字段>}}）换成 setup 造出来的值；{{run}} 不在这里换
function fillSetup(url, made) {
  return url.replace(/\{\{\s*(?:setup\.)?([A-Za-z_]\w*)((?:\.\w+|\[\d+\])+)\s*\}\}/g, (all, as, rest) => {
    if (as === "run") return all;
    let v = made[as];
    for (const k of rest.replace(/\[(\d+)\]/g, ".$1").split(".").filter(Boolean)) v = v?.[k];
    if (v === undefined || v === null) throw new Error(`url 里的 ${all} 在 setup 造出来的数据里没有（造了：${Object.keys(made).join("、") || "无"}）`);
    return encodeURIComponent(String(v));
  });
}
const firstLines = (e, n = 6) => String(e?.message || e).replace(/\u001b\[[0-9;]*m/g, "").split("\n").filter((l) => l.trim()).slice(0, n).join("\n");

test(testId, async ({ browser }) => {
  test.setTimeout(job.timeoutMs);
  const out = { test: testId, steps: [], cleanup: [], started: new Date().toISOString() };
  const shot = (name) => path.join(runDir, `${testId}-${name}.png`);
  let context;
  let page;
  let snapshots = {};
  let mock = null;
  let failed = false;
  let data = null; // 造数（项目的 data.adapter）：setup、按 id 兜底清理用
  const cleanups = [];
  let net = null;
  const openData = async (pg) => {
    if (!env.data?.adapter) throw new Error("项目没有造数接口（config.yaml 的 data.adapter）");
    const m = await import(pathToFileURL(path.join(env.engine, "executors/web/data.mjs")).href);
    return m.load(pg, { runId: job.runId, runDir, test: testId, prefix: env.data.prefix, user: env.user, adapter: env.data.adapter });
  };
  try {
    let opened;
    try { opened = await roleContext(browser, env, { role: job.role, origin: job.origin, device: job.device }); } catch (e) {
      out.verdict = "env"; out.detail = `核对登录时出错（测试环境慢或连不上）：${firstLines(e, 2)}`; return;
    }
    if (!opened.context) { out.verdict = "env"; out.detail = opened.auth.problem; return; }
    context = opened.context;
    const a = opened.auth;
    out.identity = a.who ? `${a.who.name ?? ""} / ${a.who.org ?? ""}` : a.guest ? "未登录（访客）" : a.skipped || "";
    if (a.switched) out.login = a.switched;
    await context.tracing.start({ screenshots: true, snapshots: true, sources: false });
    page = await wrap(await context.newPage());
    if (job.mock) {
      const m = await import(pathToFileURL(path.join(env.engine, "executors/web/mock.mjs")).href);
      mock = await m.start(page, job.mock);
    }
    net = netLog(page, { hosts: env.hosts || [] });
    const fetchJson = makeApi(page);
    snapshots = await loadSnapshots({ rec, runDir, recKey: job.recKey }, fetchJson);
    for (const c of rec.cleanup || []) {
      if (c.restore && getPath(snapshots[c.restore.snapshot], c.restore.path) === undefined) {
        out.verdict = "env";
        out.detail = `快照 ${c.restore.snapshot} 里没有 ${c.restore.path}，无法保证测完能还原，不跑`;
        snapshots = {};
        return;
      }
    }
    let helpers = {};
    if (job.helpers) {
      const mod = await import(pathToFileURL(job.helpers).href);
      helpers = typeof mod.default === "function" ? mod.default({ page, expect }) : mod;
    }
    const known = new Map((rec.steps || []).map((s) => [s.id, s]));
    const pend = new Map((rec.pending || []).map((p) => [p.step, p]));
    const kb = rec.known_bug || null; // 已知 bug 那一步没过：记下来，接着跑后面的步骤（后面的仍然要有人看），写了 stop 的才停
    let stoppedAt = null; // 停在写了 stop 的待拍板 / 已知 bug 步骤
    const step = async (id, fn) => {
      if (failed) return; // 失败那步之后的不跑
      if (!known.has(id)) throw new Error(`录制写错：代码里的 step("${id}") 不在录制 JSON 的 steps 里`);
      const res = { id, do: known.get(id).do, verdict: "pass" };
      const t0 = Date.now();
      const m = net.mark();
      const p = pend.get(id);
      const softBefore = test.info().errors.length;
      try {
        await test.step(`${id} ${known.get(id).do || ""}`.slice(0, 150), fn);
        const soft = test.info().errors.slice(softBefore); // expect.soft 不抛错，失败记在这里：也算这一步没过
        if (soft.length) { const e = new Error(soft.map((x) => x.message).join("\n")); e.matcherResult = true; throw e; }
        if (p) res.pendingPassed = true;
      } catch (e) {
        res.verdict = classify(e);
        res.detail = firstLines(e, 14); // toMatchObject 的差异要多留几行才看得出哪里不一样
        if (p && res.verdict === "fail" && (!p.detail_contains || res.detail.includes(p.detail_contains))) {
          res.verdict = "pending"; // 待拍板仍在：照常留证据，接着跑
          if (p.stop) { failed = true; stoppedAt = id; }
        } else if (kb && kb.step === id && res.verdict === "fail" && (!kb.detail_contains || res.detail.includes(kb.detail_contains))) {
          res.known = true; // 结论仍记 fail（报告、结果图按用例那一步的 bug 字段认已知问题）；整条算不算 known-bug 由 replay.py 定
          if (kb.stop) { failed = true; stoppedAt = id; }
        } else failed = true;
        try { await page.screenshot({ path: shot(`${id}-failed`) }); res.evidence = [`${testId}-${id}-failed.png`]; } catch { /* 页面没了 */ }
        const reqs = net.all().slice(m);
        if (reqs.length) {
          fs.writeFileSync(path.join(runDir, `${testId}-${id}.network.json`), JSON.stringify(reqs, null, 2));
          res.evidence = (res.evidence || []).concat([`${testId}-${id}.network.json`]);
        }
      }
      res.ms = Date.now() - t0;
      out.steps.push(res);
    };
    const api = async (url, body, method = "POST") => {
      const r = await page.fetch(url, method === "GET" ? { method } : { method, headers: { "content-type": "application/json" }, body: JSON.stringify(body ?? {}) });
      try { return JSON.parse(r.body); } catch { throw new Error(`接口 ${url} 返回的不是 JSON（HTTP ${r.status}），可能掉登录了`); }
    };
    const snap = (ref) => {
      const [n, p] = String(ref).split(":");
      if (!(n in snapshots)) throw new Error(`录制写错：没有名为 ${n} 的快照`);
      const v = getPath(snapshots[n], p);
      if (v === undefined) throw new Error(`录制写错：快照 ${n} 里没有 ${p}`);
      return v;
    };
    const prefix = env.data?.prefix || "AI-QA";
    const mod = await import(pathToFileURL(job.script).href);
    if (typeof mod.default !== "function") throw new Error(`录制写错：${path.basename(job.script)} 要 export default 一个函数`);
    // 先按 setup 造数（空白页上调接口按上下文的域名算），再打开起始页：起始页可以写 {{<as>.<字段>}} 引用造出来的，如 /detail/{{p.id}}
    const made = {};
    if (job.setup?.length) {
      try {
        data = await openData(page);
        for (const s of job.setup) {
          const ref = (v) => (Array.isArray(v) ? v.map(ref) : typeof v === "string" && made[v] ? made[v] : v);
          const refs = Object.fromEntries(Object.entries(s.with || {}).map(([k, v]) => [k, ref(v)]));
          made[s.as || `${s.make}${Object.keys(made).length + 1}`] = await data.make(s.make, { label: s.label || s.as, by: `setup ${testId}`, ...refs });
        }
        fs.writeFileSync(path.join(runDir, `${testId}.setup.json`), JSON.stringify(made, null, 2));
      } catch (e) { out.verdict = "env"; out.detail = `按用例的 setup 造数失败：${firstLines(e, 2)}`; return; }
    }
    if (rec.url) {
      let url = rec.url;
      try { url = fillSetup(rec.url, made); } catch (e) { out.verdict = "error"; out.detail = `录制写错：${e.message}`; return; }
      try { await gotoStart(page, url.startsWith("http") ? url : job.origin + url); } catch (e) { out.verdict = "env"; out.detail = `${firstLines(e, 2)}（测试环境慢或挂了）`; return; }
    }
    await mod.default({
      page, step, expect, net, api, snap, h: helpers, run: job.runId, env, setup: made,
      name: (label = "") => `${prefix} ${job.runId}${label ? ` ${label}` : ""}`,
      cleanup: (what, fn) => { cleanups.push([what, fn]); }, // 不管成败最后都跑，如删掉这条录制建的数据
    });
    const bad = out.steps.find((s) => s.verdict !== "pass" && s.verdict !== "pending" && !s.known); // 已知 bug 之外没过的：新问题
    const knownFailed = out.steps.find((s) => s.known);
    const ran = new Set(out.steps.map((s) => s.id));
    const ids = (rec.steps || []).map((s) => s.id);
    const missing = ids.filter((id) => !ran.has(id));
    const pending = out.steps.filter((s) => s.verdict === "pending");
    const resolved = out.steps.filter((s) => s.pendingPassed);
    if (bad) {
      out.verdict = bad.verdict;
      out.detail = `${bad.id}：${bad.detail}`;
      out.unverified = missing.length;
    } else if (missing.length && !(stoppedAt && missing.every((id) => ids.indexOf(id) > ids.indexOf(stoppedAt)))) {
      out.verdict = "error";
      out.detail = `录制写错：这几步代码里没有 step()：${missing.join("、")}`;
    } else if (knownFailed) { // 只有已知 bug 那一步没过：replay.py 认出来判 known-bug
      out.verdict = "fail";
      out.detail = `${knownFailed.id}：${knownFailed.detail}`;
      if (stoppedAt) out.unverified = missing.length;
    } else if (resolved.length) {
      out.verdict = "resolved?";
      out.detail = `待拍板的 ${resolved.map((s) => s.id).join("、")} 通过了：可能已经按预期改了，交给 AI 确认`;
    } else if (pending.length) {
      out.verdict = "pending";
      out.detail = `待拍板仍在：${pending.map((s) => `${s.id}（${pend.get(s.id)?.decision || "见用例的 conflict"}）`).join("；")}`;
      if (stoppedAt) out.unverified = missing.length;
    } else out.verdict = "pass";
  } catch (e) {
    out.verdict = "error";
    out.detail = firstLines(e);
  } finally {
    for (const [what, fn] of cleanups) {
      const t0 = Date.now();
      try { const r = await fn(); out.cleanup.push({ what, result: r === false ? "FAILED 清理函数返回 false" : "done", ms: Date.now() - t0 }); } catch (e) { out.cleanup.push({ what, result: `FAILED ${firstLines(e, 2)}`, ms: Date.now() - t0 }); }
    }
    if (page && Object.keys(snapshots).length) await doRestore({ rec }, page, snapshots, out);
    if (page && env.data?.adapter) {
      try {
        let seen = { kinds: [] };
        try {
          data ??= await openData(page);
          // 这条录制在页面上建、删的数据（按项目造数接口的 created / deleted 认），记进账本：名字被改掉的也能按 id 删
          seen = await data.adopt(net ? net.all() : []);
        } catch (e) {
          if (job.teardown?.length) throw e; // 要清理的录制：造数接口坏了就是清理失败
          out.cleanup.push({ what: "认页面上建的数据", result: `跳过：造数接口用不了（${firstLines(e, 1)}）` });
        }
        const kinds = [...new Set([...(job.teardown || []), ...seen.kinds])];
        if (kinds.length) {
          const r = await data.teardown(kinds);
          out.cleanup.push({ what: `teardown ${kinds.join("、")}`, result: r.failed.length || r.left.length ? `FAILED 没删掉：${JSON.stringify([...r.failed, ...r.left]).slice(0, 300)}` : `done（删了 ${r.removed.length} 条）` });
        }
      } catch (e) { out.cleanup.push({ what: "teardown", result: `FAILED ${e.message}` }); }
    }
    if (mock) { try { out.mock = await mock.stop(path.join(runDir, `${testId}-mock-hits.json`)); } catch { /* 页面没了 */ } }
    if (context) {
      if (out.verdict !== "pass") { try { await context.tracing.stop({ path: path.join(runDir, `${testId}.trace.zip`) }); out.trace = `${testId}.trace.zip`; } catch { /* 没开成 */ } }
      else await context.tracing.stop().catch(() => {});
      await saveState(env, job.role, context);
      await context.close().catch(() => {});
    }
    out.finished = new Date().toISOString();
    fs.writeFileSync(path.join(runDir, `${testId}.result.json`), JSON.stringify(out, null, 2));
  }
});
