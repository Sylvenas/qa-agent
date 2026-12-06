// qa-agent 接口路线的执行器：在浏览器里按角色的登录态发请求（page.fetch），按 Hurl 的写法判断言、取值。
// 浏览器是 Playwright（executors/playwright/job.mjs，默认）或 ego（config.yaml 的 executors.web: ego，旧做法）。
// 由 scripts/api.py 生成作业调用（runApi），一般不直接用。
//
// 作业（api.py 从 .hurl 用 hurlfmt 解析好）：
//   { base, home, identity, roles: { <角色>: { profileId, expectEmail } }, defaultRole, vars, stopOnFail,
//     entries: [{ line, step, role, method, url, headers: [{name, value}], query: [...], form: [...],
//                 body: { kind: "json" | "text" | "none", raw }, status: 200 | "*",
//                 captures: [{ name, query, filters, line, text }], asserts: [{ query, filters, predicate, line, text }],
//                 options: { delay, retry, retryInterval } }] }
// 角色：请求头 X-QA-Role 指定（发之前去掉）；none 是不带登录（credentials: "omit"）。
// 返回 { ok, env?, identities, results: [{ ...每条请求的证据, asserts: [{ line, text, ok, actual, message }], captures, error }] }

import { whoami, ensureLogin, redact } from "../web/evidence.mjs";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const BODY_MAX = 256 * 1024;

// ---------- 模板 ----------

const TPL = /\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}/g;

function lookup(vars, name) {
  if (!(name in vars)) throw new Error(`变量 {{${name}}} 没有值（前面的请求没取到，或没传进来）`);
  return vars[name];
}

function render(s, vars) {
  return String(s).replace(TPL, (_, n) => {
    const v = lookup(vars, n);
    return typeof v === "string" ? v : JSON.stringify(v);
  });
}

// JSON 请求体：引号里的 {{x}} 按字符串插入（转义），引号外的按 JSON 值插入（数字还是数字）
function renderJson(raw, vars) {
  let out = "", inStr = false, esc = false;
  for (let i = 0; i < raw.length; i++) {
    const c = raw[i];
    if (c === "{" && raw[i + 1] === "{") {
      const m = /^\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}/.exec(raw.slice(i));
      if (m) {
        const v = lookup(vars, m[1]);
        out += inStr ? JSON.stringify(typeof v === "string" ? v : JSON.stringify(v)).slice(1, -1) : JSON.stringify(v);
        i += m[0].length - 1;
        continue;
      }
    }
    out += c;
    if (inStr) {
      if (esc) esc = false;
      else if (c === "\\") esc = true;
      else if (c === '"') inStr = false;
    } else if (c === '"') inStr = true;
  }
  JSON.parse(out); // 替换完不是合法 JSON 就在这里报错
  return out;
}

// ---------- JSONPath（常用的子集）----------
// 支持 $、.key、['key']、[n]、[-n]、[*]、.*、..key、[?(@.a.b <op> 值)]、[?(@.a)]；op：== != < <= > >=

