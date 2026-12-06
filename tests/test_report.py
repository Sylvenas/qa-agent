"""report.py：回放报告的结论句、计数、「待拍板」一节。用夹具里的录制，手写 run.json。不到 1 秒。"""
from __future__ import annotations

import json
import unittest

import helpers as h


def t(name, verdict, steps=(), detail=None):
    return {"id": f"demo--{name}", "file": f"tests/web/demo/{name}.yaml", "replay": f"replays/web/demo/{name}.json", "role": None,
            "mode": "replay", "verdict": verdict, "detail": detail, "seconds": 1.0,
            "steps": [{"id": i, "verdict": v, "detail": d} for i, v, d in steps], "cleanup": []}


class ReplayReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q, cls.tmp = h.make_project()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def report(self, rid, tests, **extra):
        d = self.q / "runs" / rid
        d.mkdir(parents=True, exist_ok=True)
        run = {"id": rid, "mode": "replay", "started": "2026-12-06T10:00:00+08:00", "finished": "2026-12-06T10:01:00+08:00",
               "env": "test", "stopped": None, "tests": tests, "knowledge": {"observations": [], "proposals": []}, **extra}
        (d / "run.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
        out = h.run("report.py", rid, project=self.q)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        return (d / "报告.md").read_text(encoding="utf-8")

    def section(self, md, title):
        return md.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]

    def test_no_new_problems(self):
        md = self.report("rp1", [
            t("01-create-pass", "pass", [("s1", "pass", None)]),
            t("04-pending", "pending", [("s1", "pass", None), ("s2", "pending", "expect(locator).toBeVisible() failed\nLocator: Things"), ("s3", "pass", None)]),
            t("08-known-bug", "known-bug", [("s1", "pass", None), ("s2", "fail", "Received: 2")], detail="已知 bug 仍在：Received: 2")])
        self.assertIn("回放没有新问题：1 条通过，1 条待拍板仍在、1 条已知 bug 仍在", md)
        self.assertNotIn("全部通过", md)

    def test_pending_listed_with_decision(self):
        md = self.report("rp2", [t("04-pending", "pending", [("s1", "pass", None), ("s2", "pending", "expect failed\nThings"), ("s3", "pass", None)])])
        sec = self.section(md, "待拍板")
        self.assertIn("标题要不要改成 Things", sec, "问题取录制 pending 里的 decision")
        self.assertIn("s2", sec)
        self.assertNotIn("\n无", "\n" + sec.strip())

    def test_all_pass(self):
        md = self.report("rp3", [t("01-create-pass", "pass", [("s1", "pass", None)])])
        self.assertIn("回放全部通过。", md)
        self.assertEqual(self.section(md, "待拍板").strip(), "无")

    def test_failures_need_ai(self):
        md = self.report("rp4", [t("02-fail", "fail", [("s1", "fail", "x")], detail="s1：x"),
                                 t("07-resolved", "resolved?", [("s1", "pass", None)], detail="待拍板的 s1 通过了"),
                                 t("04-pending", "pending", [("s2", "pending", "y")])])
        self.assertIn("回放有 2 条没通过", md)
        self.assertIn("另有 1 条待拍板仍在", md)

    def test_stopped_reason_in_summary(self):
        md = self.report("rp5", [t("01-create-pass", "error", [], detail="清理失败")], stopped="demo--01 清理失败，环境可能是脏的")
        self.assertIn("中途停止：demo--01 清理失败", md)


if __name__ == "__main__":
    unittest.main()
