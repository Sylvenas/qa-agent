// qa-agent 回放运行时：在 ego-browser 的 Node 进程里执行一条录制（replays/**/*.json）。
// 由 scripts/replay.py 生成的作业脚本 import，不单独运行。录制格式见引擎的 docs/replays.md。
//
// 原则：只按用户看得见的东西找元素（可见文字、label、placeholder、所在区域的文字），不写 UI 库的类名；
// 找不到或找到多个就停在这一步（miss），交给 AI 判断是页面改了还是录制错了，绝不猜。
// 宁可误报失败，也不误判通过：录制写错（没有定位方式、没有比较方式、范围锚点不在）一律报错。

import { settle as settlePage, networkTracker, whoami, ensureLogin } from "./evidence.mjs"; // AI 执行时取证也用这几个

const fs = await import("node:fs/promises");

// ---------- 浏览器端：定位与读取（函数会被序列化进页面执行，不能引用外部变量） ----------

function pageResolve(spec) {
  const norm = (s) => (s || "").replace(/\s+/g, " ").trim();
  const visible = (el) => {
    if (!el || !el.getClientRects().length) return false;
    for (let a = el; a && a !== document.body; a = a.parentElement) {
      const st = getComputedStyle(a);
      if (st.visibility === "hidden" || st.display === "none" || Number(st.opacity) === 0) return false;
    }
    return true;
  };
  const all = () => [...document.body.querySelectorAll("*")].filter((el) => !["SCRIPT", "STYLE", "NOSCRIPT"].includes(el.tagName));
  const deepest = (els) => els.filter((el) => !els.some((o) => o !== el && el.contains(o)));
  const byText = (text, exact = true) => deepest(all().filter((el) => {
    const t = norm(el.innerText);
    return visible(el) && (exact ? t === norm(text) : t.includes(norm(text)));
  }));
  const ROLE_SEL = {
    button: "button,[role=button]",
    link: "a,[role=link]",
    checkbox: "input[type=checkbox],[role=checkbox],label",
    option: "[role=option]",
    tab: "[role=tab]",
  };
  const DIALOG = "[role=dialog],[aria-modal=true]";
  const vpArea = innerWidth * innerHeight;
  // 从锚点往上找「第一个含有候选的祖先」当范围。锚点在弹窗里时不出弹窗；不在弹窗里时不爬到接近整屏的布局容器。
  let anchorMissing = false;
  const withinScope = (cands, within) => {
    if (!within) return cands;
    const anchors = byText(within, true);
    if (!anchors.length) { anchorMissing = true; return []; }
    const keep = new Set();
    for (const w of anchors) {
      const limit = w.closest(DIALOG);
      let a = w;
      for (let i = 0; i < 12 && a && a !== document.body; i++, a = a.parentElement) {
        if (!limit && i > 0) {
          const r = a.getBoundingClientRect();
          if (r.width * r.height > 0.9 * vpArea) break;
        }
        const inside = cands.filter((c) => a.contains(c) && c !== w);
        if (inside.length) { inside.forEach((c) => keep.add(c)); break; }
        if (a === limit) break;
      }
    }
    return cands.filter((c) => keep.has(c));
  };
  const onTop = (el) => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return true; // 屏幕外：交给 ego 滚动后再点
    const hit = document.elementFromPoint(x, y);
    return !!hit && (hit === el || el.contains(hit) || hit.contains(el));
  };
  const isBox = (el) => {
    const type = (el.getAttribute("type") || "").toLowerCase();
    return type === "checkbox" || type === "radio" || el.getAttribute("role") === "checkbox";
  };
  const fitsKind = (el, kind) => {
    if (kind === "checkbox") return isBox(el);
    if (kind === "combobox") return el.getAttribute("role") === "combobox";
    const type = (el.getAttribute("type") || "text").toLowerCase();
    return !isBox(el) && type !== "hidden" && el.getAttribute("role") !== "combobox" && !el.disabled && !el.readOnly;
  };
  // label 旁边的控件：往上爬，遇到包含别的 label 的容器、表单或弹窗边界就停，免得拿到别的字段的控件
  const controlsNear = (labelEl, kind) => {
    const pick = (root) => [...root.querySelectorAll("input,textarea,select,[contenteditable=true],[role=combobox]")]
      .filter((el) => fitsKind(el, kind) && (visible(el) || visible(el.parentElement)));
    const ownLabel = labelEl.closest("label");
    let a = labelEl;
    for (let i = 0; i < 6 && a && a !== document.body; i++, a = a.parentElement) {
      const otherLabels = [...a.querySelectorAll("label")].filter((l) => l !== ownLabel && !l.contains(labelEl));
      if (otherLabels.length) break;
      const found = pick(a);
      if (found.length) return found;
      if (a.matches("form," + DIALOG)) break;
    }
    return [];
  };

  let cands = [];
  let how = "";
  if (spec.css) {
    cands = [...document.querySelectorAll(spec.css)].filter(visible);
    how = `css ${spec.css}`;
  } else if (spec.input) {
    // 没有 label、placeholder 的输入框（比如一行里的分子、分母）：按类型取，必须配合 within 和 nth
    cands = [...document.querySelectorAll("input,textarea")].filter((el) => visible(el) && !el.disabled && (el.getAttribute("type") || "text").toLowerCase() === spec.input);
    how = `${spec.input} 输入框`;
  } else if (spec.placeholder) {
    cands = [...document.querySelectorAll("input,textarea")].filter((el) => visible(el) && norm(el.placeholder) === norm(spec.placeholder));
    how = `placeholder「${spec.placeholder}」`;
  } else if (spec.label) {
    const kind = spec.kind || "input";
    const direct = withinScope([...document.querySelectorAll("input,textarea,[role=combobox],[role=checkbox]")]
      .filter((el) => visible(el) && fitsKind(el, kind) && norm(el.getAttribute("aria-label")) === norm(spec.label)), spec.within);
    const labels = withinScope(byText(spec.label, true), spec.within);
    if (direct.length) cands = direct;
    else if (labels.length === 1) cands = controlsNear(labels[0], kind);
    else cands = labels; // 0 个或多个 label：按 label 本身报数量
    how = `label「${spec.label}」的 ${kind}`;
  } else if (spec.text !== undefined) {
    cands = byText(spec.text, spec.exact !== false);
    how = `文字「${spec.text}」`;
  } else {
    return { count: -1, how: "录制写错：没有 text / label / placeholder / input / css 任何一种定位方式" };
  }
  if (spec.role && ROLE_SEL[spec.role]) {
    cands = [...new Set(cands.map((c) => c.closest(ROLE_SEL[spec.role])).filter(Boolean))];
    how += ` 的 ${spec.role}`;
  }
  if (!spec.label) cands = withinScope(cands, spec.within);
  if (spec.within) how += `（在「${spec.within}」里）`;
  if (anchorMissing) return { count: 0, how, anchorMissing: true };
  if (!spec.anyLayer) cands = cands.filter(onTop); // 被弹窗遮住的不算
  if (spec.nth !== undefined) {
    cands = cands.length > spec.nth ? [cands[spec.nth]] : [];
    how += ` 第 ${spec.nth + 1} 个`;
  }
  document.querySelectorAll("[data-qa-replay]").forEach((el) => el.removeAttribute("data-qa-replay"));
  if (cands.length === 1) cands[0].setAttribute("data-qa-replay", "t");
  const el = cands[0];
  let checked;
  if (cands.length === 1) {
    if (typeof el.checked === "boolean") checked = el.checked;
    else if (el.hasAttribute("aria-checked")) checked = el.getAttribute("aria-checked") === "true";
    else if (el.querySelector?.("input[type=checkbox]")) checked = el.querySelector("input[type=checkbox]").checked;
  }
  return {
    count: cands.length,
    how,
    value: cands.length === 1 && "value" in el ? el.value : undefined,
    checked,
    text: cands.length === 1 ? norm(el.innerText).slice(0, 200) : undefined,
  };
}

