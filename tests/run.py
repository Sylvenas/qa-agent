#!/usr/bin/env python3
"""qa-agent 引擎的回归测试：改了引擎（scripts/、executors/）之后、交付之前跑一遍。

  python3 tests/run.py                  全部（约 1 分钟；端到端回放和取证要引擎的 Playwright 已装好）
  python3 tests/run.py --quick          不开浏览器的那部分（几秒钟）：promote、lint、报告、回放判定、造数账本
  python3 tests/run.py --show-known     已知问题也当普通测试跑，看每条为什么失败
  python3 tests/run.py --corpus <项目的 .qa-agent>   另外拿这个项目前几轮的真实证据查 promote（只读项目，见 corpus.py）

已知问题（Python 用 @unittest.expectedFailure，JS 用 known(…)）照常跑、单独列出来，不算失败。
修好之后它会变成「已知问题好像修好了」，这时把标记去掉，它就成了普通的回归测试。
测试只用临时目录和本地站点（fixtures/site），不碰任何真实项目和测试环境。
"""
from __future__ import annotations

import argparse
import glob
import io
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
BROWSER = {"test_e2e_replay"}           # 要开浏览器的 Python 测试
BROWSER_JS = {"evidence.test.mjs"}


def doc_line(test) -> str:
    d = (test._testMethodDoc or "").strip().splitlines()
    return d[0] if d else test.id().split(".")[-1]


def run_python(quick: bool) -> tuple[bool, list[str], list[str], str]:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for f in sorted(TESTS.glob("test_*.py")):
        if quick and f.stem in BROWSER:
            continue
        suite.addTests(loader.loadTestsFromName(f.stem))
    buf = io.StringIO()
    res = unittest.TextTestRunner(stream=buf, verbosity=1).run(suite)
    known = [f"{t.id().split('.', 1)[1]}：{doc_line(t)}" for t, _ in res.expectedFailures]
    fixed = [f"{t.id().split('.', 1)[1]}：{doc_line(t)}" for t in res.unexpectedSuccesses]
    ok = not res.failures and not res.errors
    summary = f"Python：{res.testsRun} 条，失败 {len(res.failures)}，出错 {len(res.errors)}，跳过 {len(res.skipped)}，已知问题 {len(known)}"
    if not ok or os.environ.get("QA_RT_SHOW_KNOWN"):
        summary += "\n" + buf.getvalue()
    return ok, known, fixed, summary


def run_js(quick: bool) -> tuple[bool, list[str], str]:
    files = [f for f in sorted(glob.glob(str(TESTS / "js" / "*.test.mjs"))) if not (quick and Path(f).name in BROWSER_JS)]
    if not files:
        return True, [], "JS：没有要跑的"
    out = subprocess.run(["node", "--test", *files], capture_output=True, text=True, cwd=TESTS.parent)
    text = out.stdout + out.stderr
    n = {k: int(m.group(1)) if (m := re.search(rf"ℹ {k} (\d+)", text)) else 0 for k in ("tests", "pass", "fail", "todo", "skipped")}
    known = sorted(set(re.findall(r"^⚠ .*?# (.+)$", text, re.M)))
    summary = f"JS：{n['tests']} 条，失败 {n['fail']}，跳过 {n['skipped']}，已知问题 {n['todo']}"
    ok = out.returncode == 0 and n["fail"] == 0
    if not ok or os.environ.get("QA_RT_SHOW_KNOWN"):
        summary += "\n" + "\n".join(l for l in text.splitlines() if l.startswith(("✖", "⚠", "  AssertionError", "  Error", "    at ")) or "Error" in l)
    return ok, known, summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--show-known", action="store_true")
    ap.add_argument("--corpus", metavar="项目的 .qa-agent")
    a = ap.parse_args()
    if a.show_known:
        os.environ["QA_RT_SHOW_KNOWN"] = "1"
        unittest.expectedFailure = lambda f: f  # 测试文件 import 时用的就是这个
    from helpers import playwright_ready
    if not a.quick and (why := playwright_ready()):
        print(f"⚠ {why}：端到端回放和取证会跳过")
    t0 = time.time()
    py_ok, py_known, py_fixed, py_sum = run_python(a.quick)
    js_ok, js_known, js_sum = run_js(a.quick)
    print(py_sum)
    print(js_sum)
    corpus_ok = True
    if a.corpus:
        r = subprocess.run([sys.executable, str(TESTS / "corpus.py"), a.corpus])
        corpus_ok = r.returncode == 0
    known = py_known + js_known
    if known and not a.show_known:
        print(f"\n已知问题 {len(known)} 条（照常跑，不算失败；--show-known 看原因）：")
        for k in known:
            print(f"  - {k}")
    if py_fixed:
        print(f"\n已知问题好像修好了（{len(py_fixed)} 条）：确认后去掉 @unittest.expectedFailure：")
        for k in py_fixed:
            print(f"  - {k}")
    ok = py_ok and js_ok and corpus_ok and not py_fixed
    print(f"\n{'通过' if ok else '没通过'}，用时 {time.time() - t0:.0f} 秒")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
