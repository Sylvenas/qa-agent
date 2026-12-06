// qa-agent：测试数据的造和清（通用部分）。每类数据怎么造、查、删，由项目自己的造数接口提供：
// 项目 config.yaml 的 data.adapter（如 .qa-agent/data/adapter.mjs），它导出：
//   kinds({ page, whoami, randomUUID, prefix }) → { <类型>: { make(o), find(关键字) → [{ id, name, owner }], remove(x), created?(r), deleted?(r) } }
//     created(r) / deleted(r) 可选：从一条请求认出「建了 / 删了这类数据」。r = { url, method, status, req, res }（req、res 是解析好的 JSON），
//     created 返回 { id, name } 或它的数组，deleted 返回 id 或 id 的数组，认不出返回 null。写了的类型，AI 执行和回放时
//     页面上建的会按 id 记进账本：名字被产品改掉（不再以前缀开头）也能按 id 删掉，报告里的造数条数也算上它们。
//     按 id 删不看名字：created 只认「新建」接口（编辑、复制这类也返回 id 的不要认），写了 created 也要写 deleted。
//   me(page) → { userId, … }            可选：当前登录的人，兜底清扫按它认「本账号建的」
//   DELETE_ORDER = ["…"]                 可选：删除先后，先删引用别人的
//
// 在 AI 执行用例的 ego 脚本里（env 是 qa.py env 打印的 JSON）：
//   const data = await import("file://" + env.engine + "/executors/ego/data.mjs");
//   const d = await data.load(page, { runId: "20261130-08-xt", runDir: env.project + "/runs/20261130-08-xt", test: "t1",
//                                      prefix: env.data.prefix, user: env.user, adapter: env.data.adapter });
//   const x = await d.make("<类型>", { label: "主数据" });    // 名字自动是「<前缀> 20261130-08-xt 主数据」
//   d.name("界面上建的")                                       // 界面上要填的名字也用它，清理才认得出
//   …
//   const r = await d.teardown(["<类型>"]);                    // 删掉本次运行造的这几类数据，失败也要调
// 命令行：python3 ~/.claude/skills/qa-agent/scripts/data.py（setup / teardown / sweep / find / rm），它也是调这个文件。
//
// 记账：每次造、删都追加到 runs/<id>/data.json，report.py 据此在报告里写「测试数据」。
// 安全：只删名字以「<前缀> 」开头的数据，或者账本里按 id 记着的（这次运行里自己建的请求返回的 id）；兜底清扫只删自己造的（运行编号里的个人标识是自己的）、运行日期早于今天的。
// 测试账号是大家共用的，「本账号建的」分不出是谁，靠个人标识分。老格式没有标识的，要在本机 runs/*/data.json 的记账里出现过才算自己的。

const fs = await import("node:fs/promises");
const path = await import("node:path");
const { pathToFileURL } = await import("node:url");
const { randomUUID } = await import("node:crypto");
import { whoami, ensureLogin } from "./evidence.mjs";

// 「<前缀> 20261130-08-xt …」里的运行编号；不是这个格式返回 null
// 运行编号是 YYYYMMDD-NN-<个人标识>（老的没有标识，user 为 null）
export function runOf(name, prefix = "AI-QA") {
  const esc = prefix.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = new RegExp(`^${esc} (\\d{8})-(\\d{2,})(?:-([a-z0-9]+))?(?: |$)`).exec(String(name || ""));
  return m ? { runId: m[3] ? `${m[1]}-${m[2]}-${m[3]}` : `${m[1]}-${m[2]}`, day: m[1], user: m[3] || null } : null;
}

const today = () => {
  const d = new Date();
  return `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}${String(d.getDate()).padStart(2, "0")}`;
};

// adapter 可以是已经 import 的模块，也可以是文件路径
export async function load(page, { adapter, ...opts }) {
  const mod = typeof adapter === "string" ? await import(pathToFileURL(adapter).href) : adapter;
  if (!mod?.kinds) throw new Error(`造数接口 ${adapter} 没有导出 kinds()`);
  return open(page, { ...opts, adapter: mod });
}

