// qa-agent 自检：核对每个角色的登录态（.auth/<角色>.json），没登录、登错人的按 config.yaml 的 login 重新登录并存回。
// 由 scripts/web.py auth、doctor.py --login 调用（经 job.mjs）。job：{ roles: [角色 key], base, project, engine, python, identity, login }
import { ensureState } from "./host.mjs";

export async function check(job) {
  const out = { roles: [] };
  for (const role of job.roles || []) {
    try {
      const r = await ensureState(job, role, job.base);
      const w = r.who;
      out.roles.push({ role, ok: r.ok, guest: r.guest, skipped: r.skipped, problem: r.problem, switched: r.switched,
        who: w ? `${w.name ?? ""} / ${w.email ?? ""} / ${w.org ?? ""}` : null });
    } catch (e) {
      out.roles.push({ role, ok: false, problem: e.message });
    }
  }
  return out;
}

// 手动登录一次：开一个有界面的浏览器，人在里面登录这个角色的账号（账号表里不想写密码的，如个人账号），
// 核对是这个人后把登录态存进 .auth/<角色>.json。job：{ role, base, home, waitMs（默认 5 分钟） }
export async function manual(job) {
  const { chromium } = await import("playwright");
  const { account, statePath, contextOptions } = await import("./host.mjs");
  const fs = await import("node:fs");
  const acc = account(job, job.role);
  if (acc.guest) return { ok: false, problem: "访客角色不用登录" };
  const file = statePath(job, job.role);
  const browser = await chromium.launch({ headless: false });
  try {
    const context = await browser.newContext(contextOptions({ origin: job.base, device: null, state: fs.existsSync(file) ? file : null }));
    const page = await context.newPage();
    await page.goto(job.base + (job.home || "/"));
    const q = job.identity.request;
    const getPath = (o, p) => String(p || "").split(".").filter(Boolean).reduce((x, k) => (x == null ? undefined : x[k]), o);
    for (const t0 = Date.now(); Date.now() - t0 < (job.waitMs || 300000);) {
      try {
        const r = await (q.method || "POST").toUpperCase() === "GET" ? await context.request.get(job.base + q.url) : await context.request.post(job.base + q.url, { data: q.body ?? {} });
        const j = await r.json();
        const okRule = job.identity.ok || {};
        const email = getPath(j, job.identity.email);
        if ((!okRule.path || getPath(j, okRule.path) === okRule.equals) && email) {
          if (acc.email && String(email).toLowerCase() !== acc.email.toLowerCase()) {
            await page.evaluate((m) => alert(m), `登录的是 ${email}，这个角色应是 ${acc.email}：请退出后用对的账号登录`).catch(() => {});
          } else {
            fs.writeFileSync(file, JSON.stringify(await context.storageState(), null, 2), { mode: 0o600 });
            return { ok: true, role: job.role, who: `${getPath(j, job.identity.name) ?? ""} / ${email}` };
          }
        }
      } catch { /* 还没登录、页面在跳转 */ }
      await new Promise((r) => setTimeout(r, 2000));
    }
    return { ok: false, problem: "等了 5 分钟还没登录成功" };
  } finally {
    await browser.close().catch(() => {});
  }
}
