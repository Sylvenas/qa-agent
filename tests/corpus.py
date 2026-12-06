#!/usr/bin/env python3
"""qa-agent 真实语料检查：用项目里以前 AI 执行留下的真实证据，检查 web.py promote 生成的候选检查是不是自洽。

  python3 tests/corpus.py <项目的 .qa-agent 目录>            # 例如 ~/work/app/.qa-agent
  python3 tests/corpus.py <项目> --json                       # 机器可读的结果
  python3 tests/corpus.py <项目> --only <录制路径里的一段>      # 只查名字含这一段的录制
  python3 tests/corpus.py <项目> --all-values                 # setup 值的检查也算上不随运行变的值（金额、类型…）
  python3 tests/corpus.py <项目> --keep                       # 留下临时项目（看生成的草稿）

对项目 replays/web/**/*.json 里 driver: playwright、recorded_from 写着「run <id>（AI 执行…」、来源 run 里有
<用例编号>.steps/ 的每条录制：在临时项目里用来源 run 的证据重新跑一遍 promote（项目目录只读，不写），然后查：

  a. promote 跑不通（退出码不为 0）                        → 脚本失败（退出码 1）
  b. setup 造出来、每次运行都会变的值（id、带运行编号的名字）在候选检查里写死了  → 发现：回放时新造的数据对不上
  c. 候选检查放回生成它的那次执行的证据上跑，自己都不过                      → 发现：生成出来就必定失败
     （对照查询 api(…) 也在这里查：请求体里不能有 expect.* 写法，方法、路径要对得上执行时补发的那个）
  d. 违反生成规则：等请求用地址片段（net.wait(_m, "/…/")），会认成同前缀的别的接口；要用 { method, path }  → 发现

b、c、d 是发现，打印出来，不算脚本失败。候选里看页面的行（page.）离线跑不了，跳过并计数。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

ENGINE = Path(__file__).resolve().parent.parent
WEB_PY = ENGINE / "scripts" / "web.py"
EVAL = Path(__file__).resolve().parent / "corpus_eval.mjs"
CAND_MARK = "候选（自动）"   # 同 scripts/web.py 的 CAND_MARK
FROM_RE = re.compile(r"run\s+(\S+?)（AI 执行")
STEP_RE = re.compile(r"""\bstep\(\s*["'`]([A-Za-z0-9_-]+)["'`]""")
ID_KEY = re.compile(r"(^|_)id$|^uuid$|Id$", re.I)
FRAG_WAIT = re.compile(r"""\bnet\.wait\(\s*\w+\s*,\s*["'`]""")


def load_json(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def find_recordings(q: Path, only: str | None) -> tuple[list[dict], list[dict]]:
    """能查的录制 [{ rec_file, rec, run, test }]，和跳过的 [{ rec_file, why }]。"""
    todo, skipped = [], []
    for f in sorted((q / "replays" / "web").rglob("*.json")):
        rel = str(f.relative_to(q))
        if only and only not in rel:
            continue
        rec = load_json(f)
        if not isinstance(rec, dict) or rec.get("driver") != "playwright":
            continue
        m = FROM_RE.search(str(rec.get("recorded_from") or ""))
        if not m:
            skipped.append({"rec_file": rel, "why": f"recorded_from 认不出来源 run：{rec.get('recorded_from')!r}"})
            continue
        run = m.group(1)
        run_json = load_json(q / "runs" / run / "run.json")
        if not run_json:
            skipped.append({"rec_file": rel, "why": f"来源 run {run} 没有 run.json"})
            continue
        tests = [t for t in run_json.get("tests") or [] if t.get("file") == rec.get("case")]
        if len(tests) != 1:
            skipped.append({"rec_file": rel, "why": f"来源 run {run} 的 run.json 里 file 是 {rec.get('case')} 的用例有 {len(tests)} 条，认不出用例编号"})
            continue
        test = tests[0].get("id")
        if not (q / "runs" / run / f"{test}.steps").is_dir():
            skipped.append({"rec_file": rel, "why": f"来源 run {run} 里没有 {test}.steps/（不是用 web.py step 执行的）"})
            continue
        todo.append({"rec_file": rel, "rec": rec, "run": run, "test": test})
    return todo, skipped


def make_temp_project(q: Path, runs: set[str]) -> Path:
    """临时项目：拷 config.yaml、tests/、data/（都小），runs/<id> 是一层符号链接（逐个文件链到真实 run 目录）。
    不直接链整个 run 目录：promote 会 mkdir 会话目录（.web），链整个目录可能在项目里建出东西来。"""
    root = Path(tempfile.mkdtemp(prefix="qa-corpus-"))
    t = root / ".qa-agent"
    t.mkdir()
    shutil.copy2(q / "config.yaml", t / "config.yaml")
    for d in ("tests", "data"):
        if (q / d).is_dir():
            shutil.copytree(q / d, t / d, symlinks=True)
    if (q / "local.yaml").exists():
        shutil.copy2(q / "local.yaml", t / "local.yaml")
    for run in runs:
        src = q / "runs" / run
        dst = t / "runs" / run
        dst.mkdir(parents=True)
        for x in src.iterdir():
            (dst / x.name).symlink_to(x.resolve())
    (t / "replays").mkdir()
    return t


def promote(t: Path, item: dict) -> tuple[int, str, Path]:
    rel = Path(item["rec_file"]).with_suffix("")          # replays/web/<功能>/<名字>
    pend = ",".join(str(p.get("step")) for p in item["rec"].get("pending") or [] if isinstance(p, dict) and p.get("step"))
    cmd = [sys.executable, str(WEB_PY), "promote", "--run", item["run"], "--test", item["test"], "--to", str(rel), "--pending", pend]
    env = {**os.environ, "QA_AGENT_PROJECT": str(t)}
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=t, timeout=120)
    spec = t / rel.parent / f"{rel.name}.spec.mjs"
    return p.returncode, (p.stdout + p.stderr).strip(), spec


def spec_steps(text: str) -> dict[str, list[str]]:
    marks = [(m.start(), m.group(1)) for m in STEP_RE.finditer(text)]
    out = {}
    for i, (pos, sid) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        out[sid] = text[pos:end].splitlines()
    return out


def code_of(line: str) -> str:
    """候选行去掉后面的「// 候选（自动）…」注释。"""
    return line.split("// " + CAND_MARK)[0].rstrip()


def scalars(v, path: str = ""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield from scalars(x, f"{path}.{k}" if path else str(k))
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from scalars(x, f"{path}[{i}]")
    elif v is not None and not isinstance(v, bool):
        yield path, v


def varies(path: str, v, run: str) -> bool:
    """每次运行都会变的 setup 值：id 类字段、带运行编号的、长数字。"""
    key = path.rsplit(".", 1)[-1].split("[")[0]
    s = str(v)
    return bool(ID_KEY.search(key)) or run in s or bool(re.fullmatch(r"\d{5,}", s))


def literal_hits(code: str, v) -> bool:
    s = str(v)
    if not s:
        return False
    esc = re.escape(s)
    if re.fullmatch(r"-?\d+(\.\d+)?", s):  # 数字：按词边界（字符串里的 "280" 也算）
        return bool(re.search(rf"(?<![\w.]){esc}(?![\w.])", code))
    return bool(re.search(rf"""(["'`]){esc}\1""", code))  # 字符串：整串在引号里


def check_one(t: Path, q: Path, item: dict, prefix: str, all_values: bool) -> dict:
    out = {"rec_file": item["rec_file"], "run": item["run"], "test": item["test"],
           "promote_ok": True, "candidates": 0, "page_skipped": 0, "self_fail": [], "setup_literals": [], "rule_breaks": [], "notes": [], "steps": {}}
    code, log, spec = promote(t, item)
    if code != 0 or not spec.exists():
        out["promote_ok"] = False
        out["promote_log"] = log[-1500:]
        return out
    out["spec"] = str(spec)
    run_dir = q / "runs" / item["run"]
    made = {}
    for f in (run_dir / f"{item['test']}.setup.json", run_dir / "setup.json"):
        if f.exists():
            made = load_json(f, {}) or {}
            break
    values = [(p, v) for p, v in scalars(made) if all_values or varies(p, v, item["run"])]
    eval_steps = []
    for sid, lines in spec_steps(spec.read_text(encoding="utf-8")).items():
        cand = [l for l in lines if CAND_MARK in l and not l.lstrip().startswith("//")]
        n_expect = sum(1 for l in cand if "TODO" not in l and "expect" in l)
        out["candidates"] += n_expect
        runnable = []
        for l in cand:
            c = code_of(l)
            if FRAG_WAIT.search(c):
                out["rule_breaks"].append({"step": sid, "line": c.strip()[:120], "why": "等请求用了地址片段，会认成同前缀的别的接口"})
            if "page." in c or "page.getBy" in c:
                out["page_skipped"] += 1
                continue
            runnable.append(c.strip())
            for p, v in values:
                if literal_hits(c, v):
                    out["setup_literals"].append({"step": sid, "value": str(v), "setup": p, "line": c.strip()[:120]})
        out["steps"][sid] = {"candidates": n_expect}
        if not runnable:
            continue
        base = run_dir / f"{item['test']}-{sid}"
        extra = load_json(base.with_name(base.name + ".extra.json"), {}) or {}
        eval_steps.append({"key": sid, "run": item["run"], "setup": made,
                           "returned": None if extra.get("error") else extra.get("result"),
                           "network": load_json(base.with_name(base.name + ".network.json"), []) or [],
                           "lines": runnable})
    if eval_steps:
        res = run_eval(t, prefix, eval_steps)
        if isinstance(res, str):
            out["eval_error"] = res
        else:
            for s in res:
                out["notes"] += [{"step": s["key"], "note": n} for n in s.get("notes") or []]
                for r in s["results"]:
                    if r.get("ok") is False:
                        out["self_fail"].append({"step": s["key"], "line": r["line"][:120], "error": r.get("error")})
                    elif r.get("skipped"):
                        out["self_fail"].append({"step": s["key"], "line": r["line"][:120], "error": "没跑：这一步前面声明的那行出错了"})
    return out


def run_eval(t: Path, prefix: str, steps: list[dict]):
    job = t.parent / f"eval-{os.getpid()}-{len(steps)}-{abs(hash(steps[0]['key']))}.json"
    job.write_text(json.dumps({"engine": str(ENGINE), "prefix": prefix, "steps": steps}, ensure_ascii=False), encoding="utf-8")
    p = subprocess.run([shutil.which("node") or "node", str(EVAL), str(job)], capture_output=True, text=True, timeout=120)
    line = next((l for l in p.stdout.splitlines() if l.startswith("CORPUS_RESULT ")), None)
    if not line:
        return f"node 没给结果：{(p.stdout + p.stderr)[-600:]}"
    return json.loads(line[len("CORPUS_RESULT "):])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="项目的 .qa-agent 目录（或它的上一层）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--all-values", action="store_true")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    q = Path(a.project).expanduser().resolve()
    if q.name != ".qa-agent" and (q / ".qa-agent" / "config.yaml").exists():
        q = q / ".qa-agent"
    if not (q / "config.yaml").exists():
        sys.exit(f"{q} 不是 qa-agent 项目（没有 config.yaml）")
    cfg = yaml.safe_load((q / "config.yaml").read_text(encoding="utf-8")) or {}
    prefix = (cfg.get("data") or {}).get("prefix") or "AI-QA"
    todo, skipped = find_recordings(q, a.only)
    t = make_temp_project(q, {x["run"] for x in todo})
    try:
        results = [check_one(t, q, x, prefix, a.all_values) for x in todo]
    finally:
        if not a.keep:
            shutil.rmtree(t.parent, ignore_errors=True)
    bad = [r for r in results if not r["promote_ok"]]
    if a.json:
        print(json.dumps({"project": str(q), "results": results, "skipped": skipped, "temp": str(t) if a.keep else None}, ensure_ascii=False, indent=2))
        sys.exit(1 if bad else 0)
    print(f"真实语料检查：{q}（{len(results)} 条录制，跳过 {len(skipped)} 条）")
    print(f"{'录制':<58} {'候选':>4} {'自洽失败':>6} {'写死的setup值':>10} {'违反规则':>6} {'看页面跳过':>8}")
    for r in results:
        if not r["promote_ok"]:
            print(f"{r['rec_file']:<58}  promote 失败")
            continue
        mark = "  ← 执行出错" if r.get("eval_error") else ""
        print(f"{r['rec_file']:<58} {r['candidates']:>4} {len(r['self_fail']):>6} {len(r['setup_literals']):>10} {len(r['rule_breaks']):>6} {r['page_skipped']:>8}{mark}")
    tot = lambda k: sum(len(r[k]) if isinstance(r[k], list) else r[k] for r in results if r["promote_ok"])  # noqa: E731
    print(f"\n合计：候选 {tot('candidates')} 条，自洽失败 {tot('self_fail')} 条，写死的 setup 值 {tot('setup_literals')} 处，违反生成规则 {tot('rule_breaks')} 处，看页面的候选跳过 {tot('page_skipped')} 条")
    for r in bad:
        print(f"\n✗ promote 失败：{r['rec_file']}（run {r['run']} {r['test']}）\n  {r.get('promote_log', '')[-600:]}")
    for r in results:
        if r.get("eval_error"):
            print(f"\n✗ 执行候选出错：{r['rec_file']}\n  {r['eval_error']}")
        if r["self_fail"]:
            print(f"\n● 自洽失败：{r['rec_file']}（run {r['run']} {r['test']}）")
            for x in r["self_fail"]:
                print(f"  {x['step']}  {x['line']}\n        原因：{(x['error'] or '')[:300]}")
        for x in r["notes"]:
            print(f"\n○ 说明：{r['rec_file']} {x['step']}：{x['note']}")
        if r["rule_breaks"]:
            print(f"\n● 违反生成规则：{r['rec_file']}（run {r['run']} {r['test']}）")
            for x in r["rule_breaks"]:
                print(f"  {x['step']}  {x['line']}\n        {x['why']}")
        if r["setup_literals"]:
            print(f"\n● setup 值写死：{r['rec_file']}（run {r['run']} {r['test']}）")
            for x in r["setup_literals"]:
                print(f"  {x['step']}  {x['setup']} = {x['value']!r}  在：{x['line']}")
    if skipped:
        print("\n跳过：")
        for s in skipped:
            print(f"  {s['rec_file']}：{s['why']}")
    if a.keep:
        print(f"\n临时项目留在 {t}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
