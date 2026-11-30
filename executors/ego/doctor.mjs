// qa-agent 自检：用 ego 打开每个角色的 profile，按项目的 identity 核对登录的是不是对的人。由 scripts/doctor.py --login 调用。
import { whoami } from "./evidence.mjs";

export async function cli(job, { taskSpace, profiles }) {
  const all = await profiles();
  const out = { roles: [] };
  for (const r of job.roles) {
    const prof = all.find((p) => p.name === r.profile);
    if (!prof) {
      out.roles.push({ ...r, ok: false, problem: `ego 里没有名为「${r.profile}」的 profile：先在 ego 里建好（建 profile 只能手动）` });
      continue;
    }
    let space;
    try {
      space = await taskSpace(`qa-agent doctor ${r.role} ${Date.now()}`, { profileId: prof.id });
      const page = space.page("p1");
      await page.goto(job.base + (job.home || "/"), { timeout: 60000 });
      const who = await whoami(page, r.email || null, job.identity);
      const desc = who.skipped ? null : `${who.name ?? ""} / ${who.email ?? ""} / ${who.org ?? ""}`;
      if (r.guest) {
        // 访客角色要保持未登录：whoami 说已登录反而不对
        const loggedIn = who.ok && !who.skipped;
        out.roles.push({ ...r, ok: !loggedIn, problem: loggedIn ? `这个角色应保持未登录，现在登录着 ${who.email}：在这个 profile 里退出登录` : null, who: null });
      } else {
        out.roles.push({ ...r, ok: who.ok, problem: who.problem, who: desc });
      }
    } catch (e) {
      out.roles.push({ ...r, ok: false, problem: e.message });
    } finally {
      if (space) await space.finish({ keep: [] }).catch(() => {});
    }
  }
  return out;
}
