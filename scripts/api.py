#!/usr/bin/env python3
"""qa-agent 接口路线：请求和断言用 Hurl 的写法写在 .hurl 里，在浏览器里按角色的登录态发（默认 Playwright，登录态在 .auth/；旧做法是 ego 的 profile），
判断言、取值由引擎的 executors/http/runner.mjs 做。用法见 executors/http/README.md。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/api.py check
        hurlfmt、ego-browser 在不在，config 里接口地址和登录核对配了没有（doctor.py 也调）
  python3 ~/.claude/skills/qa-agent/scripts/api.py run runs/<id>/t1.hurl --case tests/api/<功能>/01-xxx.yaml --run <id> --test t1 [--var k=v …] [--stop-on-fail]
        执行：按用例的 role 和请求头 X-QA-Role 用对应角色发请求；默认失败了也接着跑完，好留全证据
  python3 ~/.claude/skills/qa-agent/scripts/api.py promote --run <id> --test t1 --to replays/api/<功能>/<用例文件名> [--force]
        核对通过后存成录制（JSON + 同名 .hurl），打印每一步的预期和断言
  python3 ~/.claude/skills/qa-agent/scripts/api.py vars [--run <id>]
        打印 .hurl 里能用的变量

.hurl 的约定：
  - 每一步开头写 `# qa-step s1`；地址写成 `{{base}}/…`；不写 Cookie、Authorization（登录态由 profile 带）
  - 换角色：请求头 `X-QA-Role: <角色>`（knowledge/accounts.local.md 的角色 key），不登录写 `X-QA-Role: none`；不写用用例的 role
  - 变量：{{base}} 接口地址、{{run}} 运行编号、{{prefix}} 测试数据前缀；[Captures] 取到的值后面的请求可以用
  - 最后可以写 `# qa-cleanup`：它后面的请求只在前面有请求失败时才跑，删掉这条用例建的数据（回放失败会停在那一步，后面的删除就跑不到）；
    清理可能删已经删过的数据，写 `HTTP *`、不写断言（只要请求发出去了就算清理过）

run 留下的证据（runs/<id>/ 下）：
  t1-s1.network.json   这一步的请求，一个请求一条：url、method、postData、status、body、role、line（.hurl 里的行号）、
                       asserts（每个断言的行号、原文、过没过、实际值）、captures、error；字段和 Web 的 network.json 兼容（mock.py 能用）
  t1.api.json          整条用例：每一步过没过、失败的断言、各角色登录的是谁
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

RUNNER = qa_common.ENGINE / "executors" / "http" / "runner.mjs"

# 执行器支持的 Hurl 写法（runner.mjs 实现了的）；lint 按这个查
QUERIES = {"status", "url", "duration", "header", "body", "jsonpath", "regex", "variable"}
FILTERS = {"count", "nth", "first", "last", "toInt", "toFloat", "toString", "regex", "split", "replace"}
PREDICATES = {"==", "!=", ">", ">=", "<", "<=", "startsWith", "endsWith", "contains", "includes", "matches", "exists",
              "isEmpty", "isBoolean", "isCollection", "isNumber", "isInteger", "isFloat", "isString", "isIsoDate"}
OPTIONS = {"delay", "retry", "retry-interval"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

STEP_RE = re.compile(r"^\s*#\s*qa-step\s+(\S+)")
CLEANUP_RE = re.compile(r"^\s*#\s*qa-cleanup\b")
METHOD_RE = re.compile(r"^([A-Z]+)\s+\S")
STATUS_RE = re.compile(r"^HTTP(?:/[\d.]+)?\s+(\d{3}|\*)\s*$")
SECTION_RE = re.compile(r"^\[([A-Za-z]+)\]\s*$")
TPL_TAIL_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}\s*$")
AUTH_HEADERS = {"cookie", "authorization"}


class HurlError(Exception):
    pass


# ---------- 解析 .hurl ----------

def hurlfmt(path: Path) -> dict:
    if not shutil.which("hurlfmt"):
        raise HurlError("没装 Hurl（要用它的 hurlfmt 解析 .hurl）：brew install hurl")
    p = subprocess.run(["hurlfmt", "--out", "json", str(path)], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise HurlError(f"{path.name} 写法不对：\n{p.stderr.strip()[-1500:]}")
    return json.loads(p.stdout)


def strip_comment(line: str) -> str:
    """去掉行尾的 `# 注释`（引号里的 # 不算；# 前面要有空白，地址里的 #片段 不算）。"""
    q = False
    for i, c in enumerate(line):
        if c == '"' and (i == 0 or line[i - 1] != "\\"):
            q = not q
        elif c == "#" and not q and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line.rstrip()


