// qa-agent：Web 用例的取证。AI 按用例执行时直接用；回放（replay-runtime.mjs）也用这里的 settle、captureNetwork。
//
// 用 Playwright 执行时（默认），web.py step 已经替你做了 begin / end，见 executors/playwright/README.md。
// 在 ego-browser nodejs 脚本里（旧做法，env 是 qa.py env 打印的 JSON）：
//   const ev = await import("file://" + env.engine + "/executors/ego/evidence.mjs");
//   const who = await ev.ensureLogin(page, "<角色 key>", env);   // 核对登录的是不是这个角色；没登录、登错人时按 config.yaml 的 login 自动登录或切换。who.ok 为 false 就停下
//   （没配 login 的项目等同于 ev.whoami(page, "<这个角色的邮箱>", env.identity)，只核对不登录）
//   const rec = ev.recorder(page, "<runs/<id> 的绝对路径>", "t1");
//   await rec.begin();                          // 每一步操作前
//   …这一步的操作…
//   const r = await rec.end("s3", { control: { url: "/api/…/query", body: {} } });   // 不改数据的查询
//   ev.noRequest(r.net, "/update/", "/query/");  // 「没发某个请求」要有对照查询才算数
//
// end() 先等页面停下来再取证（做法参考 agent-qa 的 waitForPageReady + settle）：
//   这一步发出的 XHR / fetch 都返回了、之后 0.5 秒没有新请求；页面上没有转圈（aria-busy、aria-label 含 loading）；
//   有限次的动画放完；页面文字连续三次一样。最多等 settleMs（默认 10 秒），到点还没停就照样取证，
//   r.state.settle.settled 为 false，pending 列出还没返回的请求：证据可能不全，别拿它判通过或不通过，加大 settleMs 重取。
//
// end() 留下三个文件，路径在 r.evidence：
//   t1-s3.png           截图
//   t1-s3.network.json  这一步的 XHR / fetch 请求（只留和页面同一主域名、或 hosts 里的域名的）：url、method、请求体、状态、返回；
//                       到取证时还没返回的带 pending: true，失败的带 failed，返回是假数据（mock.mjs）的带 mocked
//   t1-s3.state.json    地址、打开的弹窗（标题、文字、按钮和能不能点、表单字段的当前值）、标红的字段和报错文字、
//                       role=alert 的提示、这一步里弹出过的提示条、等待结果（settle）；没有弹窗时 fields 是整页的表单字段，text 是页面主体的文字
//                       fields 每项：label（字段名）、kind、value 或 checked、placeholder；下拉的 value 是框里显示的文字（没选时是占位文字）
//                       自定义控件（如选图）多半没有 aria-invalid，它的报错只在弹窗文字里
//
// 原则同回放：按用户看得见的东西（ARIA 角色、文字、位置）读页面，不写 UI 库的类名。

const fs = await import("node:fs/promises");
const cp = await import("node:child_process");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- 浏览器端（会被序列化进页面执行，不能引用外部变量） ----------

// 页面文字的指纹，加上还在转圈的元素、还在放的有限次动画（无限循环的转圈图标靠 busy 判断）
function pageQuiet() {
  const t = document.body.innerText || "";
  let h = 0;
  for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) | 0;
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
  };
  const busy = [...document.querySelectorAll('[aria-busy="true"],[aria-label*="loading" i],progress:not([value])')].filter(vis).length;
  let anim = 0;
  try {
    anim = document.getAnimations().filter((a) => a.playState === "running" && a.effect
      && a.effect.getComputedTiming().iterations !== Infinity).length;
  } catch { /* 老浏览器没有 getAnimations */ }
  return { len: t.length, h, ready: document.readyState, busy, anim };
}

