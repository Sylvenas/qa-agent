// qa-agent：录下页面发出的 XHR / fetch 请求（请求体、状态、返回体），给 Playwright 录制（replay.spec.mjs）用。
// 页面要先经过 host.mjs 的 wrap()（请求体、返回体由它提前取好，整页跳转后也拿得到）。
//
//   const net = netLog(page, { hosts });       // hosts：项目测试环境的域名（qa.py env 的 hosts），跨域名的接口请求也留
//   const m = net.mark();                        // 记个位置
//   …操作…
//   const [r] = await net.wait(m, "/tax_group/add/");   // 等这之后第一个地址含这段的请求返回；{ count: 2 } 等两个
//   r.body（请求体，JSON 已解析）、r.status、r.res（返回，JSON 已解析）、r.mocked（是假数据时是规则名）
//   net.find(m, "/delete/")                      // 不等，取这之后已经发出的（含还没返回的，done 为 false）
//
// 只留和页面同一主域名、或者 hosts 里的域名的请求；第三方的统计、埋点不留。

import { eventBus } from "../web/evidence.mjs";

const parse = (s) => { if (s == null) return s; try { return JSON.parse(s); } catch { return s; } };
const siteOf = (u) => { try { return new URL(u).hostname.split(".").slice(-2).join("."); } catch { return ""; } };
const hostOf = (u) => { try { return new URL(u).hostname; } catch { return ""; } };

export function netLog(page, { hosts = [] } = {}) {
  const list = [];
  const byId = new Map();
  const bus = eventBus(page);
  const waiters = new Set();
  const keep = (url) => hosts.includes(hostOf(url)) || siteOf(url) === siteOf(page.url());
  const wake = () => { for (const w of waiters) w(); };
  const add = (id, req) => {
    if (byId.has(id) || !keep(req.url)) return;
    const r = { url: req.url, method: req.method, body: parse(req.postData), status: undefined, res: undefined, done: false, at: Date.now() };
    byId.set(id, r);
    list.push(r);
    if (req.hasPostData && req.postData === undefined) {
      page.cdp("Network.getRequestPostData", { requestId: id }).then((x) => { r.body = parse(x.postData); }).catch(() => {});
    }
  };
  const off = page.onEvent(async (e) => {
    const p = e.params || {};
    if (e.method === "Network.requestWillBeSent") {
      if (p.type === "XHR" || p.type === "Fetch") add(p.requestId, p.request);
      return;
    }
    if (e.method === "Fetch.requestPaused" && p.networkId && (p.resourceType === "XHR" || p.resourceType === "Fetch")) {
      add(p.networkId, p.request);
      return;
    }
    const r = byId.get(p.requestId);
    if (!r) return;
    if (e.method === "Network.responseReceived") r.status = p.response.status;
    else if (e.method === "Network.loadingFailed") { r.done = true; r.failed = p.errorText || "failed"; wake(); }
    else if (e.method === "Network.loadingFinished") {
      try { r.res = parse((await page.cdp("Network.getResponseBody", { requestId: p.requestId })).body); } catch { /* 拿不到返回体 */ }
      const fake = bus.mocked.get(p.requestId);
      if (fake) { r.mocked = fake.rule; if (r.res === undefined) r.res = parse(fake.body); if (r.status === undefined) r.status = fake.status; }
      r.done = true;
      wake();
    }
  });
  const pick = (m, frag) => list.slice(m).filter((r) => r.url.includes(frag));
  const api = {
    mark: () => list.length,
    all: () => list,
    find: (m, frag) => pick(m, frag),
    // 等 m 之后地址含 frag、已经返回的请求凑够 count 个，返回它们；到 timeout 还不够就报错
    async wait(m, frag, { count = 1, timeout = 15000 } = {}) {
      const t0 = Date.now();
      for (;;) {
        const got = pick(m, frag).filter((r) => r.done);
        if (got.length >= count) return got;
        if (Date.now() - t0 > timeout) {
          const sent = pick(m, frag);
          throw new Error(`等请求 ${frag} 超时（${timeout}ms）：要 ${count} 个返回的，${sent.length ? `发出了 ${sent.length} 个、返回了 ${got.length} 个` : "一个都没发出"}`);
        }
        await new Promise((res) => { const w = () => { waiters.delete(w); res(); }; waiters.add(w); setTimeout(w, 200); });
      }
    },
    close: off,
  };
  return api;
}