def scan(text: str) -> list[dict]:
    """按行找出每条请求：开始行、状态行、属于哪一步、[Asserts] / [Captures] 每一项的行号和原文。
    多行字符串（```…```）里的内容跳过：一行里 ``` 出现奇数次就进出一次。"""
    lines = text.splitlines()
    entries, step, fence, cur_section = [], None, False, None
    for i, raw in enumerate(lines, 1):
        if fence:
            if raw.count("```") % 2 == 1:
                fence = False
            continue
        odd = raw.count("```") % 2 == 1
        m = STEP_RE.match(raw)
        if m:
            step = m.group(1)
            continue
        if CLEANUP_RE.match(raw):
            step = "cleanup"
            continue
        line = strip_comment(raw)
        s = line.strip()
        if not s:
            fence = odd
            continue
        if METHOD_RE.match(line) and not line.startswith("HTTP"):
            entries.append({"line": i, "step": step, "status_line": None, "sections": {}, "body_start": None})
            cur_section = None
        elif entries:
            e = entries[-1]
            if STATUS_RE.match(line):
                e["status_line"] = i
                cur_section = None
            elif SECTION_RE.match(line):
                cur_section = SECTION_RE.match(line).group(1)
                e["sections"].setdefault(cur_section, [])
            elif e["status_line"] is None and e["body_start"] is None and s[0] in "{[`" and \
                    (not cur_section or s[0] in "{["):
                # 请求体；[QueryStringParams] 这类小节后面也可以紧跟请求体
                e["body_start"] = i
                cur_section = None
            elif cur_section and e["status_line"] is not None:
                e["sections"][cur_section].append((i, s))
        fence = odd
    return entries


def assert_count(text: str) -> int:
    """断言条数（每条请求的 HTTP 状态码算一个，加上 [Asserts] 里的）：比较录制有没有改弱用。"""
    return sum((1 if e["status_line"] else 0) + len(e["sections"].get("Asserts", [])) for e in scan(text))


def json_body_raw(lines: list[str], e: dict) -> str:
    if not e["status_line"]:
        raise HurlError(f"第 {e['line']} 行的请求带 JSON 请求体，要写 HTTP 状态码行（HTTP 200 或 HTTP *）")
    end = e["status_line"] - 1
    chunk = lines[e["body_start"] - 1:end]
    while chunk and (not chunk[-1].strip() or chunk[-1].strip().startswith("#")):
        chunk.pop()
    return "\n".join(chunk)


