// 回归测试项目的造数接口：本地站点的 item（见 tests/fixtures/site/server.mjs）
export function kinds({ page }) {
  const call = async (url, body) => {
    const r = await page.fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    const j = JSON.parse(r.body);
    if (j.code !== 0) throw new Error(`${url} 失败：${r.body}`);
    return j.data;
  };
  return {
    item: {
      make: (o) => call("/api/item/create", { name: o.name }),
      find: (kw) => call("/api/item/list", { keyword: kw }),
      remove: (x) => call("/api/item/delete", { id: x.id }),
      created: (r) => (r.url.includes("/api/item/create") && r.res?.code === 0 ? { id: r.res.data.id, name: r.res.data.name } : null),
      deleted: (r) => (r.url.includes("/api/item/delete") && r.res?.code === 0 ? r.req?.id : null),
    },
  };
}