function pageRowValues(spec) {
  // 找到 label 文字，向上找到第一个比 label 多出内容的容器；返回去掉 label 后剩下的文字
  const norm = (s) => (s || "").replace(/\s+/g, " ").trim();
  const visible = (el) => {
    if (!el || !el.getClientRects().length) return false;
    for (let a = el; a && a !== document.body; a = a.parentElement) {
      const st = getComputedStyle(a);
      if (st.visibility === "hidden" || st.display === "none" || Number(st.opacity) === 0) return false;
    }
    return true;
  };
  const els = [...document.body.querySelectorAll("*")].filter((el) => visible(el) && norm(el.innerText) === norm(spec.label));
  const labels = els.filter((el) => !els.some((o) => o !== el && el.contains(o)));
  return labels.map((l) => {
    let a = l.parentElement;
    while (a && norm(a.innerText) === norm(spec.label)) a = a.parentElement;
    const t = a ? norm(a.innerText) : "";
    return t.startsWith(norm(spec.label)) ? norm(t.slice(norm(spec.label).length)) : t;
  });
}

// ---------- Node 端 ----------

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export function getPath(obj, path) {
  if (!path) return obj;
  return path.split(".").reduce((o, k) => (o == null ? undefined : o[/^\d+$/.test(k) ? Number(k) : k]), obj);
}