def parse(path: Path) -> list[dict]:
    """.hurl → 执行器要的条目。写法不支持、对不上时抛 HurlError。"""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    doc = hurlfmt(path)
    jes = doc.get("entries") or []
    ses = scan(text)
    if len(jes) != len(ses):
        raise HurlError(f"{path.name}：hurlfmt 解析出 {len(jes)} 条请求，按行只找到 {len(ses)} 条（请求行要顶格写，方法大写）")
    out = []
    for je, se in zip(jes, ses):
        req, res = je.get("request") or {}, je.get("response") or {}
        headers = req.get("headers") or []
        role = next((h["value"] for h in headers if h["name"].lower() == "x-qa-role"), None)
        body = {"kind": "none", "raw": None}
        b = req.get("body")
        if b:
            if b.get("type") == "json":
                raw = b["value"] if isinstance(b["value"], str) else (json_body_raw(lines, se) if se["body_start"] else json.dumps(b["value"]))
                body = {"kind": "json", "raw": raw}
            elif b.get("type") == "text" and isinstance(b.get("value"), str):
                body = {"kind": "text", "raw": b["value"]}
            else:
                raise HurlError(f"{path.name} 第 {se['line']} 行：请求体写法 {b.get('type')} 执行器不支持（支持 JSON 和文本）")
        options, unsupported = {}, []
        for o in req.get("options") or []:
            n = o.get("name")
            if n not in OPTIONS:
                unsupported.append(f"[Options] {n}")
                continue
            # hurlfmt 把单位放在和 value 同级的 unit 里（delay: 2s → value 2, unit s）
            v = {"value": o.get("value"), "unit": o["unit"]} if o.get("unit") else o.get("value")
            options[{"delay": "delay", "retry": "retry", "retry-interval": "retryInterval"}[n]] = option_value(v, n, path, se)
        for k in ("cookies", "basic_auth", "multipart_form_data"):
            if req.get(k):
                unsupported.append(k)
        if unsupported:
            raise HurlError(f"{path.name} 第 {se['line']} 行：执行器不支持 {'、'.join(unsupported)}")
        implicit = [k for k in ("headers", "body", "version") if res.get(k)]
        if implicit:
            # Hurl 允许在 HTTP 行下面直接写响应头、响应体当断言，执行器不支持：没报错的话等于没检查
            raise HurlError(f"{path.name} 第 {se['line']} 行：HTTP 行下面直接写的{'、'.join({'headers': '响应头', 'body': '响应体', 'version': 'HTTP 版本'}[k] for k in implicit)}"
                            "执行器不支持，改写到 [Asserts] 里（header \"名字\" == …、jsonpath …）；HTTP 行只写 HTTP 200 / HTTP *")
        caps, asserts = res.get("captures") or [], res.get("asserts") or []
        cap_src, as_src = se["sections"].get("Captures", []), se["sections"].get("Asserts", [])
        for item, src in ((caps, cap_src), (asserts, as_src)):
            for k, x in enumerate(item):
                ln, txt = src[k] if k < len(src) else (None, None)
                x["line"], x["text"] = ln, txt
                p = x.get("predicate") or {}
                m = TPL_TAIL_RE.search(txt or "")
                # hurlfmt 把不带引号的 {{x}} 转成 "x"，丢了是变量这件事：按原文补回来
                if m and isinstance(p.get("value"), str) and p["value"] == m.group(1):
                    p["value"] = "{{" + m.group(1) + "}}"
        status = res.get("status")
        out.append({
            "line": se["line"], "step": se["step"], "role": role, "method": req.get("method"), "url": req.get("url"),
            "headers": headers, "query": req.get("query_string_params") or [], "form": req.get("form_params") or [],
            "body": body, "status": status if isinstance(status, int) else "*", "statusLine": se["status_line"],
            "captures": caps, "asserts": asserts, "options": options, "cleanup": se["step"] == "cleanup",
        })
    return out


def option_value(v, name: str, path: Path, se: dict) -> int:
    """[Options] 的值换成毫秒（retry 是次数）。hurlfmt 带单位时是 {value, unit}；不能写变量。"""
    unit = None
    if isinstance(v, dict):
        v, unit = v.get("value"), v.get("unit")
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise HurlError(f"{path.name} 第 {se['line']} 行：[Options] {name} 要写死数字（现在是 {v!r}）")
    if name == "retry":
        return int(v)
    return int(v * {"s": 1000, "m": 60000, "ms": 1, None: 1}.get(unit, 1))


