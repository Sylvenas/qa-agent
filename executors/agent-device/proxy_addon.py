"""qa-agent 的 mitmproxy 插件。由 scripts/proxy.py 启动，一般不直接用。

- mock：规则文件（mock.py rules 生成的 [{name, url, method?, status?, body, headers?}]）里命中的请求，
  直接回假数据，不连真服务器（配合 connection_strategy=lazy，后端没部署也能测前端）。
  跨域请求补上 CORS 头；带自定义头的 OPTIONS 预检请求，命中规则的也直接放行。
  规则文件改了会自动重读。
- 证据：经过代理的每个请求记一行 ndjson（时间、方法、地址、状态码、请求体、返回、用的哪条假数据规则）。
  设备不信任代理的根证书时，记一行 tls_failed：这种请求连 HTTP 都没到，页面上会是网络错误。
- PAC：qa_pac_port 上提供 /proxy.pac，只有 qa_hosts 里的域名（含子域名）走代理，其余直连。
- User-Agent 里带 qa_skip_ua 任一片段的连接（默认 Chrome/：这台 Mac 上的 Chrome 系浏览器，ego 也是）原样放行，
  HTTPS 在 CONNECT 时就认出来、不解 TLS，不记录、不 mock，免得同时在跑的 Web 测试拿到假数据或证书错误。
  iOS 的 WKWebView（iPad 的桌面版网页也一样）不带 Chrome/，照常处理。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mitmproxy import ctx, http

BODY_MAX = 256 * 1024      # 证据里一条返回最多留多少字节
TEXT_TYPES = ("json", "text", "xml", "javascript", "x-www-form-urlencoded", "graphql")


def pac_text(hosts: list[str], port: int) -> str:
    conds = " || ".join(f'host == "{h}" || dnsDomainIs(host, ".{h}")' for h in hosts) or "false"
    return ("function FindProxyForURL(url, host) {\n"
            f"  if ({conds}) return \"PROXY 127.0.0.1:{port}\";\n"
            "  return \"DIRECT\";\n}\n")


def cors(origin: str | None, preflight: http.Request | None = None) -> dict:
    if not origin:
        return {}
    h = {"access-control-allow-origin": origin, "access-control-allow-credentials": "true", "vary": "Origin"}
    if preflight is not None:
        h["access-control-allow-methods"] = preflight.headers.get("access-control-request-method", "GET")
        h["access-control-allow-headers"] = preflight.headers.get("access-control-request-headers", "*")
        h["access-control-max-age"] = "0"
    return h


SECRET_KEY = re.compile(r"pass(word|wd)?$|^pwd$|secret", re.I)
FORM_SECRET = re.compile(r"((?:^|&)[^=&]*(?:pass(?:word|wd)?|pwd|secret)[^=&]*=)[^&]*", re.I)


def redact(text: str | None) -> str | None:
    """请求体里的密码之类换成 ***（登录请求不把密码留进证据）；没有就原样返回。"""
    if not text:
        return text
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return FORM_SECRET.sub(r"\1***", text)
    hit = False

    def scrub(o):
        nonlocal hit
        if isinstance(o, list):
            return [scrub(x) for x in o]
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                if SECRET_KEY.search(str(k)) and not isinstance(v, (dict, list)):
                    out[k], hit = "***", True
                else:
                    out[k] = scrub(v)
            return out
        return o
    data = scrub(data)
    return json.dumps(data, ensure_ascii=False) if hit else text


def text_of(msg: http.Message | None) -> str | None:
    if msg is None or not msg.raw_content:
        return None
    ctype = msg.headers.get("content-type", "").lower()
    if ctype and not any(t in ctype for t in TEXT_TYPES):
        return f"<{ctype}，{len(msg.raw_content)} 字节，没留>"
    text = msg.get_text(strict=False) or ""
    return text if len(text) <= BODY_MAX else text[:BODY_MAX] + f"…（截断，共 {len(text)} 字符）"


class QAProxy:
    def __init__(self) -> None:
        self.rules: list[dict] = []
        self.mtime: float | None = None
        self.lock = threading.Lock()
        self.passthrough: set[str] = set()   # 不解 TLS、原样转发的连接（CONNECT 时 User-Agent 命中 qa_skip_ua）

    def load(self, loader) -> None:
        loader.add_option("qa_rules", str, "", "mock 规则 JSON 的路径")
        loader.add_option("qa_log", str, "", "请求记录 ndjson 的路径")
        loader.add_option("qa_hosts", str, "", "走代理的域名，逗号分隔")
        loader.add_option("qa_pac_port", int, 0, "PAC 的端口，0 不起")
        loader.add_option("qa_skip_ua", str, "Chrome/", "User-Agent 带这些片段的连接不碰，逗号分隔")

    def running(self) -> None:
        port = ctx.options.qa_pac_port
        if not port:
            return
        hosts = [h.strip() for h in ctx.options.qa_hosts.split(",") if h.strip()]
        body = pac_text(hosts, ctx.options.listen_port).encode()

        class Pac(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.send_header("content-type", "application/x-ns-proxy-autoconfig")
                self.send_header("content-length", str(len(body)))
                self.send_header("cache-control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", port), Pac)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ctx.log.info(f"qa: PAC http://127.0.0.1:{port}/proxy.pac -> {hosts}")

    # ---------- 规则 ----------

    def _rules(self) -> list[dict]:
        p = ctx.options.qa_rules
        if not p or not os.path.exists(p):
            return []
        m = os.path.getmtime(p)
        if m != self.mtime:
            try:
                self.rules = json.load(open(p, encoding="utf-8"))
                ctx.log.info(f"qa: 读到 {len(self.rules)} 条规则")
            except (OSError, json.JSONDecodeError) as e:
                ctx.log.error(f"qa: 规则文件读不了，先不 mock：{e}")
                self.rules = []
            self.mtime = m
        return self.rules

    def _match(self, url: str, method: str) -> dict | None:
        for r in self._rules():
            if r.get("url") and r["url"] in url and (not r.get("method") or str(r["method"]).upper() == method):
                return r
        return None

    def _skip(self, flow: http.HTTPFlow) -> bool:
        ua = flow.request.headers.get("user-agent", "")
        return any(s.strip() and s.strip() in ua for s in ctx.options.qa_skip_ua.split(","))

    # ---------- 钩子 ----------

    def http_connect(self, flow: http.HTTPFlow) -> None:
        # Mac 上的浏览器不信任代理的根证书：HTTPS 连接在 CONNECT 时就认出来，不解 TLS，原样转发
        if self._skip(flow):
            self.passthrough.add(flow.client_conn.id)

    def tls_clienthello(self, data) -> None:
        if data.context.client.id in self.passthrough:
            data.ignore_connection = True

    def client_disconnected(self, client) -> None:
        self.passthrough.discard(client.id)

    def request(self, flow: http.HTTPFlow) -> None:
        if self._skip(flow):
            flow.metadata["qa_skip"] = True
            return
        req = flow.request
        origin = req.headers.get("origin")
        if req.method == "OPTIONS" and "access-control-request-method" in req.headers:
            r = self._match(req.pretty_url, req.headers["access-control-request-method"].upper())
            if r:
                flow.response = http.Response.make(204, b"", cors(origin, req))
                flow.metadata["qa_mock"] = f"{r.get('name') or r['url']}（预检）"
            return
        r = self._match(req.pretty_url, req.method)
        if not r:
            return
        body = r.get("body")
        raw = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        headers = {"content-type": "application/json; charset=utf-8", **cors(origin),
                   **{str(k).lower(): str(v) for k, v in (r.get("headers") or {}).items()}}
        flow.response = http.Response.make(int(r.get("status") or 200), raw.encode("utf-8"), headers)
        flow.metadata["qa_mock"] = r.get("name") or r["url"]

    def _write(self, line: dict) -> None:
        p = ctx.options.qa_log
        if not p:
            return
        with self.lock, open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _log(self, flow: http.HTTPFlow, error: str | None = None) -> None:
        if flow.metadata.get("qa_skip"):
            return
        req, resp = flow.request, flow.response
        line = {"ts": round(time.time(), 3), "method": req.method, "url": req.pretty_url,
                "status": resp.status_code if resp else None, "postData": redact(text_of(req)),
                "body": text_of(resp), "mocked": flow.metadata.get("qa_mock")}
        if error:
            line["failed"] = error
        self._write(line)

    def response(self, flow: http.HTTPFlow) -> None:
        self._log(flow)

    def error(self, flow: http.HTTPFlow) -> None:
        self._log(flow, str(flow.error))

    def tls_failed_client(self, data) -> None:
        # 设备不信任代理的根证书时到这里：请求连 HTTP 层都没到
        self._write({"ts": round(time.time(), 3), "tls_failed": data.context.client.sni, "failed": str(data.conn.error)})


addons = [QAProxy()]