// 记下这一步里弹出过的提示条：固定定位、不在弹窗里的新内容（顶部提示、角落通知）。它们几秒就消失，截图常常赶不上。
function pageWatch() {
  const DLG = "[role=dialog],[role=alertdialog],[aria-modal=true]";
  if (window.__qaWatch) { window.__qaWatch.seen = []; return; }
  const w = { seen: [] };
  const fixedAncestor = (el) => {
    for (let e = el; e && e !== document.body; e = e.parentElement) if (getComputedStyle(e).position === "fixed") return e;
    return null;
  };
  w.obs = new MutationObserver((muts) => {
    for (const m of muts) {
      for (const n of m.addedNodes) {
        const el = n.nodeType === 1 ? n : n.parentElement;
        const f = el && fixedAncestor(el);
        if (!f || f.closest(DLG) || f.querySelector(DLG)) continue;
        const t = (f.innerText || "").trim();
        if (t && t.length <= 300 && !w.seen.includes(t)) w.seen.push(t);
      }
    }
  });
  w.obs.observe(document.body, { childList: true, subtree: true });
  window.__qaWatch = w;
}

function pageState() {
  const DLG = "[role=dialog],[role=alertdialog],[aria-modal=true]";
  const vis = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) !== 0;
  };
  const text = (el, n) => (el.innerText || "").replace(/[ \t]+/g, " ").replace(/\n\s*\n+/g, "\n").trim().slice(0, n);
  const oneLine = (s, n) => String(s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const CONTROL = "input:not([type=hidden]),textarea,select,[role=switch],[role=checkbox],[role=radio],[role=combobox],[role=spinbutton],[role=slider],[contenteditable=true]";
  // 没有 label 关联的控件：往上找这个字段自己的区域（还没包进别的控件），里面恰好一个 <label> 就用它；
  // 没有 label 时用区域里的文字：去掉控件自己显示的值，再去掉紧贴控件的那层文字（如字数计数「0 / 1024」）
  // 区域里能当字段名的文字：只要和控件同一行或在它上面的（字段名在上面或左右）；控件下面的报错、说明、字数不算，
  // 报错、提示（role=alert / status、aria-live、被 aria-describedby / aria-errormessage 指向的）在哪都不算
  const MSG = "[role=alert],[role=status],[aria-live]";
  const noMsg = (a, el) => {
    const ids = [el, ...a.querySelectorAll("[aria-describedby],[aria-errormessage]")]
      .flatMap((c) => [c.getAttribute("aria-errormessage"), ...(c.getAttribute("aria-describedby") || "").split(/\s+/)]).filter(Boolean);
    const msgs = [...a.querySelectorAll(MSG), ...ids.map((id) => document.getElementById(id))].filter((m) => m && a.contains(m) && !m.contains(el));
    const bottom = el.getBoundingClientRect().bottom;
    const parts = [];
    const w = document.createTreeWalker(a, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (!n.textContent.trim() || el.contains(n) || msgs.some((m) => m.contains(n))) continue;
      const r = document.createRange();
      r.selectNodeContents(n);
      const box = r.getBoundingClientRect();
      if (!box.width && !box.height) continue; // 看不见的
      if (box.top >= bottom - 2) continue; // 在控件下面
      parts.push(n.textContent);
    }
    return oneLine(parts.join(" "), 400);
  };
  const nearLabel = (el, shown) => {
    const own = oneLine(shown, 200);
    let a = el;
    let inner = "";
    let outer = "";
    for (let i = 0; i < 8 && a.parentElement && a.parentElement !== document.body; i++) {
      a = a.parentElement;
      if ([...a.querySelectorAll(CONTROL)].some((c) => c !== el && !c.contains(el) && !el.contains(c))) break;
      const ls = [...a.querySelectorAll("label")].filter((l) => !l.contains(el) && vis(l));
      if (ls.length === 1) return ls[0].innerText;
      if (ls.length > 1) break;
      const t = (own ? noMsg(a, el).replace(own, "") : noMsg(a, el)).trim();
      if (t.length > 120) break;
      if (t && !inner) inner = t;
      if (t) outer = t;
    }
    return (outer !== inner && outer.replace(inner, "").trim()) || inner;
  };
  const labelOf = (el, shown = "") => {
    const byId = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    const refs = (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean)
      .map((id) => document.getElementById(id)?.innerText).filter(Boolean).join(" ");
    return oneLine(el.getAttribute("aria-label") || refs || byId?.innerText || el.closest("label")?.innerText
      || nearLabel(el, shown) || el.getAttribute("placeholder") || el.getAttribute("name") || el.id || el.tagName, 80);
  };
  // 表单字段的当前值：输入框的值、开关和勾选框勾没勾、下拉框里显示的文字
  const fieldsIn = (root) => {
    const out = [];
    for (const el of root.querySelectorAll(CONTROL)) {
      if (el.parentElement?.closest("[role=combobox]")) continue; // 下拉框里的输入框算下拉框本身
      // 原生勾选框、下拉框的输入框常常是透明的，看它外面一两层是否可见
      if (!vis(el) && !vis(el.parentElement || el) && !vis(el.parentElement?.parentElement || el)) continue;
      const role = el.getAttribute("role");
      const type = (el.getAttribute("type") || "").toLowerCase();
      const f = {};
      if (el.tagName === "INPUT" && (type === "checkbox" || type === "radio")) {
        f.kind = type; f.checked = el.checked;
      } else if (role === "switch" || role === "checkbox" || role === "radio") {
        f.kind = role; f.checked = el.getAttribute("aria-checked") === "true";
      } else if (el.tagName === "SELECT") {
        f.kind = "select"; f.value = [...el.selectedOptions].map((o) => o.text).join(", ");
      } else if (role === "combobox") {
        f.kind = "combobox";
        // 框里显示的文字：往上找，只在框的高度内找（再往上就是整块区域了）
        let shown = el.value || "";
        for (let a = el, i = 0; !shown && i < 4 && a.parentElement; i++) {
          a = a.parentElement;
          if (a.getBoundingClientRect().height > 80) break;
          shown = oneLine(a.innerText, 200);
        }
        f.value = shown;
      } else if (role === "slider") {
        f.kind = "slider"; f.value = el.getAttribute("aria-valuenow") ?? el.value;
      } else if (el.isContentEditable && el.tagName !== "INPUT" && el.tagName !== "TEXTAREA") {
        f.kind = "editable"; f.value = text(el, 300);
      } else {
        f.kind = el.tagName === "TEXTAREA" ? "textarea" : role === "spinbutton" || type === "number" ? "number" : type === "password" ? "password" : "text";
        f.value = type === "password" ? (el.value ? "（已填，不显示）" : "") : String(el.value ?? "").slice(0, 300);
      }
      if (el.getAttribute("placeholder")) f.placeholder = el.getAttribute("placeholder");
      if (el.disabled === true || el.getAttribute("aria-disabled") === "true") f.disabled = true;
      if (el.getAttribute("aria-invalid") === "true") f.invalid = true;
      out.push({ label: labelOf(el, f.kind === "combobox" ? f.value : ""), ...f });
      if (out.length >= 60) break;
    }
    return out;
  };
  const dialogs = [...document.querySelectorAll(DLG)].filter(vis)
    .filter((el, _, all) => !all.some((o) => o !== el && o.contains(el)))
    .map((d) => {
      const ref = d.getAttribute("aria-labelledby");
      return {
        title: ((ref && document.getElementById(ref)?.innerText) || d.getAttribute("aria-label") || "").trim(),
        text: text(d, 2000),
        buttons: [...d.querySelectorAll("button,[role=button]")].filter(vis)
          .map((b) => ({ text: (b.innerText || b.getAttribute("aria-label") || "").trim(), disabled: b.disabled === true || b.getAttribute("aria-disabled") === "true" }))
          .filter((b) => b.text),
        fields: fieldsIn(d),
      };
    });
  const alerts = [...new Set([...document.querySelectorAll("[role=alert],[role=status]")].filter(vis).map((e) => text(e, 300)).filter(Boolean))];
  // 标红的字段和它旁边的报错文字（aria-describedby / aria-errormessage 指向的元素）
  const invalid = [...document.querySelectorAll("[aria-invalid=true]")].filter(vis).map((el) => ({
    field: labelOf(el),
    message: [el.getAttribute("aria-errormessage"), ...(el.getAttribute("aria-describedby") || "").split(/\s+/)]
      .filter(Boolean).map((id) => document.getElementById(id)).filter(vis).map((e) => text(e, 300)).filter(Boolean).join(" / "),
  }));
  return {
    url: location.href,
    title: document.title,
    dialogs,
    fields: dialogs.length ? undefined : fieldsIn(document.body), // 有弹窗时看弹窗里的 fields
    text: dialogs.length ? undefined : text(document.querySelector("main,[role=main]") || document.body, 3000), // 没有弹窗时页面主体的文字（列表行等）
    alerts,
    invalid,
    toasts: window.__qaWatch ? window.__qaWatch.seen.slice() : null, // null：这一步整页跳转过，没记到
  };
}