def problems(entries: list[dict]) -> list[tuple[int | None, str]]:
    """执行器跑不了、或违反约定的写法：(行号, 说明)。"""
    out = []
    seen_cleanup = False
    for e in entries:
        ln = e["line"]
        if seen_cleanup and not e["cleanup"]:
            out.append((ln, "`# qa-cleanup` 要放在最后：它后面不能再有 `# qa-step`"))
        seen_cleanup = seen_cleanup or e["cleanup"]
        if not str(e["url"]).startswith("{{base}}"):
            out.append((ln, f"地址要写成 {{{{base}}}}/…（现在是 {e['url']}）：换测试环境时才不用改录制"))
        for h in e["headers"]:
            if h["name"].lower() in AUTH_HEADERS:
                out.append((ln, f"不写 {h['name']}：登录态由角色的 ego profile 带，换角色用 X-QA-Role"))
        for kind, items in (("取值", e["captures"]), ("断言", e["asserts"])):
            for x in items:
                q = (x.get("query") or {}).get("type")
                if q not in QUERIES:
                    out.append((x.get("line") or ln, f"{kind}用了 {q}，执行器不支持（支持 {'、'.join(sorted(QUERIES))}）"))
                for f in x.get("filters") or []:
                    if f.get("type") not in FILTERS:
                        out.append((x.get("line") or ln, f"{kind}用了过滤 {f.get('type')}，执行器不支持"))
                if kind == "断言" and (x.get("predicate") or {}).get("type") not in PREDICATES:
                    out.append((x.get("line") or ln, f"断言用了 {(x.get('predicate') or {}).get('type')}，执行器不支持"))
        if e["status"] == "*" and not e["asserts"] and not e["cleanup"]:
            out.append((ln, "这条请求既没有 HTTP 状态码，也没有断言：判不了对错"))
    return out


# ---------- 配置、角色 ----------

def api_conf(cfg: dict) -> dict:
    """config.yaml 的 api（可选）：base 接口地址（默认 env.web），home 用 profile 先打开的页面（默认 env.home）。"""
    env = cfg.get("env") or {}
    c = cfg.get("api") or {}
    return {"base": str(c.get("base") or env.get("web") or "").rstrip("/"), "home": c.get("home") or env.get("home") or "/"}


def case_roles(case: dict) -> list[str]:
    r = case.get("role")
    return [str(x) for x in (r if isinstance(r, list) else [r] if r else [])]


def resolve_roles(names: set[str]) -> dict:
    """角色 → { profileId, expectEmail }（none 不用 profile）。取不到抛 RuntimeError。"""
    from replay import account_for, profile_id, role_ids
    out, cache, used = {}, {}, {}
    ego = qa_common.web_executor(qa_common.config(qa_common.project())) == "ego"
    for r in sorted(names):
        if r == "none":
            out[r] = None
            continue
        if not ego:  # Playwright：每个角色一个浏览器上下文，各自的登录态，不会互相挤掉
            out[r] = {"profileId": None, "expectEmail": role_ids(r)[1]}
            continue
        name, email = account_for(r)
        if name in used:  # 同一个 profile 的登录态是共用的：两个角色同时在线，后登录的会把前一个挤掉
            raise RuntimeError(f"角色 {used[name]} 和 {r} 用的是同一个 ego profile（{name}）：同一条用例里要同时在线，在 accounts.local.md 里给它们分开 profile")
        used[name] = r
        cache.setdefault(name, profile_id(name))
        out[r] = {"profileId": cache[name], "expectEmail": email}
    return out


def base_vars(cfg: dict, run_id: str, extra: list[str] | None = None) -> dict:
    v = {"base": api_conf(cfg)["base"], "run": run_id, "prefix": ((cfg.get("data") or {}).get("prefix") or "AI-QA")}
    for kv in extra or []:
        k, _, val = kv.partition("=")
        try:  # 数字、true、null 按原类型；别的是字符串
            v[k.strip()] = json.loads(val)
        except json.JSONDecodeError:
            v[k.strip()] = val
    return v


# ---------- 执行 ----------

