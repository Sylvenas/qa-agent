#!/usr/bin/env python3
"""测试数据的造和清（命令行）。通用部分在引擎的 executors/web/data.mjs，每类数据怎么造、查、删在项目的造数接口
（config.yaml 的 data.adapter）。这里生成作业交给网页的执行工具（默认 Playwright），用角色的登录态。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/data.py setup <用例.yaml> --run <id> [--test t1]   按用例的 setup 造数据，打印造出来的（as → 编号、名字）
  python3 ~/.claude/skills/qa-agent/scripts/data.py teardown <用例.yaml> --run <id>            删掉本次运行造的、用例 teardown 和 setup 列出的那几类数据
                                                                                         带 --test t1 只删账本里记在 t1 名下的（几条用例先一起造数、再逐条清理时用），
                                                                                         认不出是谁的留给最后不带 --test 的那次
  python3 ~/.claude/skills/qa-agent/scripts/data.py teardown --kinds <类型,类型> --run <id>
  python3 ~/.claude/skills/qa-agent/scripts/data.py sweep [--dry-run]                          兜底清扫：自己造的（运行编号里是自己的标识）、运行日期早于今天的测试数据
  python3 ~/.claude/skills/qa-agent/scripts/data.py find <类型> <关键字>
  python3 ~/.claude/skills/qa-agent/scripts/data.py rm <类型> "<完整名字>"                      只删前缀开头的

能造和删的类型见项目 config.yaml 的 data.kinds。名字一律是「<前缀> <运行编号> <label>」，清理按这个前缀认。
每次造、删都记在 runs/<id>/data.json，report.py 据此写报告的「测试数据」一节。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay import QA, browser_job, login_fields, role_ids  # noqa: E402
import qa_common  # noqa: E402

RUNTIME = qa_common.ENGINE / "executors" / "web" / "data.mjs"


def case_of(path: str) -> dict:
    p = Path(path)
    if not p.is_absolute() and not p.exists():
        p = QA / path
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def kinds_of(case: dict) -> list[str]:
    """用例要清理的类型：teardown 列的，加上 setup 造的。"""
    out = list(case.get("teardown") or [])
    for s in case.get("setup") or []:
        if isinstance(s, dict) and s.get("make") and s["make"] not in out:
            out.append(s["make"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["setup", "teardown", "sweep", "find", "rm"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--run", help="运行编号，如 20261130-08（setup、teardown 必填）")
    ap.add_argument("--test", help="用例编号，如 t1，记进账里")
    ap.add_argument("--kinds", help="teardown / sweep 只管这几类，逗号分隔")
    ap.add_argument("--role", help="用哪个角色的登录态，默认 config.yaml 的 defaults.role")
    ap.add_argument("--dry-run", action="store_true", help="sweep 只列出会删的，不删")
    ap.add_argument("--before", help="sweep 删名字里运行日期早于这天的（YYYYMMDD），默认今天")
    ap.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()

    cfg = qa_common.config(QA)
    dc = qa_common.data_conf(cfg)
    KINDS = list(dc["kinds"])
    if not dc["adapter"] or not KINDS:
        sys.exit("项目 config.yaml 的 data.adapter 或 data.kinds 是空的：这个项目还没有造数接口。要造数先在 data/adapter.mjs 写每类数据怎么造、查、删（模板里有例子），类型写进 data.kinds")
    adapter = (QA / dc["adapter"]).resolve()
    if not adapter.exists():
        sys.exit(f"造数接口 {adapter} 不存在")
    role = a.role or (cfg.get("defaults") or {}).get("role")
    job: dict = {"cmd": a.cmd, "base": cfg["env"]["web"].rstrip("/"), "home": cfg["env"].get("home", "/"), "test": a.test,
                 "identity": cfg.get("identity"), "adapter": str(adapter), "prefix": dc["prefix"], "user": qa_common.user_tag(QA)}

    if a.cmd in ("setup", "teardown"):
        if not a.run:
            sys.exit(f"{a.cmd} 要写 --run <运行编号>")
        job["runId"] = a.run
        run_dir = QA / "runs" / a.run
    else:
        job["runId"] = dt.date.today().strftime("%Y%m%d") + "-00-" + qa_common.user_tag(QA)  # sweep / find / rm 不造数据，只是占位
        run_dir = QA / "runs" / "_data"

    if a.cmd == "setup":
        if len(a.args) != 1:
            sys.exit("setup 要给一个用例文件")
        case = case_of(a.args[0])
        items = case.get("setup") or []
        if not items:
            sys.exit("这条用例没有 setup")
        role = case.get("role") if isinstance(case.get("role"), str) and not a.role else role
        job["items"] = items
    elif a.cmd == "teardown":
        if a.kinds:
            job["kinds"] = [k.strip() for k in a.kinds.split(",") if k.strip()]
        elif len(a.args) == 1:
            case = case_of(a.args[0])
            job["kinds"] = kinds_of(case)
            role = case.get("role") if isinstance(case.get("role"), str) and not a.role else role
        else:
            sys.exit("teardown 要给用例文件，或 --kinds")
        bad = [k for k in job["kinds"] if k not in KINDS]
        if bad or not job["kinds"]:
            sys.exit(f"不能清理的类型：{bad or '（空）'}；能清理的：{'、'.join(KINDS)}")
    elif a.cmd == "sweep":
        job["kinds"] = [k.strip() for k in a.kinds.split(",")] if a.kinds else KINDS
        job["dryRun"] = a.dry_run
        if a.before:
            job["beforeDay"] = a.before
    elif a.cmd in ("find", "rm"):
        if len(a.args) != 2 or a.args[0] not in KINDS:
            sys.exit(f"{a.cmd} <类型> <{'关键字' if a.cmd == 'find' else '完整名字'}>；类型：{'、'.join(KINDS)}")
        job["kind"] = a.args[0]
        job["keyword" if a.cmd == "find" else "name"] = a.args[1]

    run_dir.mkdir(parents=True, exist_ok=True)
    job["runDir"] = str(run_dir)
    job["profileId"], job["expectEmail"] = role_ids(role)
    job.update(login_fields(cfg, role))
    res = browser_job(run_dir, f"data-{a.cmd}-{dt.datetime.now():%H%M%S}", "cli", job, a.timeout, runtime=RUNTIME)
    if res is None:
        sys.exit(f"浏览器没有返回结果，日志在 {run_dir / '.jobs'}")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    failed = not res.get("ok") or res.get("failed") or res.get("left")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
