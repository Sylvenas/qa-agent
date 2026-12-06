// 本项目的造数接口：qa-agent 引擎的 data.mjs 按 config.yaml 的 data.adapter 加载这个文件。
// 每类数据要有 make（造）、find（按名字查，返回 [{ id, name, owner }]）、remove（删）。
// 可选 created(r) / deleted(r)：从一条请求（{ url, method, status, req, res }，JSON 已解析）认出「页面上建了 / 删了这类数据」，
// 返回 { id, name }（或数组）/ id（或数组），认不出返回 null。写了的，AI 执行和回放时页面上建的会按 id 记账、按 id 删，
// 名字被产品改掉（不再以前缀开头）也删得掉。按 id 删不看名字，所以 created 只认「新建」接口：编辑、复制、批量操作这类
// 也返回 id 的接口不要认（会把共用账号里别人的数据当成自己建的删掉）；写了 created 的类型也要写 deleted（页面上删掉的记成已删）。
// 如：created: (r) => r.method === "POST" && new URL(r.url).pathname === "/api/orders" && r.res?.id ? { id: String(r.res.id), name: r.req?.name } : null,
//     deleted: (r) => r.method === "DELETE" && new URL(r.url).pathname.match(/^\/api\/orders\/(\d+)$/)?.[1] ?? null
// 能造的类型和造它要的参数，同时写进 config.yaml 的 data.kinds（cases.py lint 读那份）。
// 调的接口用网页自己在用的，借 ego 里的登录态（page.fetch 会带上 cookie）。

// 可选：删除先后，先删引用别人的
export const DELETE_ORDER = [];

async function call(page, url, body, method = "POST") {
  const r = await page.fetch(url, method === "GET" ? { method } : {
    method, headers: { "content-type": "application/json" }, body: JSON.stringify(body ?? {}),
  });
  if (r.status >= 400) throw new Error(`${method} ${url} 失败：HTTP ${r.status} ${String(r.body).slice(0, 200)}`);
  try { return JSON.parse(r.body); } catch { throw new Error(`${method} ${url} 返回的不是 JSON：${String(r.body).slice(0, 200)}`); }
}

// 可选：当前登录的人，兜底清扫按它认「本账号建的」
export async function me(page) {
  return {};
}

// prefix 是 config.yaml 的 data.prefix；o.name 已经是「<prefix> <运行编号> <label>」
export function kinds({ page, whoami, randomUUID, prefix }) {
  return {
    // 例：数据只存在浏览器里（localStorage 等，ego 的 profile 会一直留着）也要能清，用 page.evaluate 读写：
    // todo: {
    //   async make(o) { … },
    //   async find(kw) { return page.evaluate((k) => JSON.parse(localStorage.getItem("todos") || "[]").filter((t) => t.title.includes(k)).map((t) => ({ id: t.id, name: t.title })), kw); },
    //   async remove(x) { await page.evaluate((id) => localStorage.setItem("todos", JSON.stringify(JSON.parse(localStorage.getItem("todos") || "[]").filter((t) => t.id !== id))), x.id); },
    // },
    // 例：调接口
    // order: {
    //   async make(o) { const r = await call(page, "/api/orders", { name: o.name, customer_id: o.customer.id }); return { id: String(r.id), name: r.name }; },
    //   async find(kw) { const r = await call(page, `/api/orders?q=${encodeURIComponent(kw)}`, null, "GET"); return r.items.map((x) => ({ id: String(x.id), name: x.name, owner: String(x.created_by) })); },
    //   async remove(x) { await call(page, `/api/orders/${x.id}`, null, "DELETE"); },
    // },
  };
}