def execute(qa: Path, cfg: dict, hurl: Path, case: dict, rd: Path, test: str, run_id: str,
            extra: list[str] | None, stop_on_fail: bool, timeout: int) -> dict:
    """跑一份 .hurl，写证据，返回 { ok, env?, error?, steps: { sid: {...} }, results }。"""
    from replay import browser_job
    entries = parse(hurl)
    bad = problems(entries)
    if bad:
        raise HurlError("\n".join(f"第 {ln} 行：{msg}" for ln, msg in bad))
    roles = case_roles(case)
    if not roles:
        raise HurlError("用例没写 role")
    names = set(roles[:1]) | {e["role"] for e in entries if e["role"]}
    try:
        role_map = resolve_roles(names)
    except RuntimeError as e:
        return {"ok": False, "env": str(e), "steps": {}, "results": []}
    ac = api_conf(cfg)
    if not ac["base"]:
        raise HurlError("config.yaml 没有接口地址：写 api.base，或 env.web")
    from replay import login_fields
    job = {"base": ac["base"], "home": ac["home"], "identity": cfg.get("identity"), "roles": role_map, **login_fields(cfg, None),
           "defaultRole": roles[0], "vars": base_vars(cfg, run_id, extra), "stopOnFail": stop_on_fail, "entries": entries}
    res = browser_job(rd, f"{test}-api", "runApi", job, timeout, runtime=RUNNER)
    if res is None:
        return {"ok": False, "error": f"浏览器没有返回结果（超时 {timeout}s 或出错），看 runs/{rd.name}/.jobs/{test}-api.log", "steps": {}, "results": []}
    if not res.get("ok"):
        return {"ok": False, "env": res.get("env"), "error": res.get("error"), "steps": {}, "results": res.get("results") or [],
                "identities": res.get("identities")}
    results = res.get("results") or []
    cleanup = [{"what": f"第 {r.get('line')} 行 {r.get('method')} {r.get('url')}",
                "result": "done" if r.get("ok") else f"FAILED {(failures(r) or [{}])[0].get('message')}"}
               for r in results if r.get("cleanup") and not r.get("notNeeded")]
    results_main = [r for r in results if not r.get("cleanup")]
    steps: dict[str, dict] = {}
    for r in results_main:
        sid = r.get("step") or "s?"
        st = steps.setdefault(sid, {"requests": 0, "ok": True, "failed": [], "skipped": 0})
        if r.get("skipped"):
            st["skipped"] += 1
            st["ok"] = False
            continue
        st["requests"] += 1
        if not r.get("ok"):
            st["ok"] = False
            st["failed"] += failures(r)
    for sid in steps:
        net = [evidence_row(r) for r in results_main if (r.get("step") or "s?") == sid and not r.get("skipped")]
        (rd / f"{test}-{sid}.network.json").write_text(json.dumps(net, ensure_ascii=False, indent=2), encoding="utf-8")
        steps[sid]["evidence"] = [f"{test}-{sid}.network.json"]
    who = {k: {f: v.get(f) for f in ("email", "org", "name") if v.get(f)} for k, v in (res.get("identities") or {}).items()}
    summary = {"hurl": str(hurl), "case": case.get("_file"), "time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
               "identities": who, "steps": steps, "cleanup": cleanup, "vars": list(extra or [])}
    if cleanup:
        rows = [evidence_row(r) for r in results if r.get("cleanup") and not r.get("notNeeded")]
        (rd / f"{test}-cleanup.network.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    (rd / f"{test}.api.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "steps": steps, "results": results, "identities": who, "cleanup": cleanup}


def failures(r: dict) -> list[dict]:
    out = []
    if r.get("error"):
        kind = "request" if "请求没发出去" in r["error"] else "unsupported" if "不支持" in r["error"] else "capture"
        out.append({"line": r.get("line"), "text": f"{r.get('method')} {r.get('url')}", "message": r["error"], "kind": kind})
    for a in r.get("asserts") or []:
        if not a.get("ok"):
            out.append({"line": a.get("line"), "text": a.get("text"), "message": a.get("message"),
                        "kind": "unsupported" if a.get("unsupported") else "assert"})
    return out