// ---------- Node 端 ----------

const QUIET_MS = 500; // 最后一个请求返回后，再这么久没有新请求，才算网络停了（同 Playwright 的 networkidle）

// 等页面停下来，最多 maxMs。net 是 networkTracker：传了就同时等这一步的请求都返回。
// 返回 { settled, ms }；没停下来时多 pending（还没返回的请求）、busy（转圈的元素数）、anim、changing（文字还在变）。
export async function settle(page, maxMs = 6000, net = null) {
  let prev = null;
  let stable = 0;
  const t0 = Date.now();
  let lastBusy = t0;
  let s = { busy: 0, anim: 0 };
  for (;;) {
    if (net) await net.pump();
    try {
      s = await page.evaluate(pageQuiet);
      const key = `${s.len}:${s.h}:${s.ready}`;
      stable = key === prev && s.ready === "complete" ? stable + 1 : 0;
      prev = key;
    } catch {
      stable = 0; // 页面正在跳转
      prev = null;
    }
    const pending = net ? net.pending() : [];
    const now = Date.now();
    const busy = pending.length || s.busy || s.anim;
    if (busy) lastBusy = now;
    if (!busy && stable >= 2 && now - lastBusy >= (net ? QUIET_MS : 0)) return { settled: true, ms: now - t0 };
    if (now - t0 >= maxMs) {
      return { settled: false, ms: now - t0, pending: pending.map((r) => `${r.method} ${r.url}`), busy: s.busy, anim: s.anim, changing: stable < 2 };
    }
    await sleep(250);
  }
}