function tokenize(expr) {
  const s = expr.trim();
  if (!s.startsWith("$")) throw new Error(`JSONPath 要以 $ 开头：${expr}`);
  const toks = [];
  let i = 1;
  while (i < s.length) {
    if (s.startsWith("..", i)) {
      i += 2;
      const m = /^([A-Za-z0-9_$-]+|\*)/.exec(s.slice(i));
      if (!m) throw new Error(`JSONPath 写法不支持：${expr}`);
      toks.push({ t: "deep", key: m[1] });
      i += m[1].length;
    } else if (s[i] === ".") {
      i += 1;
      const m = /^([A-Za-z0-9_$-]+|\*)/.exec(s.slice(i));
      if (!m) throw new Error(`JSONPath 写法不支持：${expr}`);
      toks.push(m[1] === "*" ? { t: "all" } : { t: "key", key: m[1] });
      i += m[1].length;
    } else if (s[i] === "[") {
      const end = matchBracket(s, i);
      const inner = s.slice(i + 1, end).trim();
      i = end + 1;
      if (inner === "*") toks.push({ t: "all" });
      else if (/^-?\d+$/.test(inner)) toks.push({ t: "idx", n: Number(inner) });
      else if (/^(['"]).*\1$/.test(inner)) toks.push({ t: "key", key: inner.slice(1, -1) });
      else if (inner.startsWith("?(") && inner.endsWith(")")) toks.push({ t: "filter", f: parseFilter(inner.slice(2, -1), expr) });
      else throw new Error(`JSONPath 写法不支持：[${inner}]（${expr}）`);
    } else {
      throw new Error(`JSONPath 写法不支持：${expr}`);
    }
  }
  return toks;
}

function matchBracket(s, i) {
  let depth = 0, q = null;
  for (let j = i; j < s.length; j++) {
    const c = s[j];
    if (q) { if (c === q) q = null; continue; }
    if (c === "'" || c === '"') q = c;
    else if (c === "[") depth++;
    else if (c === "]" && --depth === 0) return j;
  }
  throw new Error(`JSONPath 括号没配对：${s}`);
}

function parseFilter(src, expr) {
  const m = /^@((?:\.[A-Za-z0-9_$-]+)+)\s*(?:(==|!=|<=|>=|<|>)\s*(.+))?$/.exec(src.trim());
  if (!m) throw new Error(`JSONPath 过滤写法不支持：${src}（${expr}）`);
  const path = m[1].split(".").filter(Boolean);
  let value;
  if (m[2]) {
    const v = m[3].trim();
    if (/^(['"]).*\1$/.test(v)) value = v.slice(1, -1);
    else {
      try { value = JSON.parse(v); } // 数字、true、false、null
      catch { throw new Error(`JSONPath 过滤写法不支持：${src}（${expr}）`); }
    }
  }
  return { path, op: m[2], value };
}

function deepAll(v, key, out) {
  if (Array.isArray(v)) v.forEach((x) => deepAll(x, key, out));
  else if (v && typeof v === "object") {
    for (const [k, x] of Object.entries(v)) {
      if (key === "*" || k === key) out.push(x);
      deepAll(x, key, out);
    }
  }
}

function cmp(a, op, b) {
  switch (op) {
    case "==": return a === b;
    case "!=": return a !== b;
    case "<": return a < b;
    case "<=": return a <= b;
    case ">": return a > b;
    case ">=": return a >= b;
    default: return a !== undefined && a !== null;
  }
}

// 返回 { values, definite }：definite（没有通配、过滤、..）时取第一个值，否则是列表
export function jsonpath(doc, expr) {
  const toks = tokenize(expr);
  // 只有 .key、[n] 的是单值；有通配、过滤、.. 的结果是列表（父级不存在时是空列表，count 得 0）
  const definite = toks.every((tk) => tk.t === "key" || tk.t === "idx");
  let cur = [doc];
  for (const tk of toks) {
    const next = [];
    for (const v of cur) {
      if (tk.t === "key") { if (v && typeof v === "object" && !Array.isArray(v) && tk.key in v) next.push(v[tk.key]); }
      else if (tk.t === "idx") { if (Array.isArray(v)) { const n = tk.n < 0 ? v.length + tk.n : tk.n; if (n >= 0 && n < v.length) next.push(v[n]); } }
      else if (tk.t === "all") { if (Array.isArray(v)) next.push(...v); else if (v && typeof v === "object") next.push(...Object.values(v)); }
      else if (tk.t === "deep") { deepAll(v, tk.key, next); }
      else if (tk.t === "filter") {
        const items = Array.isArray(v) ? v : v && typeof v === "object" ? Object.values(v) : [];
        for (const it of items) {
          const got = tk.f.path.reduce((o, k) => (o && typeof o === "object" ? o[k] : undefined), it);
          if (cmp(got, tk.f.op, tk.f.value)) next.push(it);
        }
      }
    }
    cur = next;
  }
  return { values: cur, definite };
}

// ---------- 查询、过滤、断言（Hurl 的写法）----------

export const UNSET = Symbol("没有值");

function query(q, res, vars) {
  switch (q.type) {
    case "status": return res.status;
    case "url": return res.url;
    case "duration": return res.ms;
    case "header": {
      const want = String(q.name).toLowerCase();
      const hit = Object.entries(res.headers || {}).find(([k]) => k.toLowerCase() === want);
      return hit ? hit[1] : UNSET;
    }
    case "body": return res.body;
    case "jsonpath": {
      if (res.json === UNSET) throw new Error("返回不是 JSON，不能用 jsonpath");
      const { values, definite } = jsonpath(res.json, render(q.expr, vars));
      if (definite) return values.length ? values[0] : UNSET;
      return values;
    }
    case "regex": {
      const m = new RegExp(regexSrc(q.expr ?? q.value, vars)).exec(res.body ?? "");
      return m ? (m[1] ?? m[0]) : UNSET;
    }
    case "variable": return q.name in vars ? vars[q.name] : UNSET;
    default: throw new Error(`执行器不支持查询 ${q.type}`);
  }
}

function regexSrc(v, vars) {
  if (v && typeof v === "object") v = v.value ?? v.expr ?? "";
  const s = render(String(v), vars);
  const m = /^\/(.*)\/$/.exec(s);
  return m ? m[1] : s;
}

function applyFilters(v, filters, vars) {
  for (const f of filters || []) {
    if (v === UNSET) throw new Error(`没取到值，不能再做 ${f.type}`);
    switch (f.type) {
      case "count": if (!Array.isArray(v) && typeof v !== "string") throw new Error("count 只能用在列表上"); v = v.length; break;
      case "nth": { if (!Array.isArray(v)) throw new Error("nth 只能用在列表上"); const n = f.n < 0 ? v.length + f.n : f.n; v = n >= 0 && n < v.length ? v[n] : UNSET; break; }
      case "first": v = Array.isArray(v) && v.length ? v[0] : UNSET; break;
      case "last": v = Array.isArray(v) && v.length ? v[v.length - 1] : UNSET; break;
      case "toInt": v = parseInt(v, 10); if (Number.isNaN(v)) throw new Error("toInt 转不成整数"); break;
      case "toFloat": v = parseFloat(v); if (Number.isNaN(v)) throw new Error("toFloat 转不成数字"); break;
      case "toString": v = typeof v === "string" ? v : JSON.stringify(v); break;
      case "regex": { const m = new RegExp(regexSrc(f.value ?? f.expr, vars)).exec(String(v)); v = m ? (m[1] ?? m[0]) : UNSET; break; }
      case "split": v = String(v).split(render(f.sep, vars)); break;
      case "replace": v = String(v).split(render(f.old_value ?? f.old, vars)).join(render(f.new_value ?? f.new, vars)); break;
      default: throw new Error(`执行器不支持过滤 ${f.type}`);
    }
  }
  return v;
}

// 预期值；tpl 为真表示整个值就是一个 {{变量}}（取值来的数字和写在模板里的字符串可以互相比）
function expected(p, vars) {
  let v = p.value;
  if (v && typeof v === "object" && !Array.isArray(v) && "value" in v) v = v.value; // 正则之类
  if (typeof v === "string") {
    const only = /^\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}$/.exec(v);
    return only ? { want: lookup(vars, only[1]), tpl: true } : { want: render(v, vars), tpl: false };
  }
  return { want: v, tpl: false };
}

const typeName = (v) => (v === UNSET ? "没有值" : v === null ? "null" : Array.isArray(v) ? "列表" : typeof v);
// 严格比较类型（返回 "100" 不等于预期 100）；只有预期是 {{变量}} 时，数字/布尔和字符串按字面比
const eq = (a, b, loose = false) => {
  if (a === b) return true;
  if (loose && (typeof a === "string") !== (typeof b === "string") && [a, b].every((x) => ["string", "number", "boolean"].includes(typeof x))) {
    return String(a) === String(b);
  }
  return JSON.stringify(a) === JSON.stringify(b);
};

export function predicate(p, actual, vars) {
  const { want, tpl } = "value" in p ? expected(p, vars) : { want: undefined, tpl: false };
  const has = actual !== UNSET;
  // 和 Hurl 一样：取不到值时，除了 exists，别的断言（包括 != 和 not …）都不算过
  if (!has && p.type !== "exists") return { ok: false, want };
  let ok;
  switch (p.type) {
    case "==": ok = eq(actual, want, tpl); break;
    case "!=": ok = !eq(actual, want, tpl); break;
    case ">": ok = has && actual > want; break;
    case ">=": ok = has && actual >= want; break;
    case "<": ok = has && actual < want; break;
    case "<=": ok = has && actual <= want; break;
    case "startsWith": ok = has && String(actual).startsWith(String(want)); break;
    case "endsWith": ok = has && String(actual).endsWith(String(want)); break;
    case "contains": ok = has && (Array.isArray(actual) ? actual.some((x) => eq(x, want, tpl)) : String(actual).includes(String(want))); break;
    case "includes": ok = has && Array.isArray(actual) && actual.some((x) => eq(x, want, tpl)); break;
    case "matches": ok = has && new RegExp(regexSrc(p.value, vars)).test(String(actual)); break;
    case "exists": ok = has; break;
    case "isEmpty": ok = has && (Array.isArray(actual) || typeof actual === "string" ? actual.length === 0 : actual && typeof actual === "object" ? Object.keys(actual).length === 0 : false); break;
    case "isBoolean": ok = typeof actual === "boolean"; break;
    case "isCollection": ok = has && actual !== null && typeof actual === "object"; break;
    case "isNumber": ok = typeof actual === "number"; break;
    case "isInteger": ok = Number.isInteger(actual); break;
    case "isFloat": ok = typeof actual === "number" && !Number.isInteger(actual); break;
    case "isString": ok = typeof actual === "string"; break;
    case "isIsoDate": ok = typeof actual === "string" && /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/.test(actual); break;
    default: throw new Error(`执行器不支持断言 ${p.type}`);
  }
  if (p.not) ok = !ok;
  return { ok, want };
}

const show = (v) => (v === UNSET ? "（没有值）" : typeof v === "string" ? JSON.stringify(v.length > 300 ? v.slice(0, 300) + "…" : v) : JSON.stringify(v)?.slice(0, 300));

// ---------- 发请求 ----------

async function send(page, e, vars, role) {
  let url = render(e.url, vars);
  if (e.query?.length) {
    const u = new URL(url);
    for (const q of e.query) u.searchParams.append(render(q.name, vars), render(q.value, vars));
    url = u.toString();
  }
  const headers = {};
  for (const h of e.headers || []) if (h.name.toLowerCase() !== "x-qa-role") headers[h.name] = render(h.value, vars);
  let body;
  if (e.form?.length) {
    body = new URLSearchParams(e.form.map((f) => [render(f.name, vars), render(f.value, vars)])).toString();
    if (!Object.keys(headers).some((k) => k.toLowerCase() === "content-type")) headers["Content-Type"] = "application/x-www-form-urlencoded";
  } else if (e.body?.kind === "json") {
    body = renderJson(e.body.raw, vars);
    if (!Object.keys(headers).some((k) => k.toLowerCase() === "content-type")) headers["Content-Type"] = "application/json";
  } else if (e.body?.kind === "text") {
    body = render(e.body.raw, vars);
  }
  const t0 = Date.now();
  const r = await page.fetch(url, { method: e.method, headers, ...(body !== undefined ? { body } : {}),
    credentials: role === "none" ? "omit" : "include", timeout: 30000 });
  const text = typeof r.body === "string" ? r.body : r.body == null ? "" : String(r.body);
  let json = UNSET;
  try { json = JSON.parse(text); } catch { /* 不是 JSON */ }
  return { request: { url, method: e.method, headers, postData: redact(body ?? null) }, res: { status: r.status, url: r.url, headers: r.headers || {}, body: text, json, ms: Date.now() - t0 } };
}

function evaluate(e, res, vars) {
  const asserts = [];
  if (e.status !== "*" && e.status != null) {
    const ok = res.status === e.status;
    asserts.push({ line: e.statusLine, text: `HTTP ${e.status}`, ok, actual: res.status, ...(ok ? {} : { message: `实际 HTTP ${res.status}，预期 ${e.status}` }) });
  }
  const captures = [];
  let error = null;
  for (const c of e.captures || []) {
    try {
      const v = applyFilters(query(c.query, res, vars), c.filters, vars);
      if (v === UNSET) throw new Error("没取到值");
      vars[c.name] = v;
      captures.push({ name: c.name, value: v });
    } catch (err) {
      error = `第 ${c.line} 行取值 ${c.name} 失败：${err.message}`;
      captures.push({ name: c.name, error: err.message });
      break;
    }
  }
  for (const a of e.asserts || []) {
    try {
      const actual = applyFilters(query(a.query, res, vars), a.filters, vars);
      const { ok, want } = predicate(a.predicate, actual, vars);
      asserts.push({ line: a.line, text: a.text, ok, actual: show(actual), ...(ok ? {} : { message: `实际 ${show(actual)}（${typeName(actual)}）` + (want !== undefined ? `，预期 ${show(want)}` : "") }) });
    } catch (err) {
      asserts.push({ line: a.line, text: a.text, ok: false, message: err.message, unsupported: /不支持|括号没配对|要以 \$ 开头/.test(err.message) });
    }
  }
  return { asserts, captures, error };
}

// ---------- 入口 ----------

export async function runApi(job, { taskSpace }) {
  const spaces = [];
  const pages = {};
  const identities = {};
  try {
    const roles = Object.entries(job.roles || {}).filter(([r]) => r !== "none");
    for (const [role, r] of roles) {
      const space = await taskSpace(`qa-agent api ${role} ${Date.now()}`, r.profileId ? { profileId: r.profileId, role } : { role });
      spaces.push(space);
      const page = space.page("p1");
      await page.goto(job.base + (job.home || "/"), { timeout: 60000 });
      const who = job.project ? await ensureLogin(page, role, job) : await whoami(page, r.expectEmail, job.identity);
      identities[role] = who;
      if (!who.ok) return { ok: false, env: `角色 ${role}：${who.problem}`, identities, results: [] };
      pages[role] = page;
    }
    if (job.roles && "none" in job.roles && !Object.keys(pages).length) {
      // 只有不登录的请求：随便开一个页面，同源发、不带 cookie
      const space = await taskSpace(`qa-agent api none ${Date.now()}`, { role: null });
      spaces.push(space);
      pages.none = space.page("p1");
      await pages.none.goto(job.base + (job.home || "/"), { timeout: 60000 });
    }
    const vars = { ...(job.vars || {}) };
    const results = [];
    let stopped = false;
    let failed = false; // 有请求失败过：# qa-cleanup 后面的请求才跑
    for (const e of job.entries) {
      const role = e.role || job.defaultRole;
      const base = { line: e.line, step: e.step, role, method: e.method, ...(e.cleanup ? { cleanup: true } : {}) };
      if (e.cleanup && !failed) { results.push({ ...base, skipped: true, notNeeded: true }); continue; }
      if (stopped && !e.cleanup) { results.push({ ...base, skipped: true }); continue; }
      const page = pages[role] || (role === "none" ? Object.values(pages)[0] : null);
      if (!page) { results.push({ ...base, error: `角色 ${role} 没有登录的页面`, ok: false }); failed = true; stopped = job.stopOnFail; continue; }
      const tries = Math.max(1, (e.options?.retry ?? 0) + 1);
      let out;
      for (let k = 0; k < tries; k++) {
        if (k === 0 && e.options?.delay) await sleep(e.options.delay);
        if (k > 0) await sleep(e.options?.retryInterval ?? 1000);
        try {
          const { request, res } = await send(page, e, vars, role);
          const ev = evaluate(e, res, vars);
          out = { ...base, ...request, status: res.status, ms: res.ms,
            responseHeaders: res.headers, body: res.body.length > BODY_MAX ? res.body.slice(0, BODY_MAX) + `…（截断，共 ${res.body.length} 字符）` : res.body,
            ...ev, tries: k + 1 };
          if (!ev.error && ev.asserts.every((a) => a.ok)) break;
        } catch (err) {
          out = { ...base, url: e.url, error: `请求没发出去或读不了返回：${err.message}`, tries: k + 1 };
        }
      }
      out.ok = !out.error && (out.asserts || []).every((a) => a.ok);
      results.push(out);
      if (!out.ok && !e.cleanup) {
        failed = true;
        if (job.stopOnFail) stopped = true;
      }
    }
    return { ok: true, identities, results, vars: Object.keys(vars) };
  } catch (err) {
    return { ok: false, error: err.message, identities, results: [] };
  } finally {
    for (const s of spaces) await s.finish({ keep: [] });
  }
}
