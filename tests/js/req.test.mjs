// 录制里「是不是这个请求」（executors/web/req.mjs）：promote 生成的 { method, path } 只认方法和完整路径都相同的请求。
import { test } from "node:test";
import assert from "node:assert/strict";
import { reqMatch, reqName, pathOf } from "../../executors/web/req.mjs";

const r = (method, url) => ({ method, url });
const ADD = r("POST", "https://h.example.com/api/groups/add/");
const LIST = r("POST", "https://h.example.com/api/groups/");
const USERS = r("GET", "https://h.example.com/api/groups/users/?group_id=1");

test("精确写法不认同前缀的别的接口", () => {
  const spec = { method: "POST", path: "/api/groups/" };
  assert.deepEqual([ADD, LIST, USERS].filter((x) => reqMatch(x, spec)), [LIST]);
});

test("片段写法照旧按包含认（老录制、「没发」检查用）", () => {
  assert.equal([ADD, LIST, USERS].filter((x) => reqMatch(x, "/api/groups/")).length, 3);
});

test("方法不同不算；大小写不论；不写方法只比路径", () => {
  assert.equal(reqMatch(USERS, { method: "POST", path: "/api/groups/users/" }), false);
  assert.equal(reqMatch(USERS, { method: "get", path: "/api/groups/users/" }), true);
  assert.equal(reqMatch(USERS, { path: "/api/groups/users/" }), true);
});

test("路径不含域名和 ? 后面", () => {
  assert.equal(pathOf("https://h.example.com/a/b/?x=1#y"), "/a/b/");
  assert.equal(reqMatch(r("GET", "/a/b?x=1"), { method: "GET", path: "/a/b" }), true);
});

test("写错的请求写法直接报错，不悄悄当成没对上", () => {
  assert.throws(() => reqMatch(ADD, { method: "POST" }), /method, path/);
  assert.equal(reqName({ method: "POST", path: "/x/" }), "POST /x/");
});