function subsetMatch(item, subset) {
  return Object.entries(subset).every(([k, v]) =>
    v !== null && typeof v === "object" ? item && subsetMatch(item[k], v) : item && item[k] === v);
}

export function deepEqual(a, b, ignore = []) {
  const strip = (x) => {
    if (Array.isArray(x)) return x.map(strip);
    if (x && typeof x === "object") return Object.fromEntries(Object.entries(x).filter(([k]) => !ignore.includes(k)).sort(([p], [q]) => (p < q ? -1 : 1)).map(([k, v]) => [k, strip(v)]));
    return x;
  };
  return JSON.stringify(strip(a)) === JSON.stringify(strip(b));
}

class Miss extends Error {}
class CheckFail extends Error {}
class RecordingError extends Error {}

// 快照：同一条录制在一次运行里只取一次（重跑、--verify 第二轮都复用第一次的），避免把改了一半的数据当成原始数据
export async function loadSnapshots(job, fetchJson) {
  const snaps = {};
  for (const s of job.rec.snapshots || []) {
    const file = `${job.runDir}/baseline-${job.recKey}-${s.name}.json`;
    try {
      snaps[s.name] = JSON.parse(await fs.readFile(file, "utf-8"));
    } catch {
      if (!fetchJson) throw new Error(`没有快照文件 ${file}，无法还原`);
      snaps[s.name] = await fetchJson(s);
      await fs.writeFile(file, JSON.stringify(snaps[s.name], null, 2));
    }
  }
  return snaps;
}

export function makeApi(page) {
  return async (req) => {
    const r = await page.fetch(req.url, {
      method: req.method || "POST",
      headers: { "content-type": "application/json" },
      body: req.method === "GET" ? undefined : JSON.stringify(req.body ?? {}),
    });
    try {
      return JSON.parse(r.body);
    } catch {
      throw new Error(`接口 ${req.url} 返回的不是 JSON（状态 ${r.status}），可能掉登录了`);
    }
  };
}

