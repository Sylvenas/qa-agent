// qa-agent：用 Playwright 当网页的执行工具（底座）。AI 执行（session.mjs）、回放（replay.spec.mjs）、
// 造数、接口路线、自检（job.mjs）都从这里开浏览器、按角色登录。
//
// 登录态：每个角色一个文件 <项目>/.qa-agent/.auth/<角色>.json（Playwright 的 storageState，cookie 和 localStorage），
// 不进 git。用前先调 config.yaml 的 identity 接口核对是不是这个角色；不是就按 login 用账号表里的密码登录（只在
// login.hosts 的域名上），再存回文件。访客角色（账号表里写了访客）不带登录态。账号表是网页、App、接口三条路线共用的。
//
// 页面：给出去的 page 就是 Playwright 的 Page，另外多几个方法，和 executors/web/ 下的通用模块（取证、造数、回放）对上：
//   page.fetch(url, { method, headers, body })  用这个页面的登录态调接口，返回 { status, body（文字）, headers }
//   page.cdp(method, params)                     发 Chrome DevTools 命令（请求体、返回体已经提前取好，跳转后也拿得到）
//   page.events()                                取走上次以来的 CDP 事件（Network.*、Page.frameNavigated、Fetch.requestPaused）
// 不要把这个 page 当参数传给 Playwright 自己的接口（如 context.newCDPSession(page)），用 page.raw。

import { chromium, devices, request as pwRequest } from "playwright";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";

export { devices };

const getPath = (obj, p) => String(p || "").split(".").filter(Boolean)
  .reduce((o, k) => (o == null ? undefined : o[/^\d+$/.test(k) ? Number(k) : k]), obj);

// ---------- 账号和登录态 ----------

// 角色的账号（scripts/accounts.py 读 accounts.local.md）：{ key, email, guest, password }。密码只在这个进程里用，不打印
export function account(env, role) {
  const out = execFileSync(env.python || "python3", [`${env.engine}/scripts/accounts.py`, "_secret", role], {
    env: { ...process.env, QA_AGENT_PROJECT: env.project, QA_AGENT_INTERNAL: "1" }, stdio: ["ignore", "pipe", "pipe"], timeout: 30000,
  });
  return JSON.parse(out.toString());
}

export function authDir(env) {
  const dir = path.join(env.project, ".auth");
  if (!fs.existsSync(dir)) {
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  }
  const ig = path.join(dir, ".gitignore");
  if (!fs.existsSync(ig)) fs.writeFileSync(ig, "*\n"); // 登录态一律不进 git，不靠项目自己的 .gitignore
  return dir;
}

export const statePath = (env, role) => path.join(authDir(env), `${role}.json`);

function writeState(file, state) {
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(state, null, 2), { mode: 0o600 });
  fs.renameSync(tmp, file);
}

const fillVars = (v, vars) => (typeof v === "string" ? v.replace(/\{(email|password)\}/g, (_, k) => vars[k])
  : Array.isArray(v) ? v.map((x) => fillVars(x, vars))
    : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, fillVars(x, vars)])) : v);

async function callJson(req, url, body, method = "POST") {
  const r = method === "GET" ? await req.get(url, { failOnStatusCode: false })
    : await req.fetch(url, { method, data: body ?? {}, failOnStatusCode: false });
  const text = await r.text();
  try { return JSON.parse(text); } catch { return { code: null, status: r.status(), raw: text.slice(0, 300) }; }
}

// 用 identity 接口看这个请求上下文登录的是谁
async function who(req, identity) {
  const q = identity.request;
  const r = await callJson(req, q.url, q.body ?? {}, (q.method || "POST").toUpperCase());
  const ok = identity.ok || {};
  if (ok.path && getPath(r, ok.path) !== ok.equals) return { loggedIn: false };
  const f = (p) => (p ? getPath(r, p) : undefined);
  return { loggedIn: true, email: f(identity.email), name: f(identity.name), org: f(identity.org) };
}

