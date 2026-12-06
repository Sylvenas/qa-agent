// 回归测试用的本地站点：一张列表页（新建弹窗、删除）、一张详情页、一张取证用的表单页，和它们的假接口。
// node server.mjs → 打印「PORT <端口>」；import 时用 start() 拿到 { port, close, state }。数据只在内存里。
import http from "node:http";
import { pathToFileURL } from "node:url";

const PAGE = (title, body, script = "") => `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title>
<style>body{font:14px sans-serif;margin:0}main{padding:16px}[hidden]{display:none!important}
.wrap{position:fixed;inset:0;background:rgba(0,0,0,.2)}.dlg{position:relative;margin:60px auto;width:360px;background:#fff;padding:16px}
.toasts{position:fixed;top:8px;right:8px}.toast{background:#333;color:#fff;padding:6px 10px;margin:4px}
.err{color:#c00;min-height:18px}</style></head><body>${body}<script>${script}</script></body></html>`;

const DEMO = PAGE("Items", `
<main><h1>Items</h1><button id="new">New</button><ul id="list"></ul></main>
<div class="toasts" id="toasts"></div>
<div class="wrap" id="wrap" hidden><div class="dlg" role="dialog" aria-labelledby="dt"><h2 id="dt">New Item</h2>
  <label for="nm">Name</label><input id="nm" aria-describedby="err"><div class="err" id="err"></div>
  <button id="save">Save</button> <button id="cancel">Cancel</button></div></div>`, `
const post = (u, b) => fetch(u, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(b) }).then((r) => r.json());
const toast = (t) => { const d = document.createElement("div"); d.className = "toast"; d.textContent = t; toasts.appendChild(d); setTimeout(() => d.remove(), 4000); };
async function load() {
  const r = await post("/api/item/list", { keyword: "" });
  list.innerHTML = "";
  for (const x of r.data) {
    const li = document.createElement("li"); li.textContent = x.name + " ";
    const b = document.createElement("button"); b.textContent = "Delete"; b.setAttribute("aria-label", "Delete " + x.name);
    b.onclick = async () => { await post("/api/item/delete", { id: x.id }); toast("Item deleted"); load(); };
    li.appendChild(b); list.appendChild(li);
  }
}
document.getElementById("new").onclick = () => { wrap.hidden = false; nm.value = ""; err.textContent = ""; nm.removeAttribute("aria-invalid"); };
cancel.onclick = () => { wrap.hidden = true; };
// 不防连点：连点两次「Save」会建两条（给「已知 bug」的录制用）
save.onclick = async () => {
  if (!nm.value.trim()) { err.textContent = "Please enter name"; nm.setAttribute("aria-invalid", "true"); return; }
  const r = await post("/api/item/create", { name: nm.value });
  if (r.code !== 0) { err.textContent = r.message; nm.setAttribute("aria-invalid", "true"); return; }
  wrap.hidden = true; toast("Item created"); load();
};
load();`);

const DETAIL = PAGE("Item", `<main><h1 id="h">…</h1></main>`, `
const id = location.pathname.split("/").pop();
fetch("/api/item/get", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ id }) })
  .then((r) => r.json()).then((r) => { h.textContent = r.code === 0 ? r.data.name : "Not found"; });`);

// 取证用：弹窗里一个有 label 的名字、一组单选、一个没有 label 的金额框（后面跟「%」），报错在框下面（role=alert，同 UI 库的写法）；
// 「Notify」在右上角弹一条提示条（固定定位，不在弹窗里）
const FORM = PAGE("Form", `
<main><h1>Form</h1><button id="openBtn">Create</button> <button id="notifyBtn">Notify</button></main>
<div class="toasts" id="toasts"></div>
<div class="wrap" id="wrap" hidden><div class="dlg" role="dialog" aria-labelledby="ft"><h2 id="ft">Create Rule</h2>
  <form onsubmit="return false">
    <div><label for="rn">Name</label><input id="rn"></div>
    <div><div><label><input type="radio" name="t" checked> Percentage (%)</label> <label><input type="radio" name="t"> Flat ($)</label></div>
      <div class="item"><div class="control"><span class="affix"><input id="amt" type="number" placeholder="0" value="0.00"><span>%</span></span>
        <div class="explain" id="amt-err"></div></div></div>
      <div class="item"><div class="control"><span class="affix"><input id="qty" type="number" placeholder="1" value="0" aria-describedby="qty_help"><span>pcs</span></span>
        <div id="qty_help"></div></div></div>
      <div class="item"><div class="control"><span class="affix"><input id="rate" type="number" placeholder="2" value="9"><span>x</span></span>
        <div id="rate-msg"></div></div></div></div>
  </form>
  <button id="fsave">Save</button></div></div>`, `
openBtn.onclick = () => { wrap.hidden = false; };
notifyBtn.onclick = () => { const d = document.createElement("div"); d.className = "toast"; d.textContent = "Rule saved"; toasts.appendChild(d); };
fsave.onclick = () => {
  document.getElementById("amt-err").innerHTML = '<div role="alert">The input must be between 0 to 100%</div>';
  document.getElementById("qty_help").innerHTML = '<div>Quantity must be larger than 0</div>';
  document.getElementById("rate-msg").innerHTML = '<div>Rate must be at most 5</div>'; // 没有任何 ARIA 关联，只是放在框下面（真实 UI 库常见的写法）
};`);

export function start(port = 0) {
  const state = { items: [], next: 7 }; // id 从 7 开始：短 id（3 位以内）也要换成 setup 引用
  const json = (res, code, obj) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(obj)); };
  const server = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => { raw += c; });
    req.on("end", () => {
      const url = new URL(req.url, "http://x");
      let body = {};
      try { body = raw ? JSON.parse(raw) : {}; } catch { /* 不是 JSON */ }
      const p = url.pathname;
      if (p === "/demo" || p === "/") { res.writeHead(200, { "content-type": "text/html" }); return res.end(DEMO); }
      if (p.startsWith("/demo/item/")) { res.writeHead(200, { "content-type": "text/html" }); return res.end(DETAIL); }
      if (p === "/form") { res.writeHead(200, { "content-type": "text/html" }); return res.end(FORM); }
      if (p === "/api/item/list") return json(res, 200, { code: 0, data: state.items.filter((x) => x.name.includes(body.keyword || "")) });
      if (p === "/api/item/get") {
        const x = state.items.find((i) => String(i.id) === String(body.id));
        return json(res, 200, x ? { code: 0, data: x } : { code: 404, message: "not found" });
      }
      if (p === "/api/item/create") {
        if (state.items.some((x) => x.name === body.name)) return json(res, 200, { code: 1, message: "Name already exists" });
        const x = { id: state.next++, name: String(body.name) };
        state.items.push(x);
        return json(res, 200, { code: 0, data: x });
      }
      if (p === "/api/item/delete") {
        const i = state.items.findIndex((x) => String(x.id) === String(body.id));
        if (i < 0) return json(res, 200, { code: 404, message: "not found" });
        state.items.splice(i, 1);
        return json(res, 200, { code: 0 });
      }
      if (p === "/api/_state") return json(res, 200, state);
      json(res, 404, { code: 404 });
    });
  });
  return new Promise((ok) => server.listen(port, "127.0.0.1", () => ok({ port: server.address().port, state, close: () => new Promise((r) => server.close(r)) })));
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const s = await start(Number(process.argv[2] || 0));
  console.log(`PORT ${s.port}`);
}