export async function doRestore(job, page, snaps, out) {
  const fetchJson = makeApi(page);
  for (const c of job.rec.cleanup || []) {
    if (!c.restore) continue;
    const t0 = Date.now();
    const what = `restore ${c.restore.snapshot}`;
    try {
      const req = job.rec.snapshots.find((s) => s.name === c.restore.snapshot);
      const want = getPath(snaps[c.restore.snapshot], c.restore.path);
      if (want === undefined) throw new Error(`快照里没有 ${c.restore.path}`);
      const now = getPath(await fetchJson(req), c.restore.path);
      if (deepEqual(now, want, c.restore.ignore || [])) {
        out.cleanup.push({ what, result: "unchanged", ms: Date.now() - t0 });
        continue;
      }
      await fetchJson({ method: "POST", url: c.restore.url, body: want });
      const after = getPath(await fetchJson(req), c.restore.path);
      const ok = deepEqual(after, want, c.restore.ignore || []);
      out.cleanup.push({ what, result: ok ? "restored" : "FAILED 写回后仍和快照不一致", ms: Date.now() - t0 });
    } catch (e) {
      out.cleanup.push({ what, result: `FAILED ${e.message}`, ms: Date.now() - t0 });
    }
  }
}

// 只做还原：回放进程超时或被杀、没来得及清理时，由 replay.py 单独调用
export async function restoreOnly(job, api) {
  const out = { cleanup: [] };
  let space;
  try {
    // 被强制结束的那次运行没来得及关自己的 TaskSpace，先关掉
    for (const s of await api.listTaskSpaces()) {
      if (s.ownership === "agent" && s.name.startsWith(`qa-agent replay ${job.testId} `)) {
        try { await (await api.taskSpace(s.id)).finish({ keep: [] }); out.cleanup.push({ what: `close task space ${s.id}`, result: "done" }); } catch {}
      }
    }
    space = await api.taskSpace(`qa-agent restore ${job.recKey} ${Date.now()}`, job.profileId ? { profileId: job.profileId } : undefined);
    const page = space.page("p1");
    await page.goto(job.base + job.rec.url, { timeout: 60000 });
    const snaps = await loadSnapshots(job, null);
    await doRestore(job, page, snaps, out);
  } catch (e) {
    out.cleanup.push({ what: "restore", result: `FAILED ${e.message}` });
  } finally {
    if (space) { try { await space.finish({ keep: [] }); } catch {} }
  }
  return out;
}