// 主域名（最后两段），用来去掉统计、埋点这类第三方请求
const siteOf = (u) => { try { return new URL(u).hostname.split(".").slice(-2).join("."); } catch { return ""; } };

// 跟踪一段时间里的 XHR / fetch：reset() 清空 → 操作 → pump() 随时收事件、pending() 看还没返回的 → capture() 取走。
// 只留和当前页面同一个主域名的（第三方的统计、埋点不留）。调用前要先 page.cdp("Network.enable", {})。
// 同一个 page 的浏览器事件只能取走一次（page.events() 取完就清空）：取证和接口拦截（mock.mjs）都从这里订阅，
// 谁调 drain() 都会把事件分给所有订阅者。开了 mock 之后不要自己直接调 page.events()。
// 放在 globalThis 上：同一个 page 即使被不同路径 import 了两份本模块，也只有一个分发
const buses = (globalThis.__qaEventBuses ??= new WeakMap());
export function eventBus(page) {
  let bus = buses.get(page);
  if (!bus) {
    const subs = new Set();
    bus = {
      mocked: new Map(), // Network 的 requestId → { rule, status, body }：被 mock.mjs 换成假数据的请求
      subscribe(fn) { subs.add(fn); return () => subs.delete(fn); },
      async drain() {
        const ev = await page.events();
        if (ev.length) for (const fn of subs) fn(ev);
        return ev.length;
      },
    };
    buses.set(page, bus);
  }
  return bus;
}

