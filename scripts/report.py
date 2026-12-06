#!/usr/bin/env python3
"""把 runs/<run-id>/run.json 写成给人看的 runs/<run-id>/报告.md。模板和每节写什么见引擎的 docs/report-template.md。

  python3 ~/.claude/skills/qa-agent/scripts/report.py 20261129-01      # 在项目目录里跑；也可以写 runs/<id>、.qa-agent/runs/<id> 或 run.json 的路径

AI 执行的运行：AI 先把结论、问题、没测完的、待拍板、阶段用时、知识变化写进 run.json，再跑这个脚本。
回放：replay.py 跑完会自动调用，不需要 AI。
AI 执行的用例，结果按失败那一步在用例里的写法重新判（见引擎的 docs/tests.md「失败的步骤怎么算」）：
写了 bug 的是「已知 bug 仍在」，只写了 conflict 的是「待拍板」，只有「现状」依据的是「行为变了」，其余是「失败」。
只打印提醒，不拦着：失败的用例没有对应问题、待拍板的用例没有对应的待拍板、问题指向了只写 conflict 的失败步骤、P2 超过 5 条。
问题和待拍板用 steps（如 ["t3-s7"]）写是在哪一步看到的；同一条用例里别的步骤顺带看到的问题，指向它自己那一步就行。
"""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

QA = qa_common.project()
VERDICT = {
    "pass": "通过", "fail": "失败", "blocked": "卡住", "untested": "未测",
    "miss": "回放找不到目标", "error": "出错", "env": "环境问题", "stale": "录制过期",
    "flaky": "不稳定", "known-bug": "已知 bug 仍在", "fixed?": "已知 bug 可能已修",
    "decision": "待拍板", "changed": "行为变了",
    "pending": "待拍板仍在", "resolved?": "待拍板的那步过了",
}
# 头条的计数：没列出的结论都算「失败」
BUCKET = {"pass": "通过", "decision": "待拍板", "blocked": "卡住", "env": "卡住", "untested": "未测",
          "known-bug": "已知 bug 仍在", "changed": "行为变了", "pending": "待拍板", "resolved?": "待拍板"}
STEP_ID = re.compile(r"^s(\d+)$")
STEP_REF = re.compile(r"^(.+?)-(s(\d+)\w*)$")  # 问题、待拍板里引用的步骤：t3-s7
TAKEOVER = {
    "miss": "AI 从这一步接手；页面改了就更新录制",
    "fail": "AI 按用例从失败那步执行一遍，确认是退化还是录制写错",
    "stale": "用例改过，AI 重新执行并录制",
    "flaky": "录制不稳，AI 修录制",
    "fixed?": "AI 确认已知 bug 是否已修",
    "resolved?": "AI 确认待拍板的那步是不是已经按预期改了，告诉用户可以去掉待拍板",
    "error": "先看出错原因（录制写错 / 回放器问题 / 清理失败）",
    "env": "人先处理环境（登录、账号、数据），再重跑",
}


