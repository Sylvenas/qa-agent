#!/usr/bin/env python3
"""只测前端时用的假数据：从真实运行的证据里存返回、按用例生成拦截规则、检查假数据和真实接口还对不对得上。
拦截本身按路线分开：Web 用例在引擎的 executors/ego/mock.mjs（用 rules 生成的规则）；
App 用例由 scripts/proxy.py 的 mitmproxy 代理换（device.py open 时自动用 rules_of 生成，不用手动跑 rules）。
在项目目录里跑（往上找 .qa-agent/）。

  python3 ~/.claude/skills/qa-agent/scripts/mock.py save <runs/<id>/<步骤>.network.json> <接口地址片段> <tests/<平台>/<功能>/mocks/<名字>.json>
      从真实运行的证据里取这个接口的返回（第一条成功的），存成假数据，记下来源和日期（App 用例用走代理的证据）
  python3 ~/.claude/skills/qa-agent/scripts/mock.py rules <用例.yaml> --out <runs/<id>/<编号>-mock.json>
      按用例的 mock 生成拦截规则（读假数据文件、套上 patch），交给 mock.mjs 的 start()
  python3 ~/.claude/skills/qa-agent/scripts/mock.py check [<假数据文件或目录>]
      拿之后真实运行里同一接口的返回比字段：少了的、类型变了的报出来（假数据过期了），多出来的只提醒
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

QA = qa_common.project()
qa_common.config(QA)  # 检查格式版本
RUNS = QA / "runs"


def path_of(raw: str, base: Path | None = None) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p
    for c in ([base / p] if base else []) + [Path.cwd() / p, QA / p]:
        if c.exists():
            return c
    return (base / p) if base else QA / p


def url_path(url: str) -> str:
    rest = url.split("://", 1)[-1]
    return "/" + rest.split("/", 1)[1].split("?")[0] if "/" in rest else url


def parse_body(body):
    if isinstance(body, str):
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body
    return body


def set_path(obj, dotted: str, value) -> None:
    """data.result.0.name 这种路径：数字是列表下标。"""
    keys = dotted.split(".")
    cur = obj
    for k in keys[:-1]:
        cur = cur[int(k)] if isinstance(cur, list) else cur.setdefault(k, {})
    last = keys[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def shape(obj, prefix: str = "", out: dict | None = None) -> dict:
    """字段路径 → 类型；列表里各项的字段合在一起，路径写成 xxx[]。"""
    out = {} if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else k
            out.setdefault(p, set()).add(type_name(v))
            shape(v, p, out)
    elif isinstance(obj, list):
        for v in obj:
            out.setdefault(f"{prefix}[]", set()).add(type_name(v))
            shape(v, f"{prefix}[]", out)
    return out


def type_name(v) -> str:
    return "null" if v is None else {bool: "bool", int: "number", float: "number", str: "string", list: "list", dict: "object"}.get(type(v), "other")


def cmd_save(a) -> None:
    src = path_of(a.network)
    net = json.loads(src.read_text(encoding="utf-8"))
    hit = next((r for r in net if a.url in r.get("url", "") and r.get("status") == 200 and r.get("body") and not r.get("mocked")), None)
    if not hit:
        sys.exit(f"{src} 里没有 {a.url} 的成功返回（假数据不能从假数据里存）")
    run_id = src.parent.name
    deployed = {}
    rj = src.parent / "run.json"
    if rj.exists():
        deployed = json.loads(rj.read_text(encoding="utf-8")).get("deployed") or {}
    fixture = {
        "url": url_path(hit["url"]),
        "method": hit.get("method", "POST"),
        "status": 200,
        "body": parse_body(hit["body"]),
        "recorded": {"from": str(src.relative_to(QA)) if src.is_relative_to(QA) else str(src), "run": run_id,
                     "date": run_id[:8] if run_id[:8].isdigit() else dt.date.today().strftime("%Y%m%d"), "code": deployed},
    }
    out = path_of(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"存好了：{out}（{fixture['method']} {fixture['url']}，来自 {run_id}）")


def rules_of(case_file: Path) -> list[dict]:
    case = yaml.safe_load(case_file.read_text(encoding="utf-8")) or {}
    rules = []
    for i, m in enumerate(case.get("mock") or [], 1):
        fixture = {}
        if m.get("file"):
            fixture = json.loads(path_of(m["file"], case_file.parent).read_text(encoding="utf-8"))
        body = copy.deepcopy(m["body"] if "body" in m else fixture.get("body"))
        if body is None:
            raise SystemExit(f"mock 第 {i} 条没有 body 也没有 file")
        for k, v in (m.get("patch") or {}).items():
            set_path(body, str(k), v)
        rules.append({"name": m.get("name") or f"mock{i}", "url": m.get("url") or fixture.get("url"),
                      "method": m.get("method") or fixture.get("method"), "status": m.get("status") or fixture.get("status") or 200, "body": body})
    return rules


def cmd_rules(a) -> None:
    case_file = path_of(a.case)
    rules = rules_of(case_file)
    if not rules:
        sys.exit("这条用例没有 mock")
    out = path_of(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(rules)} 条规则：{out}")
    for r in rules:
        print(f"  {r['name']}：{r['method'] or '任意'} {r['url']}")


def latest_real(url: str, method: str, after: str) -> tuple[dict, str] | None:
    """runs 里比 after（YYYYMMDD）晚、同一接口、不是假数据的最新一条成功返回。"""
    best = None
    for f in sorted(RUNS.glob("*/*.network.json")):
        run = f.parent.name
        if not run[:8].isdigit() or run[:8] < after:
            continue
        try:
            net = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for r in net if isinstance(net, list) else []:
            if url_path(r.get("url", "")) == url and r.get("method", "POST") == method and r.get("status") == 200 and r.get("body") and not r.get("mocked"):
                body = parse_body(r["body"])
                if isinstance(body, (dict, list)):
                    best = (body, str(f.relative_to(QA)))
    return best


def cmd_check(a) -> None:
    target = path_of(a.path) if a.path else QA / "tests"
    files = [target] if target.is_file() else sorted(target.rglob("mocks/*.json"))
    if not files:
        print("没有假数据文件")
        return
    bad = 0
    for f in files:
        fx = json.loads(f.read_text(encoding="utf-8"))
        rec = fx.get("recorded") or {}
        real = latest_real(fx["url"], fx.get("method", "POST"), rec.get("date", "00000000"))
        rel = f.relative_to(QA) if f.is_relative_to(QA) else f
        if not real or real[1] == rec.get("from"):
            print(f"{rel}：之后的真实运行里还没有 {fx['url']} 的返回，比不了")
            continue
        old, new = shape(fx["body"]), shape(real[0])
        missing = sorted(p for p in old if p not in new)
        changed = sorted(p for p in old if p in new and not (old[p] - {"null"}) <= (new[p] | {"null"}) and new[p] != {"null"})
        added = sorted(p for p in new if p not in old)
        # 列表在假数据里是空的，真实返回里有项：项里的字段不算「多出来」
        added = [p for p in added if not any(p.startswith(q + "[]") for q in old if old[q] == {"list"} and f"{q}[]" not in old)]
        if missing or changed:
            bad += 1
            print(f"{rel}：和 {real[1]} 对不上，假数据可能过期了")
            for p in missing:
                print(f"  真实返回里没有了：{p}")
            for p in changed:
                print(f"  类型变了：{p} {'/'.join(sorted(old[p]))} → {'/'.join(sorted(new[p]))}")
        else:
            print(f"{rel}：和 {real[1]} 对得上")
        for p in added[:10]:
            print(f"  提醒：真实返回多了 {p}")
    sys.exit(1 if bad else 0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("save")
    s.add_argument("network")
    s.add_argument("url")
    s.add_argument("out")
    r = sub.add_parser("rules")
    r.add_argument("case")
    r.add_argument("--out", required=True)
    c = sub.add_parser("check")
    c.add_argument("path", nargs="?")
    a = ap.parse_args()
    {"save": cmd_save, "rules": cmd_rules, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