// opts.hosts：项目测试环境的域名（qa.py env 的 hosts）。接口在别的域名上（如客户页调另一个域名的接口）时也留
export function networkTracker(page, opts = {}) {
  const hostsOk = new Set(opts.hosts || []);
  const keep = (u, here) => siteOf(u) === here || (() => { try { return hostsOk.has(new URL(u).hostname); } catch { return false; } })();
  const reqs = new Map();
  const bus = eventBus(page);
  let buf = [];
  const unsubscribe = bus.subscribe((ev) => { buf.push(...ev); });
  const t = {
    close: unsubscribe,
    async reset() {
      await bus.drain();
      buf = [];
      reqs.clear();
    },
    async pump() {
      await bus.drain();
      const ev = buf;
      buf = [];
      if (!ev.length) return;
      const here = siteOf(await page.url());
      for (const e of ev) {
        const p = e.params || {};
        if (e.method === "Network.requestWillBeSent") {
          if ((p.type === "XHR" || p.type === "Fetch") && keep(p.request.url, here)) {
            reqs.set(p.requestId, { url: p.request.url, method: p.request.method, postData: p.request.postData, loaderId: p.loaderId, done: false });
          }
          continue;
        }
        // 被 mock.mjs 换成假数据的请求，Chrome 不发 requestWillBeSent，从拦截事件里登记
        if (e.method === "Fetch.requestPaused" && p.networkId && (p.resourceType === "XHR" || p.resourceType === "Fetch")
          && keep(p.request.url, here) && !reqs.has(p.networkId)) {
          reqs.set(p.networkId, { url: p.request.url, method: p.request.method, postData: p.request.postData, done: false });
          continue;
        }
        // 整页跳转（reload、goto）后，旧页面还没返回的请求不会再有结束事件，不再等它们
        if (e.method === "Page.frameNavigated" && p.frame && !p.frame.parentId) {
          for (const r of reqs.values()) {
            if (!r.done && r.loaderId && r.loaderId !== p.frame.loaderId) { r.done = true; r.failed = "页面跳转了，旧页面的请求没等到返回"; }
          }
          continue;
        }
        const r = reqs.get(p.requestId);
        if (!r) continue;
        if (e.method === "Network.responseReceived") r.status = p.response.status;
        else if (e.method === "Network.loadingFinished") r.done = true;
        else if (e.method === "Network.loadingFailed") { r.done = true; r.failed = p.errorText || "failed"; }
      }
    },
    pending() {
      return [...reqs.values()].filter((r) => !r.done);
    },
    // 收尾：最多再等 waitMs 让还没返回的请求返回，再取请求体和返回体。
    // keepPending：还没返回的留着继续跟（recorder 的 again() 接着等它们）；返回里每条带不可枚举的 _id
    async capture(waitMs = 0, { keepPending = false } = {}) {
      await t.pump();
      for (const t0 = Date.now(); t.pending().length && Date.now() - t0 < waitMs;) {
        await sleep(100);
        await t.pump();
      }
      const list = [];
      for (const [id, r] of reqs) {
        const out = { url: r.url, method: r.method, postData: r.postData, status: r.status };
        if (r.method !== "GET" && !out.postData) {
          try { out.postData = (await page.cdp("Network.getRequestPostData", { requestId: id })).postData; } catch { out.postData = null; }
        }
        out.postData = redact(out.postData); // 登录请求里的密码不进证据
        const fake = bus.mocked.get(id);
        if (r.done && !r.failed) {
          try { out.body = (await page.cdp("Network.getResponseBody", { requestId: id })).body; } catch { out.body = fake ? fake.body : null; }
        } else {
          out.body = fake ? fake.body : null;
        }
        if (fake && out.status === undefined) out.status = fake.status;
        if (!r.done) out.pending = true;
        if (r.failed) out.failed = r.failed;
        if (fake) out.mocked = fake.rule; // 这条返回是假数据（mock.mjs），值是用的哪条规则
        Object.defineProperty(out, "_id", { value: id, enumerable: false });
        list.push(out);
      }
      if (keepPending) { for (const [id, r] of [...reqs]) if (r.done) reqs.delete(id); } else reqs.clear();
      return list;
    },
  };
  return t;
}

// 取上次调用以来的 XHR / fetch 请求和返回（一次性，不等）；要等请求返回用 networkTracker + settle。
export async function captureNetwork(page) {
  const t = networkTracker(page);
  try { return await t.capture(); } finally { t.close(); }
}