export function open(page, { runId, runDir, test = null, prefix = "AI-QA", user = null, adapter } = {}) {
  if (!runId) throw new Error("open() 要传 runId");
  if (!adapter?.kinds) throw new Error("open() 要传 adapter（项目的造数接口模块）；用 load() 可以传路径");
  let me = null;
  const ledgerPath = runDir ? `${runDir}/data.json` : null;

  const whoami = async () => {
    if (!me) me = adapter.me ? await adapter.me(page) : {};
    return me;
  };

  // 记账：读出、追加、写回（同一次运行里 CLI 和 AI 脚本都会写）
  const record = async (entry) => {
    if (!ledgerPath) return;
    let led = { run: runId, items: [], sweeps: [] };
    try { led = JSON.parse(await fs.readFile(ledgerPath, "utf8")); } catch { /* 第一次写 */ }
    if (entry.sweep) led.sweeps.push({ ...entry.sweep, at: new Date().toISOString() });
    else {
      if (entry.id != null) entry = { ...entry, id: String(entry.id) }; // 项目 find() 返回数字 id 时也和 adopt 记的字符串对得上
      const i = led.items.findIndex((x) => x.kind === entry.kind && String(x.id) === String(entry.id));
      if (i >= 0) led.items[i] = { ...led.items[i], ...entry };
      else led.items.push({ test, created: new Date().toISOString(), ...entry });
    }
    await fs.writeFile(ledgerPath, JSON.stringify(led, null, 2));
  };

  const kinds = adapter.kinds({ page, whoami, randomUUID, prefix });
  const KINDS = Object.keys(kinds);
  const DELETE_ORDER = [...(adapter.DELETE_ORDER || []).filter((k) => KINDS.includes(k)), ...KINDS.filter((k) => !(adapter.DELETE_ORDER || []).includes(k))];

  const kindOf = (k) => {
    if (!kinds[k]) throw new Error(`不认识的数据类型 ${k}（项目的造数接口能造和删的：${KINDS.join("、")}）`);
    return kinds[k];
  };

  // 删一条：名字不是「<前缀> 」开头的一律不删
  const removeOne = async (kind, x) => {
    if (!String(x.name || "").startsWith(`${prefix} `)) return { kind, id: x.id, name: x.name, ok: false, error: `名字不是 ${prefix} 开头，不删` };
    try {
      await kindOf(kind).remove(x);
      await record({ kind, id: x.id, name: x.name, removed: new Date().toISOString(), error: null });
      return { kind, id: x.id, name: x.name, ok: true };
    } catch (e) {
      await record({ kind, id: x.id, name: x.name, error: e.message });
      return { kind, id: x.id, name: x.name, ok: false, error: e.message };
    }
  };

  const readLedger = async () => {
    try { return JSON.parse(await fs.readFile(ledgerPath, "utf8")); } catch { return { run: runId, items: [], sweeps: [] }; }
  };
  // 按账本里的 id 删（名字可能已经不是前缀开头）。删不掉就记失败：名字可能被改过，按名字查不到也不能说明已经没了。
  // 页面上删掉的靠 deleted() 认出来、记成已删，不会走到这里。
  const removeById = async (kind, x) => {
    try {
      await kindOf(kind).remove(x);
      await record({ kind, id: x.id, name: x.name, removed: new Date().toISOString(), removedBy: "按 id", error: null });
      return { kind, id: x.id, name: x.name, ok: true, byId: true };
    } catch (e) {
      await record({ kind, id: x.id, name: x.name, error: e.message });
      return { kind, id: x.id, name: x.name, ok: false, error: e.message };
    }
  };
  const parse = (v) => { if (typeof v !== "string") return v; try { return JSON.parse(v); } catch { return v; } };
  // 请求记录统一成 { url, method, status, req, res, mocked }：取证的 network.json 是 postData / body，录制的 net 是 body / res
  const norm = (e) => ("postData" in e
    ? { url: e.url, method: e.method, status: e.status, req: parse(e.postData), res: parse(e.body), mocked: e.mocked }
    : { url: e.url, method: e.method, status: e.status, req: parse(e.body), res: parse(e.res), mocked: e.mocked });

  const findExact = async (kind, prefix) => (await kindOf(kind).find(prefix)).filter((x) => String(x.name || "").startsWith(prefix));

  const d = {
    runId,
    name: (label = "") => `${prefix} ${runId}${label ? ` ${label}` : ""}`,
    whoami,
    async make(kind, o = {}) {
      const name = o.name || d.name(o.label || kind);
      if (!name.startsWith(`${prefix} ${runId}`)) throw new Error(`名字要以「${prefix} ${runId}」开头，清理才认得出：${name}`);
      const x = await kindOf(kind).make({ ...o, name });
      await record({ kind, id: x.id, name: x.name, by: o.by || "make", removed: null, error: null });
      return { kind, ...x };
    },
    find: (kind, keyword) => kindOf(kind).find(keyword),
    remove: removeOne,
    // 从请求记录里认出页面上建、删的数据（项目造数接口的 created / deleted），记进账本。返回 { kinds: 认出过的类型, added, removed }
    async adopt(entries = []) {
      const defs = Object.entries(kinds).filter(([, k]) => k.created || k.deleted);
      const out = { kinds: [], added: 0, removed: 0 };
      if (!defs.length || !ledgerPath) return out;
      const seenKinds = new Set();
      for (const raw of entries || []) {
        const r = norm(raw);
        if (r.mocked || !r.status || r.status >= 400) continue; // 假数据、失败的请求没建出东西
        for (const [k, def] of defs) {
          let made = null;
          let gone = null;
          try { made = def.created?.(r); } catch { /* 认不出 */ }
          try { gone = def.deleted?.(r); } catch { /* 认不出 */ }
          if (made == null && gone == null) continue;
          const led = await readLedger();
          for (const x of [].concat(made ?? [])) {
            if (x?.id == null) continue;
            seenKinds.add(k);
            if ((led.items || []).some((i) => i.kind === k && String(i.id) === String(x.id))) continue; // 造数接口建的，已经记过
            await record({ kind: k, id: String(x.id), name: x.name ?? null, by: "界面", removed: null, error: null });
            out.added++;
          }
          for (const id of [].concat(gone ?? [])) {
            if (id == null) continue;
            const it = (led.items || []).find((i) => i.kind === k && String(i.id) === String(id));
            if (it && !it.removed) { await record({ kind: k, id: it.id, name: it.name, removed: new Date().toISOString(), removedBy: "界面", error: null }); out.removed++; }
          }
        }
      }
      out.kinds = [...seenKinds];
      return out;
    },
    // 删掉本次运行造的数据：kinds 里的每一类，按名字前缀「<前缀> <runId> 」找（界面上建的也算），按引用先后删。
    // onlyTest（命令行给了 --test 时）：只删账本里记在这条用例名下的；按名字找到、账本里没有的认不出是哪条用例建的，
    // 不删，列进 skipped，留给最后不带 --test 的那次 teardown。同一次运行里几条用例先造好数据、再逐条清理时用。
    async teardown(list = KINDS, { onlyTest = false } = {}) {
      const want = DELETE_ORDER.filter((k) => list.includes(k));
      const results = [];
      const skipped = [];
      const scoped = onlyTest && test;
      const ledger0 = scoped ? await readLedger() : null;
      const whose = (k, id) => (ledger0?.items || []).find((i) => i.kind === k && String(i.id) === String(id))?.test;
      const mine = (k, x) => !scoped || whose(k, x.id) === test;
      for (const k of want) {
        let found = [];
        try { found = await findExact(k, `${prefix} ${runId}`); } catch (e) { results.push({ kind: k, ok: false, error: `查不到：${e.message}` }); continue; }
        for (const x of found) {
          if (mine(k, x)) results.push(await removeOne(k, x));
          else skipped.push({ kind: k, id: x.id, name: x.name, why: whose(k, x.id) ? `是用例 ${whose(k, x.id)} 的` : "账本里没有，认不出是哪条用例建的，最后不带 --test 的 teardown 会删" });
        }
      }
      // 账本里按 id 记着、还没删的（名字被改掉、不再以前缀开头的也在这里）；只管这条用例的（命令行没给 test 时管整次运行的）
      const led = await readLedger();
      for (const k of want) {
        for (const x of (led.items || []).filter((i) => i.kind === k && !i.removed && i.id != null && (!test || !i.test || i.test === test))) {
          if (results.some((r) => r.ok && r.kind === k && String(r.id) === String(x.id))) continue;
          results.push(await removeById(k, x));
        }
      }
      const left = [];
      for (const k of want) {
        try { left.push(...(await findExact(k, `${prefix} ${runId}`)).filter((x) => mine(k, x)).map((x) => ({ kind: k, id: x.id, name: x.name }))); } catch { /* 上面已记 */ }
      }
      await record({ sweep: { type: "teardown", kinds: want, ...(scoped ? { test } : {}), removed: results.filter((r) => r.ok).length, failed: results.filter((r) => !r.ok), left, ...(skipped.length ? { skipped } : {}) } });
      return { removed: results.filter((r) => r.ok), failed: results.filter((r) => !r.ok), left, ...(skipped.length ? { skipped } : {}) };
    },
    // 兜底清扫：自己造的（运行编号里的个人标识是 user）、运行日期早于今天（或早于 beforeDay）的测试数据。dryRun 只列不删
    async sweep({ kinds: list = KINDS, beforeDay = today(), dryRun = false } = {}) {
      const { userId } = await whoami();
      const out = { removed: [], failed: [], skipped: [], wouldRemove: [] };
      // 列表接口不返回建的人的：qa-agent 记账里出现过的才算本账号建的
      const ours = new Map(); // "kind:id" → 记着它的那份 data.json
      if (runDir) {
        const runs = path.dirname(runDir);
        for (const dir of await fs.readdir(runs).catch(() => [])) {
          const file = `${runs}/${dir}/data.json`;
          try {
            for (const it of JSON.parse(await fs.readFile(file, "utf8")).items || []) ours.set(`${it.kind}:${it.id}`, file);
          } catch { /* 这次运行没造数据 */ }
        }
      }
      // 删掉后回写到造它的那次运行的记账，那次的报告才不会报「没删掉」
      const markRemoved = async (k, id) => {
        const file = ours.get(`${k}:${id}`);
        if (!file || file === ledgerPath) return;
        try {
          const led = JSON.parse(await fs.readFile(file, "utf8"));
          for (const it of led.items || []) if (it.kind === k && it.id === id) { it.removed = new Date().toISOString(); it.error = null; it.removedBy = "sweep"; }
          await fs.writeFile(file, JSON.stringify(led, null, 2));
        } catch { /* 读写不了就算了，清扫自己的记账里有 */ }
      };
      for (const k of DELETE_ORDER.filter((x) => list.includes(x))) {
        let found = [];
        try { found = await findExact(k, `${prefix} `); } catch (e) { out.failed.push({ kind: k, error: `查不到：${e.message}` }); continue; }
        for (const x of found) {
          const run = runOf(x.name, prefix);
          if (!run) { out.skipped.push({ kind: k, id: x.id, name: x.name, why: "名字里没有运行编号，认不出是哪天的" }); continue; }
          if (run.day >= beforeDay) { out.skipped.push({ kind: k, id: x.id, name: x.name, why: "当天的，可能还在跑，不清" }); continue; }
          // 测试账号是大家共用的：运行编号里的个人标识是别人的，就是别人造的，不碰
          if (run.user && user && run.user !== user) { out.skipped.push({ kind: k, id: x.id, name: x.name, why: `是 ${run.user} 造的，不是自己的` }); continue; }
          if (!run.user && !ours.has(`${k}:${x.id}`)) { out.skipped.push({ kind: k, id: x.id, name: x.name, why: "老格式的运行编号（没有个人标识），本机的记账里也没有，认不出是谁造的" }); continue; }
          if (x.owner && userId && x.owner !== userId) { out.skipped.push({ kind: k, id: x.id, name: x.name, why: "不是这个账号建的" }); continue; }
          if (!x.owner && !run.user && !ours.has(`${k}:${x.id}`)) { out.skipped.push({ kind: k, id: x.id, name: x.name, why: "列表不返回建的人，qa-agent 的记账里也没有，认不出是谁建的" }); continue; }
          if (dryRun) { out.wouldRemove.push({ kind: k, id: x.id, name: x.name, owner: x.owner || "qa-agent 记账里有" }); continue; }
          const r = await removeOne(k, x);
          if (r.ok) await markRemoved(k, x.id);
          (r.ok ? out.removed : out.failed).push(r);
        }
      }
      if (!dryRun) await record({ sweep: { type: "sweep", beforeDay, removed: out.removed.length, failed: out.failed, skipped: out.skipped } });
      return out;
    },
  };
  return d;
}