// 让角色 role 在 origin（如 https://testapi.example.com）上是登录的，返回 { ok, state（文件路径，访客为 null）, who, switched?, problem? }。
// 文件里已经是这个人：直接用。不是：配了 login 就登录并存回文件。
export async function ensureState(env, role, origin) {
  if (env.identity === null) return { ok: true, state: null, skipped: "项目不用登录（identity: null）" };
  let acc;
  try { acc = account(env, role); } catch (e) {
    return { ok: false, problem: String(e.stderr || e.message).trim().split("\n").pop() };
  }
  if (acc.guest) return { ok: true, state: null, guest: true };
  const file = statePath(env, role);
  const req = await pwRequest.newContext({ baseURL: origin, storageState: fs.existsSync(file) ? file : undefined });
  try {
    const before = await who(req, env.identity);
    if (before.loggedIn && String(before.email || "").toLowerCase() === String(acc.email || "").toLowerCase()) {
      return { ok: true, state: file, who: before };
    }
    const L = env.login;
    const host = new URL(origin).host;
    const why = before.loggedIn ? `登录的是 ${before.email}，这个角色应是 ${acc.email}` : "没有登录";
    if (!L?.request?.url) return { ok: false, problem: `${why}；config.yaml 没配 login，不会自动登录` };
    if (!(L.hosts || []).includes(host)) return { ok: false, problem: `${why}；${host} 不在 config.yaml 的 login.hosts 里，不自动登录` };
    if (!acc.email) return { ok: false, problem: `${why}；角色 ${role} 在 accounts.local.md 里没有账号` };
    if (!acc.password) return { ok: false, problem: `${why}；${acc.email} 在 accounts.local.md 里没写密码，不能自动登录` };
    if (before.loggedIn && L.logout?.url) await callJson(req, L.logout.url, L.logout.body ?? {}, (L.logout.method || "POST").toUpperCase());
    const r = await callJson(req, L.request.url, fillVars(L.request.body ?? {}, { email: acc.email, password: acc.password }),
      (L.request.method || "POST").toUpperCase());
    const after = await who(req, env.identity);
    if (!after.loggedIn || String(after.email || "").toLowerCase() !== acc.email.toLowerCase()) {
      const msg = L.message ? getPath(r, L.message) : null;
      return { ok: false, problem: `自动登录 ${acc.email} 没成功${msg ? `：${msg}` : ""}。登录接口有频率限制，先别反复重试` };
    }
    writeState(file, await req.storageState());
    return { ok: true, state: file, who: after, switched: before.loggedIn ? `从 ${before.email} 切换过来` : "自动登录" };
  } finally {
    await req.dispose();
  }
}

// ---------- 浏览器 ----------

export async function launch({ headed = process.env.QA_HEADED === "1" } = {}) {
  return chromium.launch({ headless: !headed });
}

// 设备：Playwright 的设备名（如 "iPhone 13"）或 null（桌面 1440×900）
export function contextOptions({ origin, device, state }) {
  const d = device ? devices[device] : null;
  if (device && !d) throw new Error(`Playwright 不认识设备「${device}」：用 Playwright 的设备名，如 "iPhone 13"、"Pixel 7"`);
  return { ...(d || { viewport: { width: 1440, height: 900 } }), baseURL: origin, ...(state ? { storageState: state } : {}) };
}

// 给角色开一个浏览器上下文：先确认登录态，再带着它开。返回 { context, auth }；auth.ok 为 false 时没开（context 为 null）
export async function roleContext(browser, env, { role, origin, device = null }) {
  const auth = role ? await ensureState(env, role, origin) : { ok: true, state: null };
  if (!auth.ok) return { context: null, auth };
  const context = await browser.newContext(contextOptions({ origin, device, state: auth.state }));
  context.setDefaultTimeout(10000);
  context.setDefaultNavigationTimeout(60000);
  return { context, auth };
}

// 上下文里的登录态存回角色的文件（页面里登录、切换过账号之后）；访客不存
export async function saveState(env, role, context) {
  if (!role) return;
  try {
    if (account(env, role).guest) return;
    writeState(statePath(env, role), await context.storageState());
  } catch { /* 存不了下次再登录 */ }
}

// ---------- 页面 ----------

const EVENTS = ["Network.requestWillBeSent", "Network.responseReceived", "Network.loadingFinished", "Network.loadingFailed",
  "Page.frameNavigated", "Fetch.requestPaused"];
const BODY_MAX = 2 * 1024 * 1024;