// 用当前登录身份调接口；返回解析后的 JSON，不是 JSON 时返回 { code: null, status, raw }
export async function api(page, url, body, method = "POST") {
  const r = await page.fetch(url, method === "GET"
    ? { method }
    : { method, headers: { "content-type": "application/json" }, body: JSON.stringify(body ?? {}) });
  try {
    return JSON.parse(r.body);
  } catch {
    return { code: null, status: r.status, raw: String(r.body ?? "").slice(0, 500) };
  }
}

// 核对登录身份；ok 为 false 时 problem 写了原因，要停下请用户处理
const getPath = (obj, path) => String(path || "").split(".").filter(Boolean).reduce((o, k) => (o == null ? undefined : o[k]), obj);

// 核对登录身份。identity 是项目 config.yaml 的 identity（qa.py env 打印出来的那份）：
//   { request: { method, url, body }, ok: { path, equals }, email, name, org, roles }   后面几项是返回里的字段路径
//   identity 为 null：项目不用登录（公开页面），直接通过
// ok 为 false 时 problem 写了原因，要停下请用户处理
export async function whoami(page, expectEmail, identity) {
  if (identity === null) return { ok: true, skipped: "项目不用登录（config.yaml 的 identity 是 null）" };
  if (!identity || !identity.request?.url) return { ok: false, problem: "没传 identity：先跑 qa.py env，把它打印的 identity 传进来" };
  const q = identity.request;
  const r = await api(page, q.url, q.body ?? {}, (q.method || "POST").toUpperCase());
  const okRule = identity.ok || {};
  if (okRule.path && getPath(r, okRule.path) !== okRule.equals) {
    return { ok: false, loggedOut: true, problem: `没有登录（${okRule.path} = ${JSON.stringify(getPath(r, okRule.path))}）` };
  }
  let roles = identity.roles ? getPath(r, identity.roles) : undefined;
  try { if (typeof roles === "string") roles = JSON.parse(roles); } catch { /* 保留原样 */ }
  const field = (path) => (path ? getPath(r, path) : undefined);
  const who = { name: field(identity.name), email: field(identity.email), org: field(identity.org), roles };
  if (expectEmail && String(who.email || "").toLowerCase() !== expectEmail.toLowerCase()) {
    return { ok: false, ...who, problem: `登录的是 ${who.email}，这个角色应是 ${expectEmail}` };
  }
  return { ok: true, ...who };
}

// ---------- 测试账号自动登录 ----------
//
// 项目 config.yaml 的 login（可选）：
//   login:
//     request: { method: POST, url: /api/login, body: { username: "{email}", password: "{password}" } }   # {email}、{password} 换成账号表里的
//     logout: { method: POST, url: /api/logout }   # 可选：切换账号前先退出；访客角色也靠它退出
//     message: errorMessage                          # 可选：登录失败时返回里说原因的字段路径
//     hosts: [test.example.com]                      # 只在这些测试环境域名上自动登录，别的域名一律不登
// 账号和密码在 knowledge/accounts.local.md（不进 git），由 scripts/accounts.py 读：密码不经过 AI，也不写进作业文件和证据。

// 敏感字段（密码之类）换成 ***：JSON 和表单两种请求体都处理；没有敏感字段时原样返回
const SECRET_KEY = /pass(word|wd)?$|^pwd$|secret/i;
export function redact(body) {
  if (typeof body !== "string" || !body) return body;
  try {
    let hit = false;
    const scrub = (o) => {
      if (Array.isArray(o)) return o.map(scrub);
      if (o && typeof o === "object") {
        for (const k of Object.keys(o)) {
          if (SECRET_KEY.test(k) && (typeof o[k] !== "object" || o[k] === null)) { o[k] = "***"; hit = true; } else o[k] = scrub(o[k]);
        }
      }
      return o;
    };
    const o = scrub(JSON.parse(body));
    return hit ? JSON.stringify(o) : body;
  } catch {
    return body.replace(/((?:^|&)[^=&]*(?:pass(?:word|wd)?|pwd|secret)[^=&]*=)[^&]*/gi, "$1***");
  }
}