// 命令行入口（scripts/data.py 生成作业交给 ego-browser 执行）
export async function cli(job, { taskSpace }) {
  const space = await taskSpace(`qa-agent data ${job.cmd} ${Date.now()}`, job.profileId ? { profileId: job.profileId } : undefined);
  try {
    const page = space.page("p1");
    await page.goto(job.base + (job.home || "/"), { timeout: 60000 });
    const who = job.project ? await ensureLogin(page, job.role, job) : await whoami(page, job.expectEmail, job.identity);
    if (!who.ok) return { ok: false, error: who.problem };
    const d = await load(page, { runId: job.runId, runDir: job.runDir, test: job.test, prefix: job.prefix, user: job.user, adapter: job.adapter });
    if (job.cmd === "setup") {
      const made = {};
      for (const s of job.items) {
        // with 里的值写前面某条的 as，就换成那条造出来的数据（列表里的也换）
        const ref = (v) => (Array.isArray(v) ? v.map(ref) : typeof v === "string" && made[v] ? made[v] : v);
        const refs = Object.fromEntries(Object.entries(s.with || {}).map(([k, v]) => [k, ref(v)]));
        made[s.as || `${s.make}${Object.keys(made).length + 1}`] = await d.make(s.make, { label: s.label || s.as, by: `setup ${job.test || ""}`.trim(), ...refs });
      }
      // 造出来的整份存下来（<用例编号>.setup.json）：web.py promote 生成录制时把写死的 id、名字换成 setup 引用
      await fs.writeFile(`${job.runDir}/${job.test || "setup"}.setup.json`, JSON.stringify(made, null, 2));
      return { ok: true, made };
    }
    if (job.cmd === "teardown") return { ok: true, ...(await d.teardown(job.kinds, { onlyTest: !!job.test })) };
    if (job.cmd === "sweep") return { ok: true, ...(await d.sweep({ kinds: job.kinds, beforeDay: job.beforeDay, dryRun: job.dryRun })) };
    if (job.cmd === "find") return { ok: true, found: await d.find(job.kind, job.keyword) };
    if (job.cmd === "rm") {
      const x = (await d.find(job.kind, job.name)).find((i) => i.name === job.name);
      if (!x) return { ok: false, error: `没找到名字是「${job.name}」的 ${job.kind}` };
      const r = await d.remove(job.kind, x);
      return { ok: r.ok, ...r };
    }
    return { ok: false, error: `不认识的命令 ${job.cmd}` };
  } catch (e) {
    return { ok: false, error: e.message };
  } finally {
    await space.finish({ keep: [] });
  }
}