def evidence_row(r: dict) -> dict:
    keep = ("url", "method", "postData", "status", "body", "role", "line", "ms", "tries", "asserts", "captures", "error", "ok")
    row = {k: r.get(k) for k in keep if k in r}
    ct = {k: v for k, v in (r.get("responseHeaders") or {}).items() if k.lower() in ("content-type", "location", "content-disposition")}
    if ct:
        row["responseHeaders"] = ct
    return {**row, "source": "http"}


def print_result(rd: Path, test: str, out: dict) -> int:
    if not out.get("ok"):
        if out.get("env"):
            print(f"环境问题，没跑：{out['env']}（请用户在对应的 ego profile 里登录，或补 accounts.local.md）")
        else:
            print(f"没跑成：{out.get('error')}")
        return 1
    if out.get("identities"):
        print("登录核对：" + "；".join(f"{k} = {v.get('email') or v.get('name') or '?'}" for k, v in out["identities"].items()))
    for sid, st in out["steps"].items():
        mark = "通过" if st["ok"] else "不通过"
        print(f"{sid} {mark}：{st['requests']} 条请求" + (f"，{st['skipped']} 条没跑（前面失败了）" if st["skipped"] else "")
              + f"，证据 {', '.join(st.get('evidence') or [])}")
        for f in st["failed"]:
            print(f"   第 {f['line']} 行 {f['text']}：{f['message']}")
    for c in out.get("cleanup") or []:
        print(f"清理（前面有失败才跑）：{c['what']} → {c['result']}")
    print(f"汇总：{test}.api.json。断言是 AI 按预期写的，核对仍按用例的 expect 看证据，不只看这里的通过与否")
    return 0


# ---------- 录制 ----------

QUOTE_RE = re.compile(r"「([^」]+)」|“([^”]+)”|\"([^\"]+)\"")


def step_asserts(entries: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in entries:
        if e["cleanup"]:
            continue
        lst = out.setdefault(e["step"] or "s?", [])
        if e["status"] != "*":
            lst.append(f"HTTP {e['status']}")
        lst += [a.get("text") or "" for a in e["asserts"]]
    return out


def expect_gaps(expect, asserts: list[str]) -> list[str]:
    """预期里引号中的文字（具体的值、提示）在这一步的断言里找不到的。"""
    gaps = []
    for text in expect if isinstance(expect, list) else [expect]:
        for m in QUOTE_RE.finditer(str(text or "")):
            q = next(g for g in m.groups() if g).replace("<前缀>", "{{prefix}}").replace("<运行编号>", "{{run}}")
            if not any(q in a for a in asserts):
                gaps.append(f"预期里的「{q}」没进断言")
    return gaps


def cmd_promote(qa: Path, cfg: dict, a) -> int:
    from replay import case_hash
    rd = run_dir(qa, cfg, a.run)
    summary_p = rd / f"{a.test}.api.json"
    if not summary_p.exists():
        sys.exit(f"{a.test} 还没跑过：先 api.py run")
    summary = json.loads(summary_p.read_text(encoding="utf-8"))
    src = Path(summary["hurl"])
    case_file = qa / str(summary.get("case") or "")
    if not case_file.exists():
        sys.exit(f"找不到用例 {summary.get('case')}")
    out = Path(a.to)
    out = (out if out.is_absolute() else qa / out).with_suffix("")
    hurl_p, json_p = out.with_suffix(".hurl"), out.with_suffix(".json")
    if (hurl_p.exists() or json_p.exists()) and not a.force:
        sys.exit(f"{json_p.relative_to(qa)} 已经有了：确认要覆盖再加 --force")
    out.parent.mkdir(parents=True, exist_ok=True)
    text = src.read_text(encoding="utf-8").replace(a.run, "{{run}}")
    hurl_p.write_text(text, encoding="utf-8")
    case = yaml.safe_load(case_file.read_text(encoding="utf-8")) or {}
    csteps = [s for s in case.get("steps") or [] if isinstance(s, dict)]
    entries = parse(hurl_p)
    ids = list(dict.fromkeys(e["step"] for e in entries if not e["cleanup"]))
    rec = {"case": str(case_file.relative_to(qa)), "case_hash": case_hash(case_file),
           "recorded_from": f"run {a.run}（AI 执行，核对通过）", "role": case_roles(case)[0] if case_roles(case) else None,
           "driver": "hurl", "script": hurl_p.name,
           **({"vars": [x.replace(a.run, "{{run}}") for x in summary["vars"]]} if summary.get("vars") else {}),
           "steps": [{"id": sid, **({"do": csteps[i].get("do")} if i < len(csteps) else {})} for i, sid in enumerate(ids)]}
    json_p.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"写好了 {json_p.relative_to(qa)} 和 {hurl_p.name}。每一步的预期和断言：")
    by = step_asserts(entries)
    for i, sid in enumerate(ids):
        exp = csteps[i].get("expect") if i < len(csteps) else None
        print(f"\n[{sid}] 预期：{exp}")
        for t in by.get(sid) or ["（没有）"]:
            print(f"      断言：{t}")
        for g in expect_gaps(exp, by.get(sid, [])):
            print(f"      ⚠️ {g}")
    print(f"\n再跑：{qa_common.cmd('cases.py')} lint {json_p.relative_to(qa)}，然后 {qa_common.cmd('replay.py')} {json_p.relative_to(qa)} --verify")
    return 0


