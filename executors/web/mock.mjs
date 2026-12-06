// qa-agent：只测前端时，把指定接口的返回换成假数据（Chrome 的请求拦截，CDP 的 Fetch）。不造数、不用清理，但测不到后端。
//
// 在 AI 执行用例的 ego 脚本里，打开页面和取证之前开：
//   const mock = await import("file:///<ws>/.qa-agent/executors/ego/mock.mjs");
//   const m = await mock.start(page, "<runs/<id>/t1-mock.json 的绝对路径>");   // python3 ~/.claude/skills/qa-agent/scripts/mock.py rules 生成；也可以直接传数组
//   …照常 recorder().begin() / end()：被换掉的请求在 network.json 里带 mocked（用的哪条规则）
//   const r = await m.stop("<runs/<id>/t1-mock-hits.json>");                     // 结束时关掉；r.unused 是一次都没用到的规则
//
// 规则：[{ name, url, method?, status?, body, headers? }]。url 是请求地址里包含的一段；同一个请求按顺序用第一条匹配的。
// 一次都没用到的规则要看一眼：接口可能改名了，这条用例其实打的是真接口。
// 开着拦截时不要自己调 page.events()，取证模块和这里共用 evidence.mjs 的 eventBus。

import { eventBus } from "./evidence.mjs";

const fs = await import("node:fs/promises");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function start(page, rulesOrPath) {
  const rules = typeof rulesOrPath === "string" ? JSON.parse(await fs.readFile(rulesOrPath, "utf8")) : rulesOrPath;
  if (!Array.isArray(rules) || !rules.length) throw new Error("没有拦截规则");
  for (const r of rules) if (!r.url || r.body === undefined) throw new Error(`规则缺 url 或 body：${JSON.stringify(r).slice(0, 200)}`);
  const bus = eventBus(page);
  let paused = [];
  const unsubscribe = bus.subscribe((ev) => { for (const e of ev) if (e.method === "Fetch.requestPaused") paused.push(e.params); });
  const patterns = [...new Set(rules.map((r) => r.url))].map((u) => ({ urlPattern: `*${u}*`, requestStage: "Request" }));
  await page.cdp("Network.enable", {});
  await page.cdp("Fetch.enable", { patterns });

  const hits = [];
  const handle = async (p) => {
    const r = rules.find((x) => p.request.url.includes(x.url) && (!x.method || x.method.toUpperCase() === p.request.method));
    if (!r) { // 地址对上了但 method 不对：放行，走真接口
      await page.cdp("Fetch.continueRequest", { requestId: p.requestId });
      return;
    }
    const body = typeof r.body === "string" ? r.body : JSON.stringify(r.body);
    const headers = [{ name: "content-type", value: "application/json; charset=utf-8" },
      ...Object.entries(r.headers || {}).map(([name, value]) => ({ name, value: String(value) }))];
    if (p.networkId) bus.mocked.set(p.networkId, { rule: r.name || r.url, status: r.status || 200, body });
    await page.cdp("Fetch.fulfillRequest", {
      requestId: p.requestId, responseCode: r.status || 200, responseHeaders: headers, body: Buffer.from(body, "utf8").toString("base64"),
    });
    hits.push({ rule: r.name || r.url, method: p.request.method, url: p.request.url, postData: p.request.postData ?? null, at: new Date().toISOString() });
  };

  let stopped = false;
  // 请求停在浏览器里等这里回应：一直在后台取事件、回应，不能只在取证时才取
  const loop = (async () => {
    while (!stopped) {
      try { await bus.drain(); } catch { /* 页面跳转中 */ }
      const todo = paused;
      paused = [];
      for (const p of todo) {
        try { await handle(p); } catch (e) { hits.push({ rule: null, url: p.request?.url, error: e.message }); }
      }
      await sleep(30);
    }
  })();

  return {
    rules,
    hits: () => hits.slice(),
    async stop(outPath) {
      stopped = true;
      await loop;
      await page.cdp("Fetch.disable", {}).catch(() => {}); // 还停着的请求会被放行
      unsubscribe();
      const unused = rules.filter((r) => !hits.some((h) => h.rule === (r.name || r.url))).map((r) => r.name || r.url);
      const res = { hits, unused };
      if (outPath) await fs.writeFile(outPath, JSON.stringify(res, null, 2));
      return res;
    },
  };
}
