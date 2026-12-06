// qa-agent 真实语料检查的 node 部分：把 promote 生成的候选检查，放回生成它们的那次执行的证据上跑一遍。
// 由 tests/corpus.py 调用，不要直接跑：
//
//   node tests/corpus_eval.mjs <作业.json>
//
// 作业：{ engine, prefix, steps: [{ key, run, setup, returned, network, lines: [代码行…] }] }
// 每一步的 lines 是候选检查（已经去掉了 page. 的行和纯注释行），按顺序执行：
//   const / let 开头的行照常执行，出错这一步后面的不跑；别的行（expect、await api(...)）各自 try/catch，失败记下来接着跑。
// 结果打印成一行 CORPUS_RESULT <JSON>：[{ key, results: [{ line, ok, error?, skipped? }], notes: [离线判不了的说明] }]

import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const job = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const pw = path.join(job.engine, "executors", "playwright", "node_modules", "@playwright", "test", "index.mjs");
const { expect } = await import(pathToFileURL(pw).href);
const { reqMatch, reqName, pathOf } = await import(pathToFileURL(path.join(job.engine, "executors", "web", "req.mjs")).href);
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;

const parse = (s) => {
  if (typeof s !== "string") return s;
  try { return JSON.parse(s); } catch { return s; }
};
// 失败信息：第一行，加上差异里变了的行（toMatchObject 的 - / + 行），看得出差在哪
const firstLines = (e, n = 4) => {
  const lines = String(e?.message || e).replace(/\u001b\[[0-9;]*m/g, "").split("\n").filter((l) => l.trim());
  const diff = lines.filter((l) => /^[-+] /.test(l) && !/^[-+] (Expected|Received)\b/.test(l)).map((l) => l.replace(/\s+/g, " ").slice(0, 160));
  return (diff.length ? [lines[0], ...diff.slice(0, n)] : lines.slice(0, n)).join(" | ");
};

// 和回放时的 net（executors/playwright/net.mjs）同样的接口，数据换成这一步取证时的 network.json
// 和 net.mjs 一样：失败的请求（failed，如整页跳转打断的）也算「返回了」；取证时还没返回的（pending）回放时多半会返回，
// wait 按会返回算，记一条说明，不算失败。
// --control 补发的对照请求先不放进记录：候选里 api(…) 调到同一个请求（方法、路径都对上）时才放进来，和回放时一样
function fakeNet(network, notes) {
  const conv = (r) => ({ url: r.url || "", method: r.method, body: parse(r.postData), status: r.status, res: parse(r.body), pending: !!r.pending, failed: !!r.failed });
  const list = (network || []).filter((r) => !r.control && !r.mocked).map(conv);
  const controls = (network || []).filter((r) => r.control).map(conv);
  const pick = (spec) => list.filter((r) => reqMatch(r, spec));
  return {
    mark: () => 0,
    all: () => list,
    find: (_m, spec) => pick(spec),
    async wait(_m, spec, { count = 1 } = {}) {
      const got = pick(spec);
      if (got.length >= count) {
        const late = got.slice(0, count).filter((r) => r.pending).length;
        if (late) notes.push(`等请求 ${reqName(spec)}：要 ${count} 个，其中 ${late} 个取证时还没返回，按会返回算（离线判不了）`);
        return got;
      }
      throw new Error(`等请求 ${reqName(spec)}：要 ${count} 个，证据里只有 ${got.length} 个`);
    },
    // 候选里的 api(url, body, method)：请求体里不能有 expect.* 这种检查写法；要对得上执行时补发的对照请求
    release(url, body, method = "POST") {
      const bad = [];
      const walk = (v) => { if (v && typeof v === "object") { if (typeof v.asymmetricMatch === "function") bad.push(String(v.toString?.() || "matcher")); else Object.values(v).forEach(walk); } };
      walk(body);
      if (bad.length) throw new Error(`api() 的请求体里放了检查用的写法（${bad.join("、")}），会原样发给后端`);
      const spec = { method, path: pathOf(url) };
      const hit = controls.filter((r) => reqMatch(r, spec));
      if (!hit.length) throw new Error(`api(${JSON.stringify(url)}, …, ${JSON.stringify(method)}) 对不上执行时补发的对照请求（${controls.map((r) => `${r.method} ${pathOf(r.url)}`).join("、") || "没有"}）`);
      list.push(...hit.map((r) => ({ ...r })));
      return null;
    },
  };
}

const DECL = /^(const|let|var)\s/;
const out = [];
for (const s of job.steps) {
  const results = s.lines.map((line) => ({ line, ok: null }));
  const notes = [];
  let body = "";
  s.lines.forEach((line, i) => {
    const code = line.trim();
    if (DECL.test(code)) body += `__at = ${i};\n${code}\n__ok(${i});\n`;
    else body += `try { ${code}\n__ok(${i}); } catch (e) { __fail(${i}, e); }\n`;
  });
  let at = -1;
  const net = fakeNet(s.network, notes);
  const env = {
    expect,
    setup: s.setup || {},
    name: (label = "") => `${job.prefix} ${s.run}${label ? ` ${label}` : ""}`,
    returned: s.returned,
    net,
    api: async (url, body, method) => net.release(url, body, method),
    __ok: (i) => { results[i].ok = true; },
    __fail: (i, e) => { results[i].ok = false; results[i].error = firstLines(e); },
  };
  const names = Object.keys(env);
  try {
    const fn = new AsyncFunction(...names, `let __at = -1;\ntry {\n${body}} catch (e) { e.__at = __at; throw e; }`);
    await fn(...names.map((k) => env[k]));
  } catch (e) {
    at = typeof e?.__at === "number" ? e.__at : -1;
    if (at >= 0) {
      results[at].ok = false;
      results[at].error = firstLines(e);
      for (let j = at + 1; j < results.length; j++) if (results[j].ok === null) { results[j].skipped = true; }
    } else {
      // 代码本身写不对（语法错），整步记一条
      results.forEach((r) => { if (r.ok === null) { r.ok = false; r.error = `这一步的候选代码执行不了：${firstLines(e, 2)}`; } });
    }
  }
  out.push({ key: s.key, results, notes });
}
console.log("CORPUS_RESULT " + JSON.stringify(out));