# ---------- 回放 ----------

def replay_case(qa: Path, cfg: dict, rec: dict, rec_path: Path, rd: Path, run_id: str, test_id: str, timeout: int) -> dict:
    """回放一条接口录制，返回和别的回放一样的结果：verdict、detail、steps。失败那条之后的不再跑。"""
    script = rec_path.parent / str(rec.get("script") or "")
    ids = [s.get("id") for s in rec.get("steps") or [] if isinstance(s, dict)]
    if not rec.get("script") or not script.exists():
        return {"verdict": "error", "detail": f"录制的 script 不存在：{script.name}", "steps": [], "cleanup": []}
    case_file = qa / str(rec.get("case") or "")
    case = yaml.safe_load(case_file.read_text(encoding="utf-8")) or {}
    case["_file"] = rec.get("case")
    try:
        extra = [str(x).replace("{{run}}", run_id) for x in rec.get("vars") or []]
        out = execute(qa, cfg, script, case, rd, test_id, run_id, extra, True, timeout)
    except HurlError as e:
        return {"verdict": "error", "detail": str(e), "steps": [], "cleanup": []}
    if not out.get("ok"):
        verdict = "env" if out.get("env") else "error"
        return {"verdict": verdict, "detail": out.get("env") or out.get("error"), "steps": [], "cleanup": []}
    steps, verdict, detail, seen = [], "pass", None, False
    for sid in ids:
        st = out["steps"].get(sid)
        if seen or st is None or (st["requests"] == 0 and st["skipped"]):
            steps.append({"id": sid, "verdict": "untested"})
            continue
        if st["ok"]:
            steps.append({"id": sid, "verdict": "pass", "evidence": st.get("evidence")})
            continue
        f = (st["failed"] or [{}])[0]
        v = "fail" if f.get("kind") in ("assert", "capture") else "error"
        d = f"第 {f.get('line')} 行 `{f.get('text')}`：{f.get('message')}"
        steps.append({"id": sid, "verdict": v, "detail": d, "evidence": st.get("evidence")})
        verdict, detail, seen = v, d, True
    res = {"verdict": verdict, "detail": detail, "steps": steps, "cleanup": out.get("cleanup") or []}
    if seen:
        res["unverified"] = sum(1 for x in steps if x["verdict"] == "untested")
    return res


# ---------- 命令行 ----------