export async function runCase(job, api) {
  const { rec, runDir, base, profileId, testId } = job;
  const out = { test: testId, steps: [], cleanup: [], started: new Date().toISOString() };
  const shotPath = (name) => `${runDir}/${testId}-${name}.png`;
  let snapshots = {};
  let space;
  let page;
  let fetchJson;
  let tracker; // 这一步的 XHR / fetch；settle 等它们都返回

  const settle = (maxMs = 6000) => settlePage(page, maxMs, tracker);

  const locate = async (spec) => {
    const r = await page.evaluate(pageResolve, spec);
    if (r.count === -1) throw new RecordingError(r.how);
    return r;
  };

  const resolve = async (spec, what) => {
    let r;
    for (let i = 0; i < 12; i++) { // 最多等 3 秒让目标出现
      r = await locate(spec);
      if (r.count === 1) return r;
      await sleep(250);
    }
    throw new Miss(`${what}：${r.how} 找到 ${r.count} 个（要恰好 1 个）${r.anchorMissing ? "；范围锚点不在页面上" : ""}`);
  };

  const snapValue = (ref) => {
    const [name, path] = ref.split(":");
    if (!(name in snapshots)) throw new RecordingError(`没有名为 ${name} 的快照`);
    const v = getPath(snapshots[name], path);
    if (v === undefined) throw new RecordingError(`快照 ${name} 里没有 ${path}（录制写错了路径？）`);
    return v;
  };

  const expected = (arg, key = "value") => {
    let v = arg.value_snapshot !== undefined ? snapValue(arg.value_snapshot) : arg.equals_snapshot !== undefined ? snapValue(arg.equals_snapshot) : arg[key];
    if (v === undefined) throw new RecordingError(`没写期望值（${key} 或 *_snapshot）`);
    if (arg.negate) v = !v;
    if (arg.map) v = arg.map[String(v)] ?? v;
    if (arg.format) v = arg.format.replace("{}", String(v));
    return v;
  };

  // 只记 XHR / fetch 请求；每步开始前清空，结束后取这一步的
  const drainNetwork = () => tracker.reset();
  const captureNetwork = () => tracker.capture();

  const act = async (a) => {
    const [verb] = Object.keys(a);
    const arg = a[verb];
    if (verb === "click") {
      await resolve(arg, "点击");
      await page.click('[data-qa-replay="t"]', { label: `click ${arg.text || arg.label || arg.placeholder || "target"}`.slice(0, 40) });
    } else if (verb === "fill") {
      const value = String(expected(arg));
      await resolve(arg.target, "输入");
      await page.fill('[data-qa-replay="t"]', value);
      const back = await locate(arg.target);
      if (String(back.value) !== value) {
        await page.fill('[data-qa-replay="t"]', value); // 输入框重渲染会丢字：重试一次
        const again = await locate(arg.target);
        if (String(again.value) !== value) throw new CheckFail(`输入后回读是「${again.value}」，不是「${value}」`);
      }
    } else if (verb === "check") {
      const want = Boolean(expected(arg));
      const r = await resolve({ ...arg.target, kind: "checkbox" }, "勾选");
      if (r.checked === undefined) throw new Miss(`读不出 ${r.how} 的勾选状态`);
      if (r.checked !== want) {
        await resolve({ text: arg.target.label, exact: true, within: arg.target.within }, "勾选"); // 点 label 文字本身，比点隐藏的 input 稳
        await page.click('[data-qa-replay="t"]', { label: "toggle checkbox" });
        await settle(2000);
        const after = await resolve({ ...arg.target, kind: "checkbox" }, "勾选");
        if (after.checked !== want) throw new CheckFail(`勾选后状态是 ${after.checked}，不是 ${want}`);
      }
    } else if (verb === "pick") {
      await resolve(arg.target, "下拉");
      await page.click('[data-qa-replay="t"]', { label: "open dropdown" });
      await sleep(300);
      await resolve({ text: arg.option, exact: true }, "下拉选项");
      await page.click('[data-qa-replay="t"]', { label: `pick ${arg.option}`.slice(0, 40) });
    } else if (verb === "press") {
      await page.keyboard.press(arg);
    } else if (verb === "reload") {
      await page.reload({ timeout: 60000 });
    } else if (verb === "goto") {
      await page.goto(base + arg, { timeout: 60000 });
    } else if (verb === "wait") {
      const spec = arg.text !== undefined ? { text: arg.text, exact: arg.exact !== false, within: arg.within } : { ...arg };
      if (arg.gone) spec.anyLayer = true; // 等消失时，被盖住的也算还在
      const t0 = Date.now();
      for (;;) {
        const r = await locate(spec);
        if (arg.gone ? r.count === 0 && !r.anchorMissing : r.count >= 1) break;
        if (Date.now() - t0 > (arg.timeout || 8000)) throw new Miss(`等待${arg.gone ? "消失" : "出现"}超时：${r.how}`);
        await sleep(250);
      }
    } else if (verb === "sleep") {
      await sleep(arg);
    } else {
      throw new RecordingError(`不认识的动作：${verb}`);
    }
    await settle();
  };

  const compare = (actual, arg, what) => {
    const expect = (cond, msg) => { if (!cond) throw new CheckFail(msg); };
    const show = (v) => JSON.stringify(v)?.slice(0, 300);
    const keys = ["equals", "equals_snapshot", "not_equals_snapshot", "has", "lacks"].filter((k) => k in arg);
    if (!keys.length) throw new RecordingError(`${what} 没写比较方式（equals / equals_snapshot / not_equals_snapshot / has / lacks）`);
    if ("equals" in arg) expect(deepEqual(actual, arg.equals), `${what} 应为 ${show(arg.equals)}，实际 ${show(actual)}`);
    if ("equals_snapshot" in arg) {
      const want = snapValue(arg.equals_snapshot);
      expect(deepEqual(actual, want, arg.ignore || []), `${what} 应等于快照 ${arg.equals_snapshot}：${show(want)}，实际 ${show(actual)}`);
    }
    if ("not_equals_snapshot" in arg) expect(!deepEqual(actual, snapValue(arg.not_equals_snapshot), arg.ignore || []), `${what} 不应等于快照 ${arg.not_equals_snapshot}`);
    if ("has" in arg) expect(Array.isArray(actual) && actual.some((x) => subsetMatch(x, arg.has)), `${what} 应包含 ${show(arg.has)}`);
    if ("lacks" in arg) expect(Array.isArray(actual) && !actual.some((x) => subsetMatch(x, arg.lacks)), `${what} 不应包含 ${show(arg.lacks)}`);
  };

  const check = async (c, net) => {
    const [kind] = Object.keys(c);
    const arg = c[kind];
    const expect = (cond, msg) => { if (!cond) throw new CheckFail(msg); };
    if (kind === "visible" || kind === "gone") {
      const spec = typeof arg === "string" ? { text: arg } : arg;
      const r = await locate({ exact: true, ...spec, anyLayer: kind === "gone" });
      if (r.anchorMissing) throw new Miss(`范围锚点「${spec.within}」不在页面上，无法判断 ${r.how}`);
      if (kind === "visible") expect(r.count >= 1, `应该看到 ${r.how}，没看到`);
      else expect(r.count === 0, `${r.how} 应该不在了，还看得到 ${r.count} 个`);
    } else if (kind === "row") {
      const want = String(expected(arg));
      if (!want) throw new RecordingError(`「${arg.label}」的期望值是空的`);
      const vals = await page.evaluate(pageRowValues, arg);
      expect(vals.length === 1, `「${arg.label}」在页面上出现 ${vals.length} 次，要恰好 1 次（有没关的弹窗？）`);
      const ok = arg.contains ? vals[0].includes(want) : vals[0] === want;
      expect(ok, `「${arg.label}」的值应${arg.contains ? "包含" : "是"}「${want}」，实际「${vals[0].slice(0, 200)}」`);
    } else if (kind === "value") {
      const want = String(expected(arg, "equals"));
      const r = await resolve(arg.target, "读值");
      expect(String(r.value) === want, `${r.how} 的值应为「${want}」，实际「${r.value}」`);
    } else if (kind === "checked") {
      const want = Boolean(expected(arg, "equals"));
      const r = await resolve({ ...arg.target, kind: "checkbox" }, "读勾选");
      if (r.checked === undefined) throw new Miss(`读不出 ${r.how} 的勾选状态`);
      expect(r.checked === want, `${r.how} 勾选应为 ${want}，实际 ${r.checked}`);
    } else if (kind === "request" || kind === "no_request") {
      const hits = net.filter((n) => n.url.includes(arg.url));
      if (kind === "no_request") return expect(hits.length === 0, `不应发出 ${arg.url}，实际发了 ${hits.length} 次`);
      expect(hits.length >= 1, `应发出 ${arg.url}，没发`);
      const last = hits[hits.length - 1];
      if (!arg.any_status) {
        expect(last.status === 200, `${arg.url} 返回状态 ${last.status}`);
        let resp = null;
        try { resp = JSON.parse(last.body || "null"); } catch {}
        if (resp && typeof resp === "object" && "code" in resp) expect(resp.code === 0, `${arg.url} 返回业务错误 code ${resp.code}：${resp.message || ""}`);
      }
      let body = null;
      try { body = JSON.parse(last.postData || "null"); } catch { throw new CheckFail(`${arg.url} 的请求体不是 JSON`); }
      compare(getPath(body, arg.path), arg, `请求 ${arg.url} 的 ${arg.path}`);
    } else if (kind === "api") {
      const snapReq = rec.snapshots.find((s) => s.name === arg.snapshot);
      if (!snapReq) throw new RecordingError(`没有名为 ${arg.snapshot} 的快照接口`);
      compare(getPath(await fetchJson(snapReq), arg.path), arg, `接口 ${arg.snapshot} 的 ${arg.path}`);
    } else {
      throw new RecordingError(`不认识的检查：${kind}`);
    }
  };

  try {
    space = await api.taskSpace(`qa-agent replay ${testId} ${Date.now()}`, profileId ? { profileId } : undefined);
    page = space.page("p1");
    tracker = networkTracker(page);
    fetchJson = makeApi(page);
    out.taskSpaceId = space.spaceId;
    await page.goto(base + rec.url, { timeout: 60000 });
    await settle(10000);
    // 没登录、登错人时按 config.yaml 的 login 自动登录或切换（要账号表里有密码）；还不行才判 env
    const who = job.project ? await ensureLogin(page, job.role, job) : await whoami(page, job.expectEmail, job.identity);
    if (who.ok && who.switched) await settle(10000);
    if (!who.ok) {
      out.verdict = "env";
      out.detail = who.problem;
      return out;
    }
    out.identity = who.skipped ? "不用登录" : who.guest ? "未登录（访客）" : `${who.name ?? ""} / ${who.org ?? ""}`;
    if (who.switched) out.login = who.switched;
    snapshots = await loadSnapshots(job, fetchJson);
    for (const c of rec.cleanup || []) {
      if (c.restore && getPath(snapshots[c.restore.snapshot], c.restore.path) === undefined) {
        out.verdict = "env";
        out.detail = `快照 ${c.restore.snapshot} 里没有 ${c.restore.path}，无法保证测完能还原，不跑`;
        snapshots = {};
        return out;
      }
    }
    await page.cdp("Network.enable", {});
    for (const step of rec.steps) {
      const t0 = Date.now();
      const res = { id: step.id, do: step.do, verdict: "pass" };
      try {
        await drainNetwork();
        for (const a of step.actions || []) await act(a);
        if ((step.checks || []).some((c) => "no_request" in c)) await sleep(1000); // 防抖的请求晚一点才发
        const net = await captureNetwork();
        if (net.length) await fs.writeFile(`${runDir}/${testId}-${step.id}.network.json`, JSON.stringify(net, null, 2));
        await page.screenshot({ path: shotPath(step.id) });
        res.evidence = [`${testId}-${step.id}.png`].concat(net.length ? [`${testId}-${step.id}.network.json`] : []);
        for (const c of step.checks || []) await check(c, net);
      } catch (e) {
        res.verdict = e instanceof Miss ? "miss" : e instanceof CheckFail ? "fail" : "error";
        res.detail = (e instanceof RecordingError ? "录制写错：" : "") + e.message;
        try { await page.screenshot({ path: shotPath(`${step.id}-failed`) }); res.evidence = (res.evidence || []).concat([`${testId}-${step.id}-failed.png`]); } catch {}
      }
      res.ms = Date.now() - t0;
      out.steps.push(res);
      if (res.verdict !== "pass") break;
    }
    const bad = out.steps.find((s) => s.verdict !== "pass");
    out.verdict = bad ? bad.verdict : "pass";
    if (bad) {
      out.detail = `${bad.id}：${bad.detail}`;
      out.unverified = rec.steps.length - out.steps.length; // 失败那步之后没跑的步数
    }
  } catch (e) {
    out.verdict = "error";
    out.detail = e.message;
  } finally {
    if (page && Object.keys(snapshots).length) await doRestore(job, page, snapshots, out);
    if (space) { try { await space.finish({ keep: [] }); } catch {} }
    out.finished = new Date().toISOString();
  }
  return out;
}