// 角色的账号（scripts/accounts.py 读 accounts.local.md）：{ key, profile, email, guest, password }
function accountFor(env, role) {
  const out = cp.execFileSync(env.python || "python3", [`${env.engine}/scripts/accounts.py`, "_secret", role], {
    env: { ...process.env, QA_AGENT_PROJECT: env.project, QA_AGENT_INTERNAL: "1" }, stdio: ["ignore", "pipe", "pipe"], timeout: 30000,
  });
  return JSON.parse(out.toString());
}

const fillVars = (v, vars) => (typeof v === "string" ? v.replace(/\{(email|password)\}/g, (_, k) => vars[k])
  : Array.isArray(v) ? v.map((x) => fillVars(x, vars))
    : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, fillVars(x, vars)])) : v);

async function logout(page, L) {
  if (!L?.logout?.url) return false;
  await api(page, L.logout.url, L.logout.body ?? {}, (L.logout.method || "POST").toUpperCase());
  return true;
}

// 让这个页面登录成角色 role 的账号。env 是 qa.py env 打印的那份（要 project、engine、identity、login）；作业里传的同名字段也行。
// 已经是这个人：直接返回 whoami 的结果。没登录或登的是别人：配了 login 就退出、登录、再核对，成功后重新打开当前页。
// 访客角色（保持未登录）：登着别人就退出。opts.reload 为 false 时登录后不重新打开页面。
// 返回 { ok, name, email, org, roles, switched?, problem? }；ok 为 false 就停下（回放判 env）。
export async function ensureLogin(page, role, env, opts = {}) {
  if (env.identity === null) return { ok: true, skipped: "项目不用登录（config.yaml 的 identity 是 null）" };
  let acc;
  try {
    acc = accountFor(env, role);
  } catch (e) {
    return { ok: false, problem: String(e.stderr || e.message).trim().split("\n").pop() };
  }
  const L = env.login;
  if (acc.guest) {
    const who = await whoami(page, null, env.identity);
    if (!who.ok || who.skipped) return { ok: true, guest: true };
    if (!(await logout(page, L))) return { ok: false, problem: `这个角色应保持未登录，现在登录着 ${who.email}：config.yaml 的 login 没写 logout，请在这个 profile 里手动退出` };
    const again = await whoami(page, null, env.identity);
    if (again.ok) return { ok: false, problem: `退出登录后仍登录着 ${again.email}` };
    if (opts.reload !== false) await page.goto(await page.evaluate(() => location.href), { timeout: 60000 });
    return { ok: true, guest: true, switched: `退出了 ${who.email}` };
  }
  const who = await whoami(page, acc.email, env.identity);
  if (who.ok) return who;
  if (!L?.request?.url) return { ...who, problem: `${who.problem}；config.yaml 没配 login，不会自动登录：请在 ego 的 ${acc.profile} 里登录 ${acc.email}` };
  const host = await page.evaluate(() => location.host);
  if (!(L.hosts || []).includes(host)) return { ...who, problem: `${who.problem}；${host} 不在 config.yaml 的 login.hosts 里，不自动登录` };
  if (!acc.email) return { ...who, problem: `${who.problem}；角色 ${role} 在 accounts.local.md 里没有账号` };
  if (!acc.password) return { ...who, problem: `${who.problem}；${acc.email} 在 accounts.local.md 里没写密码，不能自动登录` };
  if (who.email) await logout(page, L);
  const r = await api(page, L.request.url, fillVars(L.request.body ?? {}, { email: acc.email, password: acc.password }),
    (L.request.method || "POST").toUpperCase());
  const after = await whoami(page, acc.email, env.identity);
  if (!after.ok) {
    const why = L.message ? getPath(r, L.message) : null;
    return { ...after, problem: `自动登录 ${acc.email} 没成功${why ? `：${why}` : ""}（${after.problem}）。登录接口有频率限制，先别反复重试` };
  }
  if (opts.reload !== false) await page.goto(await page.evaluate(() => location.href), { timeout: 60000 });
  return { ...after, switched: who.email ? `从 ${who.email} 切换过来` : "自动登录" };
}