def run_dir(qa: Path, cfg: dict, rid: str) -> Path:
    d = qa / (cfg.get("runs_dir") or "runs") / rid
    if not d.exists():
        sys.exit(f"没有 {d}：运行编号用 qa.py run-id 领")
    return d


def cmd_check(qa: Path, cfg: dict) -> int:
    """给 doctor.py 用：每行「ok|warn|fail<TAB>说明<TAB>下一步」。"""
    lines = []
    if shutil.which("hurlfmt"):
        v = subprocess.run(["hurlfmt", "--version"], capture_output=True, text=True).stdout.strip().splitlines()
        lines.append(("ok", v[0] if v else "hurlfmt", ""))
    else:
        lines.append(("fail", "没装 Hurl（接口用例用它的写法，hurlfmt 解析）", "brew install hurl"))
    if qa_common.web_executor(cfg) == "ego":
        lines.append(("ok", "ego-browser", "") if shutil.which("ego-browser") else ("fail", "没有 ego-browser（接口请求在 ego 里发）", "装 ego lite"))
    else:
        import web
        miss = web.installed()
        lines.append(("fail", miss, f"cd {qa_common.PW_DIR} && npm install && npx playwright install chromium") if miss else ("ok", "Playwright（接口请求在它的浏览器里发）", ""))
    ac = api_conf(cfg)
    lines.append(("ok", f"接口地址 {ac['base']}", "") if ac["base"] else ("fail", "没有接口地址", "config.yaml 写 api.base 或 env.web"))
    if cfg.get("identity") is None:
        lines.append(("warn", "identity 是 null：不核对登录的是谁", "要登录的接口，config.yaml 写 identity"))
    for st, msg, nxt in lines:
        print(f"{st}\t{msg}\t{nxt}")
    return 0 if all(s != "fail" for s, _, _ in lines) else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    r = sub.add_parser("run"); r.add_argument("hurl"); r.add_argument("--case", required=True)
    r.add_argument("--run", required=True); r.add_argument("--test", required=True)
    r.add_argument("--var", action="append", default=[], help="k=v，可以写多个")
    r.add_argument("--stop-on-fail", action="store_true"); r.add_argument("--timeout", type=int, default=300)
    p = sub.add_parser("promote"); p.add_argument("--run", required=True); p.add_argument("--test", required=True)
    p.add_argument("--to", required=True); p.add_argument("--force", action="store_true")
    v = sub.add_parser("vars"); v.add_argument("--run", default="<运行编号>")
    a = ap.parse_args()
    qa = qa_common.project()
    cfg = qa_common.config(qa)
    if a.cmd == "check":
        sys.exit(cmd_check(qa, cfg))
    if a.cmd == "vars":
        for k, val in base_vars(cfg, a.run).items():
            print(f"{{{{{k}}}}}\t{val}")
        print("另外：[Captures] 取到的值；--var k=v 传进来的")
        return
    if a.cmd == "promote":
        sys.exit(cmd_promote(qa, cfg, a))
    rd = run_dir(qa, cfg, a.run)
    hurl = Path(a.hurl)
    hurl = hurl if hurl.is_absolute() else (hurl.resolve() if hurl.exists() else qa / a.hurl)
    case_p = Path(a.case)
    case_p = case_p if case_p.is_absolute() else (case_p.resolve() if case_p.exists() else qa / a.case)
    if not hurl.exists() or not case_p.exists():
        sys.exit(f"找不到 {hurl if not hurl.exists() else case_p}")
    case = yaml.safe_load(case_p.read_text(encoding="utf-8")) or {}
    case["_file"] = str(case_p.relative_to(qa)) if case_p.is_relative_to(qa) else str(case_p)
    if case.get("platform") != "api":
        sys.exit(f"{a.case} 不是接口用例（platform: api）")
    try:
        out = execute(qa, cfg, hurl, case, rd, a.test, a.run, a.var, a.stop_on_fail, a.timeout)
    except HurlError as e:
        sys.exit(str(e))
    sys.exit(print_result(rd, a.test, out))


if __name__ == "__main__":
    main()