@functools.lru_cache(maxsize=None)
def case_data(rel: str) -> dict:
    try:
        data = yaml.safe_load((QA / rel).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def case_name(rel: str) -> str:
    return case_data(rel).get("name", rel)


def step_kind(case_step) -> str:
    """失败的那一步在用例里怎么写的，决定它算哪种结果。"""
    if not isinstance(case_step, dict):
        return "fail"
    if case_step.get("bug"):
        return "known-bug"
    if case_step.get("conflict"):
        return "decision"
    basis = case_step.get("basis")
    if (basis if isinstance(basis, list) else [basis]) == ["现状"]:
        return "changed"
    return "fail"


def judge(t: dict, mode: str) -> str:
    """AI 执行的失败用例，按失败步骤的写法重新判；有一步是真失败就算失败。回放的结论由 replay.py 定，不改。"""
    v = t["verdict"]
    if mode == "replay" or v != "fail" or (t.get("failure_class") or "bug") != "bug":
        return v
    steps = case_data(t["file"]).get("steps") or []
    kinds = []
    for s in t.get("steps") or []:
        if s.get("verdict") != "fail":
            continue
        m = STEP_ID.match(str(s.get("id", "")))
        n = int(m.group(1)) if m else 0
        kinds.append(step_kind(steps[n - 1]) if 0 < n <= len(steps) else "fail")
    return next((k for k in ("fail", "changed", "decision", "known-bug") if k in kinds), v)


def replay_decisions(tests: list[dict]) -> list[dict]:
    """回放：待拍板仍在的每一步一条，问题取录制 pending 里的 decision。"""
    out = []
    for t in tests:
        if t.get("verdict") != "pending":
            continue
        try:
            rec = json.loads((QA / t["replay"]).read_text(encoding="utf-8"))
        except (OSError, KeyError, json.JSONDecodeError):
            rec = {}
        ask = {p.get("step"): p.get("decision") for p in rec.get("pending") or [] if isinstance(p, dict)}
        for s in t.get("steps") or []:
            if s.get("verdict") == "pending":
                current = str(s.get("detail") or "").split("\n")[0]
                out.append({"id": len(out) + 1, "owner": "PM", "question": ask.get(s.get("id")) or "见用例这一步的 conflict",
                            "current": f"回放仍失败在这一步：{current}", "steps": [f"{t['id']}-{s.get('id')}"]})
    return out


def fmt_secs(s: float) -> str:
    s = int(round(s))
    return f"{s // 60} 分 {s % 60:02d} 秒" if s >= 60 else f"{s} 秒"


def cell(text) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def refs_of(x: dict) -> str:
    """问题、待拍板关联到哪：steps 写全（t3-s7），只写了 tests 的用例补在后面。"""
    steps = [str(r) for r in x.get("steps") or []]
    tests = [t for t in x.get("tests") or [] if not any(r.startswith(f"{t}-") for r in steps)]
    return "、".join(steps + tests)


def evidence_of(t: dict) -> list[str]:
    bad = next((s for s in t.get("steps", []) if s.get("verdict") not in ("pass", None)), None)
    steps = [bad] if bad else t.get("steps", [])[-1:]
    out = []
    for s in steps:
        out += [e for e in s.get("evidence") or [] if e.endswith(".png")]
    return out[:2]


def render(run_dir: Path) -> tuple[str, list[str]]:
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    cfg = qa_common.config(QA)
    mode = run.get("mode", "ai")
    tests = run.get("tests", [])
    findings = run.get("findings") or []
    warnings: list[str] = []

    names = {t["id"]: case_name(t["file"]) for t in tests}
    prefixes = sorted({n.split("：")[0] for n in names.values()})
    title = run.get("title") or ("、".join(prefixes) if len(prefixes) <= 2 else "测试")
    # 回放的编号带目录前缀，同一个目录时去掉，表格好读
    dirs = {t["id"].split("--")[0] for t in tests if "--" in t["id"]}
    short = (lambda i: i.split("--", 1)[1]) if len(dirs) == 1 and all("--" in t["id"] for t in tests) else (lambda i: i)
    jv = {t["id"]: judge(t, mode) for t in tests}
    counts = dict.fromkeys(["通过", "失败", "待拍板", "卡住", "未测", "已知 bug 仍在", "行为变了"], 0)
    for t in tests:
        counts[BUCKET.get(jv[t["id"]], "失败")] += 1
    sev = {p: sum(f.get("severity") == p for f in findings) for p in ("P0", "P1", "P2")}
    decisions = run.get("decisions") or []
    if mode == "replay" and not decisions:
        decisions = replay_decisions(tests)  # 回放时待拍板仍在的步骤，从录制的 pending 里取问题

    started = dt.datetime.fromisoformat(run["started"]) if run.get("started") else None
    finished = dt.datetime.fromisoformat(run["finished"]) if run.get("finished") else None
    total = fmt_secs((finished - started).total_seconds()) if started and finished else "—"

    lines = [f"# {title} 测试报告 · run {run['id']}", ""]
    summary = run.get("summary")
    if not summary and mode == "replay":
        bad = [t for t in tests if t["verdict"] not in ("pass", "known-bug", "pending")]
        n_pend = sum(t["verdict"] == "pending" for t in tests)
        n_known = sum(t["verdict"] == "known-bug" for t in tests)
        held = "、".join(x for x in (f"{n_pend} 条待拍板仍在" if n_pend else "", f"{n_known} 条已知 bug 仍在" if n_known else "") if x)
        if bad:
            summary = f"回放有 {len(bad)} 条没通过，要 AI 接手核实（见「要 AI 接手的」）。" + (f"另有 {held}。" if held else "")
        elif held:
            see = "、".join(x for x in ("「待拍板」" if n_pend else "", "「问题」" if n_known else "") if x)
            summary = f"回放没有新问题：{len(tests) - n_pend - n_known} 条通过，{held}（别的步骤都过了，见{see}）。"
        else:
            summary = "回放全部通过。"
        if run.get("stopped"):
            summary += f" 中途停止：{run['stopped']}"
    tally = " / ".join(f"{k} {counts[k]}" for k in counts if k in ("通过", "失败", "待拍板", "卡住", "未测") or counts[k])
    judged = [s.get("verdict") for t in tests for s in t.get("steps") or [] if s.get("verdict") in ("pass", "fail")]
    expects = f"；预期 {len(judged)} 条，通过 {judged.count('pass')} 条" if judged and mode != "replay" else ""
    lines += [f"> **结论**：{summary or '（AI 还没写结论）'}",
              f"> 用例 {len(tests)} 条：{tally}{expects}。"
              f"问题 P0 {sev['P0']} / P1 {sev['P1']} / P2 {sev['P2']}，待拍板 {len(decisions)} 件。"
              f"执行方式：{'回放（不调模型）' if mode == 'replay' else 'AI 执行'}；总用时 {total}。", ""]
    if (run_dir / "结果图.html").exists():  # scope.py draw --result 画的
        lines[-1:-1] = ["> 范围和结果：[结果图.html](结果图.html)" + ("、[范围图.html](范围图.html)" if (run_dir / "范围图.html").exists() else "")]

    # 环境
    ids = sorted({t.get("identity") for t in tests if t.get("identity")})
    roles = sorted({t.get("role") for t in tests if t.get("role")})
    deployed = run.get("deployed") or {}
    branches = "、".join(f"{k} {v['branch']}" for k, v in qa_common.code_repos(cfg, QA).items())
    code = "、".join(f"{k}@{v}" for k, v in deployed.items()) or (f"没记录，按 config.yaml 的 code 分支（{branches}）近似" if branches else "没配代码仓库")
    if isinstance(run.get("cleanup"), str):
        cleanup = run["cleanup"]
    else:
        items = [(t, c) for t in tests for c in t.get("cleanup") or []]
        others = [f"{short(t['id'])} {c.get('what')}：{c.get('result')}" for t, c in items if c.get("result") != "unchanged"]
        if not items:
            cleanup = "没有改数据"
        elif not others:
            cleanup = "改过的数据都在用例里自己改回了原值，清理时核对一致，无需还原"
        else:
            cleanup = "；".join(others) + "；其余一致"
    lines += ["## 环境",
              f"- 测试环境：{cfg['env']['web']}；代码版本：{code}",
              f"- 账号：{'、'.join(roles) or '—'}" + (f"（登录核对：{'；'.join(ids)}）" if ids else ""),
              f"- 改过的数据：{cleanup}"]
    # 测试数据：scripts/data.py / executors/ego/data.mjs 的记账（runs/<id>/data.json）
    led_path = run_dir / "data.json"
    if led_path.exists():
        led = json.loads(led_path.read_text(encoding="utf-8"))
        items = led.get("items") or []
        made = [x for x in items if x.get("by")]
        gone = [x for x in items if x.get("removed")]
        left = [x for x in items if not x.get("removed")]
        line = f"- 测试数据：造了 {len(made)} 条，删了 {len(gone)} 条（含界面上建、按运行编号清掉的）"
        if left:
            line += "；**没删掉 " + str(len(left)) + " 条**：" + "；".join(f"{x['kind']}「{x.get('name')}」{('（' + x['error'] + '）') if x.get('error') else ''}" for x in left)
            warnings.append(f"测试数据有 {len(left)} 条没删掉，跑 {qa_common.cmd('data.py')} teardown --kinds <类型> --run {run['id']}，删不掉的写进「没测完的」交给人处理")
        lines.append(line)
    lines.append("")

    # 用例
    lines += ["## 用例", "| 编号 | 用例 | 结果 | 说明 | 证据 |", "|---|---|---|---|---|"]
    for t in tests:
        bad = next((s for s in t.get("steps", []) if s.get("verdict") not in ("pass", None)), None)
        note = t.get("note") or t.get("detail") or (bad and (bad.get("detail") or bad.get("note"))) or ""
        if not note and t.get("failure_class"):
            note = f"失败类别 {t['failure_class']}"
        mocks = [str(m.get("name") or m.get("url")) for m in case_data(t["file"]).get("mock") or [] if isinstance(m, dict)]
        if mocks:  # 接口用了假数据的用例只判前端
            note = f"（接口用了假数据：{'、'.join(mocks)}；只判前端）" + note
        ev = " ".join(f"[{e}]({e})" for e in evidence_of(t))
        extra = f"（{t['seconds']} 秒）" if mode == "replay" and "seconds" in t else ""
        lines.append(f"| {short(t['id'])} | {cell(names[t['id']])} | {VERDICT.get(jv[t['id']], jv[t['id']])}{extra} | {cell(note)[:300]} | {ev} |")
    lines.append("")

    # 问题
    lines += ["## 问题"]
    if findings:
        for i, f in enumerate(findings, 1):
            lines += [f"### #{f.get('id', i)} [{f.get('severity', '?')}] {f.get('title', '')}",
                      f"- 场景：{f.get('scenario', '')}",
                      f"- 结果：{f.get('result', '')}",
                      f"- 触发条件：{f.get('trigger', '')}",
                      f"- 关联用例：{refs_of(f) or '—'}；状态：{f.get('status', '新发现')}"
                      + (f"；知识记录：`{f['record']}`" if f.get("record") else "")]
            evs = f.get("evidence") or []
            if evs:
                lines.append("- 证据：" + " ".join(f"[{e}]({e})" for e in evs))
                if evs[0].endswith(".png"):
                    lines += ["", f"  ![{evs[0]}]({evs[0]})"]
            lines.append("")
    elif mode == "replay":
        known = [t for t in tests if t["verdict"] == "known-bug"]
        pend = [t for t in tests if t["verdict"] == "pending"]
        lines += ["回放只给结论，不判断新问题；没通过的由 AI 核实后再补问题。" + ("已知 bug 仍在的：" + "；".join(f"{t['id']}：{t.get('detail')}" for t in known) if known else "")
                  + ("待拍板仍在的（别的步骤都过了）：" + "；".join(f"{t['id']}：{t.get('detail')}" for t in pend) if pend else ""), ""]
    else:
        lines += ["无", ""]

    if mode == "replay":
        todo = [t for t in tests if t["verdict"] in TAKEOVER]
        lines += ["## 要 AI 接手的"]
        if todo:
            lines += ["| 用例 | 结论 | 卡在哪 | 怎么接手 | 证据 |", "|---|---|---|---|---|"]
            for t in todo:
                ev = " ".join(f"[{e}]({e})" for e in evidence_of(t))
                lines.append(f"| {short(t['id'])} | {VERDICT.get(t['verdict'])} | {cell(t.get('detail'))[:300]} | {TAKEOVER[t['verdict']]} | {ev} |")
        else:
            lines.append("无")
        lines.append("")

    # 没测完的
    nc = list(run.get("not_covered") or [])
    listed = {x.get("test") for x in nc}
    for t in tests:
        if t["verdict"] in ("blocked", "untested") and t["id"] not in listed:
            bad = next((s for s in t.get("steps", []) if s.get("verdict") != "pass"), {})
            nc.append({"test": t["id"], "state": VERDICT[t["verdict"]], "need": bad.get("note") or t.get("detail") or ""})
    lines += ["## 没测完的"]
    if nc:
        lines += ["| 用例 | 卡住 / 未测 | 缺什么 / 交给谁做什么 |", "|---|---|---|"]
        lines += [f"| {x.get('test')} | {x.get('state')} | {cell(x.get('need'))} |" for x in nc]
    else:
        lines.append("无")
    lines.append("")

    lines += ["## 待拍板"]
    if decisions:
        lines += ["| # | 等谁定 | 问题 | 现在的行为 | 用例 |", "|---|---|---|---|---|"]
        lines += [f"| {d.get('id', i)} | {cell(d.get('owner'))} | {cell(d.get('question'))} | {cell(d.get('current'))} | {refs_of(d) or '—'} |"
                  for i, d in enumerate(decisions, 1)]
    else:
        lines.append("无")
    lines.append("")

    lines += ["## 知识变化"]
    kc = run.get("knowledge_changes")
    if kc:
        lines += [f"- {c}" for c in kc]
        lines.append(f"- 候选记录等你确认：`{qa_common.cmd('knowledge.py')} approve <记录>`，或看 `git diff .qa-agent/knowledge`。")
    else:
        lines.append("无" if mode == "replay" else "还没跑 knowledge.py apply")
    lines.append("")

    lines += ["## 用时"]
    phases = run.get("phases")
    if phases:
        lines += ["| 阶段 | 用时 |", "|---|---|"] + [f"| {cell(p['name'])} | {fmt_secs(p['seconds'])} |" for p in phases]
    elif mode == "replay":
        lines += ["| 用例 | 用时 |", "|---|---|"] + [f"| {short(t['id'])} | {t.get('seconds')} 秒 |" for t in tests]
    lines += ["", f"总用时 {total}" + (f"（{started:%H:%M:%S} → {finished:%H:%M:%S}）" if started and finished else ""), ""]

    # 提醒（不拦着）
    if mode != "replay":
        by_id = {t["id"]: t for t in tests}

        def step_info(ref: str):
            """t3-s7 → (用例编号, 这一步的执行结果, 这一步在用例里算哪种失败)；对不上返回 None。"""
            m = STEP_REF.match(str(ref))
            t = m and by_id.get(m.group(1))
            res = t and next((x for x in t.get("steps") or [] if x.get("id") == m.group(2)), None)
            if not res:
                return None
            steps = case_data(t["file"]).get("steps") or []
            n = int(m.group(3))
            return m.group(1), res, step_kind(steps[n - 1]) if 0 < n <= len(steps) else "fail"

        def linked(items: list, what: str) -> set:
            out = set()
            for x in items:
                refs = x.get("steps") or []
                for ref in refs:
                    info = step_info(ref)
                    if not info:
                        warnings.append(f"{what} #{x.get('id')} 的 steps 里 {ref} 对不上 run.json 里的步骤（写成 t3-s7）")
                        continue
                    out.add(info[0])
                    if what == "问题" and info[1].get("verdict") == "fail" and info[2] == "decision":
                        warnings.append(f"问题 #{x.get('id')} 指向 {ref}：那一步失败了、只写了 conflict，按用例规则算待拍板，不记问题；用户确认是 bug 后先在那一步写 bug，再记问题")
                for tid in x.get("tests") or []:
                    out.add(tid)
                    if what == "问题" and jv.get(tid) == "decision" and not any(str(r).startswith(f"{tid}-") for r in refs):
                        warnings.append(f"问题 #{x.get('id')} 关联了待拍板的用例 {tid}，没写是在哪一步看到的：补 steps（如 [\"{tid}-s5\"]）。别的步骤顺带看到的问题照常记，不受待拍板影响")
            return out

        covered = linked(findings, "问题")
        decided = linked(decisions, "待拍板")
        for t in tests:
            v, i = jv[t["id"]], t["id"]
            if v == "fail" and (t.get("failure_class") or "bug") == "bug" and i not in covered:
                warnings.append(f"{i} 失败了，但「问题」里没有关联它的一条")
            elif v == "decision" and i not in decided:
                warnings.append(f"{i} 失败在只写了 conflict 的步骤，算待拍板，但「待拍板」里没有关联它的一条（decisions 的 steps）")
            elif v == "changed" and i not in covered | decided:
                warnings.append(f"{i} 失败的步骤只有「现状」依据，算「行为变了」：先确认是不是有意改的，写进问题或待拍板")
    if sev["P2"] > 5:
        warnings.append(f"P2 有 {sev['P2']} 条，超过 5 条，只留风险最高的")
    for f in findings:
        for e in f.get("evidence") or []:
            if not (run_dir / e).exists():
                warnings.append(f"问题 #{f.get('id')} 引用的证据 {e} 不在 run 目录里")
    return "\n".join(lines), warnings


def run_dir_of(raw: str) -> Path:
    """run 编号、runs/<id>、.qa-agent/runs/<id>、run.json 都认；相对路径先按当前目录找，再按 .qa-agent 找。"""
    p = Path(raw)
    if p.name == "run.json":
        p = p.parent
    for c in ([p] if p.is_absolute() else [Path.cwd() / p, QA / p, QA / "runs" / p]):
        if (c / "run.json").exists():
            return c.resolve()
    return p if p.is_absolute() else QA / p


def write_report(run_dir: Path) -> Path:
    text, warnings = render(run_dir)
    out = run_dir / "报告.md"
    out.write_text(text, encoding="utf-8")
    for w in warnings:
        print(f"⚠ {w}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", help="run 编号，或 runs/<id> 目录、run.json 的路径（相对当前目录或 .qa-agent）")
    args = ap.parse_args()
    d = run_dir_of(args.run)
    if not (d / "run.json").exists():
        sys.exit(f"{d} 里没有 run.json")
    print(write_report(d))


if __name__ == "__main__":
    main()
