// data.mjs 的账本：界面上建的按 id 记、按 id 删、只删这条用例的、删不掉不能记成已删。不用浏览器，造数接口是假的。
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { open } from "../../executors/web/data.mjs";

const RUN = "20261206-01-rt";
const P = "AI-QA";

// 假的造数接口：内存里一张表；find 按名字包含；remove 可以设成失败
function fakeAdapter(opts = {}) {
  const store = new Map();
  let next = 7;
  const adapter = {
    kinds: () => ({
      item: {
        make: async (o) => { const x = { id: next++, name: o.name }; store.set(x.id, x); return x; },
        find: async (kw) => [...store.values()].filter((x) => x.name.includes(kw)),
        remove: async (x) => { if (opts.failRemove) throw new Error("删不掉"); if (!store.delete(Number(x.id))) throw new Error("not found"); },
        created: (r) => (r.url.endsWith("/item/create") ? { id: r.res.data.id, name: r.res.data.name } : null),
        deleted: (r) => (r.url.endsWith("/item/delete") ? r.req.id : null),
      },
    }),
  };
  return { adapter, store, add: (name) => { const x = { id: next++, name }; store.set(x.id, x); return x; } };
}

const tmp = async () => fs.mkdtemp(path.join(os.tmpdir(), "qa-agent-rt-data-"));
const ledger = async (dir) => JSON.parse(await fs.readFile(path.join(dir, "data.json"), "utf8"));
const net = (url, req, res, extra = {}) => ({ url, method: "POST", status: 200, body: req, res, ...extra });

test("make 记的数字 id 和 adopt 认出的同一条只记一次", async () => {
  const dir = await tmp();
  const f = fakeAdapter();
  const d = open(null, { runId: RUN, runDir: dir, prefix: P, adapter: f.adapter });
  const x = await d.make("item", { label: "A" });
  await d.adopt([net("http://h/item/create", { name: x.name }, { code: 0, data: { id: x.id, name: x.name } })]);
  const items = (await ledger(dir)).items;
  assert.equal(items.length, 1);
  assert.equal(items[0].id, String(x.id));
});

test("界面上建的、名字被改掉的，teardown 按 id 删", async () => {
  const dir = await tmp();
  const f = fakeAdapter();
  const d = open(null, { runId: RUN, runDir: dir, test: "t1", prefix: P, adapter: f.adapter });
  const x = f.add(`${P} ${RUN} 界面上建的`);
  const seen = await d.adopt([net("http://h/item/create", { name: x.name }, { code: 0, data: { id: x.id, name: x.name } })]);
  assert.deepEqual(seen.kinds, ["item"]);
  x.name = "产品把名字改了"; // 不再以前缀开头，按名字找不到
  const r = await d.teardown(["item"]);
  assert.equal(r.removed.length, 1);
  assert.equal(r.removed[0].byId, true);
  assert.equal(f.store.size, 0);
});

test("按 id 删不掉的记失败，不记成已删", async () => {
  const dir = await tmp();
  const f = fakeAdapter({ failRemove: true });
  const d = open(null, { runId: RUN, runDir: dir, prefix: P, adapter: f.adapter });
  const x = f.add("改过名的");
  await d.adopt([net("http://h/item/create", {}, { code: 0, data: { id: x.id, name: x.name } })]);
  const r = await d.teardown(["item"]);
  assert.equal(r.failed.length, 1);
  assert.equal((await ledger(dir)).items[0].removed, null);
});

test("页面上删掉的记成已删，teardown 不再删", async () => {
  const dir = await tmp();
  const f = fakeAdapter();
  const d = open(null, { runId: RUN, runDir: dir, prefix: P, adapter: f.adapter });
  const x = await d.make("item", { label: "B" });
  f.store.delete(x.id); // 页面上删掉了
  await d.adopt([net("http://h/item/delete", { id: x.id }, { code: 0 })]);
  const r = await d.teardown(["item"]);
  assert.equal(r.failed.length, 0, JSON.stringify(r.failed));
  assert.ok((await ledger(dir)).items[0].removed);
});

test("teardown onlyTest 只删这条用例名下的", async () => {
  const dir = await tmp();
  const f = fakeAdapter();
  const d1 = open(null, { runId: RUN, runDir: dir, test: "t1", prefix: P, adapter: f.adapter });
  const d2 = open(null, { runId: RUN, runDir: dir, test: "t2", prefix: P, adapter: f.adapter });
  await d1.make("item", { label: "t1 的" });
  await d2.make("item", { label: "t2 的" });
  const r = await d1.teardown(["item"], { onlyTest: true });
  assert.equal(r.removed.length, 1);
  assert.equal(r.skipped.length, 1);
  assert.match(r.skipped[0].why, /t2/);
  assert.equal(f.store.size, 1);
});

test("假数据、失败的请求不记；认不出、返回 0 的不崩", async () => {
  const dir = await tmp();
  const f = fakeAdapter();
  f.adapter.kinds = ((orig) => (...a) => { const k = orig(...a); k.item.deleted = (r) => (r.url.endsWith("/zero") ? 0 : null); return k; })(f.adapter.kinds);
  const d = open(null, { runId: RUN, runDir: dir, prefix: P, adapter: f.adapter });
  const out = await d.adopt([
    net("http://h/item/create", {}, { code: 0, data: { id: 1, name: "x" } }, { mocked: "规则 1" }),
    net("http://h/item/create", {}, { code: 1 }, { status: 500 }),
    net("http://h/zero", {}, {}),
    net("http://h/other", {}, {}),
  ]);
  assert.equal(out.added, 0);
});

test("取证的 network.json 格式（postData / body 是字符串）也认", async () => {
  const dir = await tmp();
  const f = fakeAdapter();
  const d = open(null, { runId: RUN, runDir: dir, prefix: P, adapter: f.adapter });
  const out = await d.adopt([{ url: "http://h/item/create", method: "POST", status: 200, postData: "{\"name\":\"n\"}", body: "{\"code\":0,\"data\":{\"id\":42,\"name\":\"n\"}}" }]);
  assert.equal(out.added, 1);
  assert.equal((await ledger(dir)).items[0].id, "42");
});
