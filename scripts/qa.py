#!/usr/bin/env python3
"""给 AI 用的小工具。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/qa.py env        打印 JSON：引擎和项目的路径、测试环境地址、登录核对（identity）、造数配置。
                                                            网页用例用 web.py 开会话、每步取证（executors/playwright/README.md），不用自己贴这份
  python3 ~/.claude/skills/qa-agent/scripts/qa.py run-id     领一个新的运行编号（YYYYMMDD-NN-<个人标识>），建好 runs/<编号>/ 并打印
  python3 ~/.claude/skills/qa-agent/scripts/qa.py brief --run <编号> --test t1 --case tests/web/<功能>/<用例>.yaml
                                                            打印交给核对 agent 的完整说明（每步的预期、证据文件、判定规则、回答格式）。
                                                            一条用例执行完就交出去在后台核对，接着执行下一条，不用等全部执行完
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402


def brief(qa: Path, cfg: dict, run: str, test: str, case_arg: str) -> str:
    """交给核对 agent 的说明：只看证据，每条预期给结论。核对员拿到这段就能开始，不用再读引擎文档。"""
    import yaml
    run_dir = qa / (cfg.get("runs_dir") or "runs") / run
    if not run_dir.is_dir():
        sys.exit(f"没有运行目录 {run_dir}")
    case_file = Path(case_arg)
    case_file = case_file if case_file.is_absolute() else qa / case_file
    if not case_file.exists():
        sys.exit(f"没有用例 {case_file}")
    case = yaml.safe_load(case_file.read_text(encoding="utf-8")) or {}
    prefix = qa_common.data_conf(cfg)["prefix"]
    lines = [
        "你是 qa-agent 的核对员：只看证据，判断下面这条用例每一步的预期成不成立。不要打开浏览器、不调接口、不改任何文件。中文回答。",
        "",
        f"项目：{qa}",
        f"用例：{case_file.relative_to(qa) if case_file.is_relative_to(qa) else case_file}（{case.get('name') or ''}）",
        f"证据目录：{run_dir}",
        f"用例里的 {{{{run}}}} 是运行编号 {run}，界面上的名字是「{prefix} {run} …」。",
    ]
    setup = run_dir / f"{test}.setup.json"
    if setup.exists():
        lines.append(f"执行前造的数据（setup）：{setup.name}；用例里的 {{{{<as>.<字段>}}}}（如 {{{{g.name}}}}）是它里面的值。")
    lines += ["", "每一步："]
    missing = []
    for i, st in enumerate([x for x in case.get("steps") or [] if isinstance(x, dict)], 1):
        sid = f"s{i}"
        ev = sorted(f.name for f in run_dir.glob(f"{test}-{sid}.*"))
        if not ev:
            missing.append(sid)
        exp = st.get("expect")
        exp = "；".join(map(str, exp)) if isinstance(exp, list) else (exp or "（没有预期，只是操作）")
        lines.append(f"- {sid} 做：{st.get('do')}")
        lines.append(f"     预期：{exp}")
        basis = "、".join(map(str, st["basis"])) if isinstance(st.get("basis"), list) else st.get("basis")
        extra = [f"依据：{basis}" if basis else "", f"代码现在的做法（conflict）：{st['conflict']}" if st.get("conflict") else "",
                 f"已知问题：{st['bug']}" if st.get("bug") else ""]
        if any(extra):
            lines.append("     " + "；".join(x for x in extra if x))
        lines.append(f"     证据：{'、'.join(ev) if ev else '（没有）'}")
    lines += [
        "",
        "判定规则：",
        "1. 每一步的预期给「通过」「不通过」或「证据不全」，写依据：哪个文件里看到了什么（截图看界面，network.json 看请求和返回，state.json 看弹窗、表单字段的值、报错、提示条，extra.json 看脚本返回值）。一条预期里有几个结论的逐个判，有一个不成立就是不通过。",
        "2. state.json 里 settle.settled 为 false 的那一步，整步判「证据不全」。",
        "3. 「没发某个请求」：network.json 里要有对照请求（control 为 true）、而且没有那个请求，才算通过；没有对照请求判「证据不全」。",
        "4. 截图只是这一步结束时的样子；中间状态、别的页签看不到的判「证据不全」，不要猜。",
        "5. 预期没有说的不扣分；但看到明显的问题（报错、提示语不通、数据不对），另起一段「另外看到」写出来，带证据文件。",
        "",
        "回答格式（每步一行，最后一行合计）：",
        "s1 通过｜不通过｜证据不全 —— 依据",
        "…",
        "合计：通过 N，不通过 N，证据不全 N",
    ]
    if missing:
        lines.insert(0, f"⚠ 这几步没有证据文件：{'、'.join(missing)}（没执行，或编号对不上）。先补齐再核对。\n")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["env", "run-id", "brief"])
    ap.add_argument("--run")
    ap.add_argument("--test")
    ap.add_argument("--case")
    a = ap.parse_args()
    qa = qa_common.project()
    cfg = qa_common.config(qa)
    if a.cmd == "brief":
        if not (a.run and a.test and a.case):
            sys.exit("brief 要 --run <编号> --test <用例编号> --case <用例文件>")
        print(brief(qa, cfg, a.run, a.test, a.case))
        return
    if a.cmd == "env":
        dc = qa_common.data_conf(cfg)
        print(json.dumps({
            "engine": str(qa_common.ENGINE),
            "project": str(qa),
            "format": cfg.get("format"),
            "web": ((cfg.get("env") or {}).get("web") or "").rstrip("/"),
            "identity": cfg.get("identity"),
            "login": cfg.get("login"),
            "python": sys.executable,
            "defaultRole": (cfg.get("defaults") or {}).get("role"),
            "user": qa_common.user_tag(qa),
            "executor": qa_common.web_executor(cfg),
            "hosts": qa_common.env_hosts(cfg),
            "data": {"prefix": dc["prefix"], "adapter": str((qa / dc["adapter"]).resolve()) if dc["adapter"] else None, "kinds": dc["kinds"]},
            "targets": cfg.get("targets") or {},
        }, ensure_ascii=False, indent=2))
    else:
        runs = qa / (cfg.get("runs_dir") or "runs")
        rid = qa_common.new_run_id(qa, runs)
        (runs / rid).mkdir(parents=True)
        print(rid)

if __name__ == "__main__":
    main()