// 每一步：begin() → 操作 → end(步骤编号)
// opts.hosts 同 networkTracker
export function recorder(page, runDir, testId, opts = {}) {
  let enabled = false;
  let last = null; // 刚做完的那一步：{ stepId, net }，again() 用
  const tracker = networkTracker(page, opts);
  return {
    async begin() {
      if (!enabled) { await page.cdp("Network.enable", {}); enabled = true; }
      await tracker.reset(); // 清掉之前的事件，end() 只拿这一步的
      await page.evaluate(pageWatch);
    },
    // opts.settleMs：最多等页面停下来多久（默认 10000）；保存、导出这类慢操作可以加大
    // opts.control：{ url, body, method } 不改数据的查询，证明网络记录开着（「没发请求」的对照）
    // opts.waitMs：发对照查询前等多久，防抖的请求晚一点才发（默认 1000）
    // opts.screenshot：false 时不截图
    async end(stepId, opts = {}) {
      const wait = await settle(page, opts.settleMs ?? 10000, tracker);
      if (opts.control) {
        await sleep(opts.waitMs ?? 1000);
        await api(page, opts.control.url, opts.control.body, opts.control.method);
      }
      const net = await tracker.capture(opts.control ? 2000 : 0, { keepPending: true });
      if (opts.control) { // 标出补发的对照请求：核对和 promote 要分得清
        const c = [...net].reverse().find((r) => r.url.split("?")[0].endsWith(opts.control.url.split("?")[0]) && (r.method || "GET") === (opts.control.method || "POST"));
        if (c) c.control = true;
      }
      last = { stepId, net };
      return write(stepId, net, wait, opts);
    },
    // 刚做完的那一步证据不全（没等到页面停下来）：不重做操作，接着等，再取证。之前没返回的请求换成返回后的，
    // 之后才发出的（如保存后刷新列表）补进来；截图、页面状态重取。覆盖这一步的证据文件。
    async again(stepId, opts = {}) {
      if (!last || last.stepId !== stepId) throw new Error(`只能重新取证刚做完的那一步（刚做完的是 ${last?.stepId ?? "没有"}）`);
      const wait = await settle(page, opts.settleMs ?? 30000, tracker);
      const more = await tracker.capture(0, { keepPending: true });
      const byId = new Map(more.map((r) => [r._id, r]));
      const net = last.net.map((r) => (r.pending && byId.has(r._id) ? byId.get(r._id) : r));
      const had = new Set(last.net.map((r) => r._id));
      net.push(...more.filter((r) => !had.has(r._id)));
      last = { stepId, net };
      return write(stepId, net, { ...wait, again: true }, opts);
    },
  };
  async function write(stepId, net, wait, opts) {
      const state = await page.evaluate(pageState);
      state.settle = wait;
      const base = `${testId}-${stepId}`;
      const evidence = [];
      if (opts.screenshot !== false) {
        await page.screenshot({ path: `${runDir}/${base}.png` });
        evidence.push(`${base}.png`);
      }
      await fs.writeFile(`${runDir}/${base}.network.json`, JSON.stringify(net, null, 2));
      await fs.writeFile(`${runDir}/${base}.state.json`, JSON.stringify(state, null, 2));
      evidence.push(`${base}.network.json`, `${base}.state.json`);
      return { net, state, evidence, settled: wait.settled };
  }
}

// 网址里含 frag 的请求
export function requests(net, frag) {
  return net.filter((r) => r.url.includes(frag));
}

// 「没发 frag 请求」：要录到对照请求（controlFrag）才算数，只有空记录分不清是没发还是没录
export function noRequest(net, frag, controlFrag) {
  if (!controlFrag || !net.some((r) => r.url.includes(controlFrag))) {
    return { ok: false, why: "没录到对照请求，判不了（end() 要传 control）" };
  }
  const sent = requests(net, frag).length;
  return sent ? { ok: false, why: `发了 ${sent} 次 ${frag}` } : { ok: true, why: `录到了对照请求 ${controlFrag}，没有 ${frag}` };
}

// 存一份自己整理的证据（如对照查询前后的条数）
export async function save(runDir, name, obj) {
  await fs.writeFile(`${runDir}/${name}`, typeof obj === "string" ? obj : JSON.stringify(obj, null, 2));
  return name;
}