// 给 Playwright 的 page 加上 fetch / cdp / events（见文件开头）。同一个 page 只包一次
const wrapped = new WeakMap();
export async function wrap(page) {
  if (wrapped.has(page)) return wrapped.get(page);
  const cdp = await page.context().newCDPSession(page);
  const queue = [];
  const listeners = new Set();
  let queuing = false; // 有人开了 Network / Fetch 才攒事件，免得没人取时越攒越多
  const types = new Map(); // requestId → 资源类型
  const posts = new Map(); // requestId → 请求体（提前取好）
  const bodies = new Map(); // requestId → 返回体（提前取好；跳转之后 Chrome 就不给了）
  const remember = (m, k, v) => { m.set(k, v); if (m.size > 3000) m.delete(m.keys().next().value); };
  const eager = async (name, p) => {
    try {
      if (name === "Network.requestWillBeSent") {
        remember(types, p.requestId, p.type);
        if ((p.type === "XHR" || p.type === "Fetch") && p.request.hasPostData && p.request.postData === undefined) {
          remember(posts, p.requestId, (await cdp.send("Network.getRequestPostData", { requestId: p.requestId })).postData);
        }
      } else if (name === "Network.loadingFinished") {
        const t = types.get(p.requestId);
        if ((t === "XHR" || t === "Fetch") && (p.encodedDataLength || 0) <= BODY_MAX) {
          const b = await cdp.send("Network.getResponseBody", { requestId: p.requestId });
          remember(bodies, p.requestId, b.base64Encoded ? Buffer.from(b.body, "base64").toString("utf8") : b.body);
        }
      }
    } catch { /* 取不到就算了，用的时候再取一次 */ }
  };
  // 事件排成一队：先提前取好请求体、返回体，再按发生的顺序交出去（不能让「返回了」跑到「发出了」前面）
  let chain = Promise.resolve();
  for (const name of EVENTS) {
    cdp.on(name, (params) => {
      chain = chain.then(() => eager(name, params)).then(() => {
        const e = { method: name, params };
        if (queuing) { queue.push(e); if (queue.length > 50000) queue.shift(); }
        for (const fn of listeners) { try { fn(e); } catch { /* 订阅者自己的错 */ } }
      });
    });
  }
  await cdp.send("Page.enable");
  await cdp.send("Network.enable", { maxPostDataSize: 65536 });
  let anon = null;
  page.on("close", () => { anon?.dispose().catch(() => {}); });
  const extra = {
    raw: page,
    async fetch(url, opts = {}) {
      const cur = page.url();
      const abs = /^https?:/i.test(url) ? url : /^https?:/i.test(cur) ? new URL(url, cur).href : url; // 相对地址按当前页面算，空白页时按上下文的 baseURL
      // 和页面同源的：在页面里发（同 ego），取证的网络记录里看得到（「没发请求」的对照查询靠它）
      if (opts.credentials !== "omit" && /^https?:/i.test(cur) && new URL(abs).origin === new URL(cur).origin) {
        try {
          return await page.evaluate(async ([u, o]) => {
            const r = await fetch(u, { method: o.method || "GET", headers: o.headers, body: o.body, credentials: "include" });
            return { status: r.status, body: await r.text(), headers: Object.fromEntries(r.headers.entries()) };
          }, [abs, { method: opts.method, headers: opts.headers, body: opts.body }]);
        } catch { /* 页面正在跳转：改用下面的办法 */ }
      }
      // credentials: "omit"：不带登录态（接口路线的 none 角色）
      const req =opts.credentials === "omit" ? (anon ??= await pwRequest.newContext({ baseURL: /^https?:/i.test(cur) ? new URL(cur).origin : undefined })) : page.request;
      const r = await req.fetch(abs, {
        method: opts.method || "GET", headers: opts.headers, data: opts.body, failOnStatusCode: false, timeout: opts.timeout ?? 60000,
      });
      return { status: r.status(), body: await r.text(), headers: r.headers() };
    },
    async cdp(method, params = {}) {
      if (method === "Network.enable" || method === "Fetch.enable") queuing = true;
      if (method === "Network.getResponseBody" && bodies.has(params.requestId)) return { body: bodies.get(params.requestId), base64Encoded: false };
      if (method === "Network.getRequestPostData" && posts.has(params.requestId)) return { postData: posts.get(params.requestId) };
      if (method === "Network.enable") return {}; // 已经开着（带请求体大小设置），再开会重置
      return cdp.send(method, params);
    },
    async events() {
      await chain; // 等队里已经到的事件都处理完
      return queue.splice(0);
    },
    onEvent(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    url: () => page.url(),
  };
  const proxy = new Proxy(page, {
    get(target, key) {
      if (key in extra) return extra[key];
      const v = Reflect.get(target, key);
      return typeof v === "function" ? v.bind(target) : v;
    },
  });
  wrapped.set(page, proxy);
  return proxy;
}

// ---------- 给通用模块的 taskSpace（和 ego 的用法一样）----------
// 通用模块（executors/web/*.mjs、executors/http/runner.mjs）按 ego 的写法开「任务空间」：taskSpace(名字, { role }) → space.page("p1")。
// 这里每个空间是一个浏览器上下文，带着这个角色的登录态；space.finish() 时把登录态存回文件、关掉上下文。
export function host(browser, env, defaults = {}) {
  const spaces = [];
  return {
    spaces,
    async taskSpace(name, opts = {}) {
      const role = opts.role === undefined ? defaults.role : opts.role; // null：不登录（接口路线的 none）
      const origin = opts.origin || defaults.origin || env.web;
      const { context, auth } = await roleContext(browser, env, { role, origin, device: opts.device ?? defaults.device ?? null });
      if (!context) throw new Error(`角色 ${role} 登录不了：${auth.problem}`);
      const page = await wrap(await context.newPage());
      const space = {
        spaceId: name,
        auth,
        page() { return page; },
        async finish() {
          if (space.done) return;
          space.done = true;
          await saveState(env, role, context);
          await context.close().catch(() => {});
        },
      };
      spaces.push(space);
      return space;
    },
    async listTaskSpaces() { return []; },
    async profiles() { return []; },
    async closeAll() { for (const s of spaces) await s.finish(); },
  };
}
