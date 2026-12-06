"""cases.py lint：用例和录制写入前的检查。每条测试写几份小文件，看报的错对不对。几秒钟。"""
from __future__ import annotations

import json
import re
import unittest

import helpers as h

CASE = """name: {name}
platform: web
target: lint
role: tester
covers: [L-{n}]
distinct_from: 回归测试夹具，每条测一个 lint 规则
steps:
  - do: '看列表页（第 {n} 条）'
    expect: '标题是「Items」'
    basis: 通用
  - do: '看标题（第 {n} 条）'
    expect: '标题是「Things」'
    basis: 需求
    conflict: '现在是 Items'
"""


class Lint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q, cls.tmp = h.make_project()
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def pair(self, name, spec, rec_extra=None, case_text=None):
        """写一条用例 + 录制（JSON 和 .spec.mjs），返回录制相对路径。"""
        Lint.n += 1
        case = self.q / f"tests/web/lint/{name}.yaml"
        case.parent.mkdir(parents=True, exist_ok=True)
        case.write_text(case_text or CASE.format(name=name, n=Lint.n), encoding="utf-8")
        replay = h.load("replay", self.q)
        rec = {"case": f"tests/web/lint/{name}.yaml", "case_hash": replay.case_hash(case), "role": "tester", "driver": "playwright",
               "script": f"{name}.spec.mjs", "url": "/demo", "steps": [{"id": "s1", "do": "看列表页"}, {"id": "s2", "do": "看标题"}]}
        rec.update(rec_extra or {})
        d = self.q / "replays/web/lint"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{name}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        (d / f"{name}.spec.mjs").write_text(spec, encoding="utf-8")
        return f"replays/web/lint/{name}.json"

    def lint(self, *paths, extra=()):
        out = h.run("cases.py", "lint", *paths, "--base", "none", *extra, project=self.q)
        msgs: dict[str, list[str]] = {}
        cur = None
        for line in out.stdout.splitlines():
            if line and not line.startswith(" ") and not line.startswith("检查了"):
                cur = line.strip()
            elif line.startswith("  ") and cur:
                msgs.setdefault(cur, []).append(line.strip())
        return out, msgs

    def errors(self, msgs, path):
        return [m for m in msgs.get(path, []) if m.startswith("错误")]

    GOOD = """export default async ({ page, step, expect }) => {
  await step("s1", async () => {
    await expect(page.getByRole("heading", { name: "Items" })).toBeVisible();
  });
  await step("s2", async () => {
    await expect(page.getByRole("heading", { name: "Things" })).toBeVisible();
  });
};
"""

    def test_clean_recording(self):
        p = self.pair("clean", self.GOOD, {"pending": [{"step": "s2", "decision": "标题要不要改", "detail_contains": "Things"}]})
        out, msgs = self.lint(p)
        self.assertEqual(self.errors(msgs, p), [], out.stdout)

    def test_candidate_marker_left(self):
        spec = self.GOOD.replace("toBeVisible();\n  });\n  await step(\"s2\"", "toBeVisible(); // 候选（自动）：执行时开着的弹窗\n  });\n  await step(\"s2\"", 1)
        p = self.pair("marker", spec, {"pending": [{"step": "s2", "decision": "x", "detail_contains": "Things"}]})
        out, msgs = self.lint(p)
        self.assertTrue(any("候选" in m for m in self.errors(msgs, p)), out.stdout)
        self.assertNotEqual(out.returncode, 0)

    def test_comment_expect_not_a_check(self):
        spec = self.GOOD.replace('    await expect(page.getByRole("heading", { name: "Items" })).toBeVisible();',
                                 '    await page.getByRole("button", { name: "New" }).click();\n    // TODO 检查：expect(…)')
        p = self.pair("comment", spec, {"pending": [{"step": "s2", "decision": "x", "detail_contains": "Things"}]})
        out, msgs = self.lint(p)
        self.assertTrue(any("s1" in m and "没有检查" in m for m in self.errors(msgs, p)), out.stdout)

    def test_pending_needs_decision(self):
        p = self.pair("nodecision", self.GOOD, {"pending": [{"step": "s2", "detail_contains": "Things"}]})
        out, msgs = self.lint(p)
        self.assertTrue(any("decision" in m for m in self.errors(msgs, p)), out.stdout)

    def test_pending_only_on_conflict_step(self):
        p = self.pair("noconflict", self.GOOD, {"pending": [{"step": "s1", "decision": "x", "detail_contains": "Items"}]})
        out, msgs = self.lint(p)
        self.assertTrue(any("conflict" in m for m in self.errors(msgs, p)), out.stdout)

    def test_pending_and_known_bug_same_step(self):
        p = self.pair("both", self.GOOD, {"pending": [{"step": "s2", "decision": "x", "detail_contains": "Things"}],
                                          "known_bug": {"step": "s2", "record": "web/demo/bug-double-save.md", "detail_contains": "x"}})
        out, msgs = self.lint(p)
        self.assertTrue(any("既是 known_bug 又是 pending" in m for m in self.errors(msgs, p)), out.stdout)

    def test_known_bug_detail_todo(self):
        p = self.pair("kbtodo", self.GOOD, {"known_bug": {"step": "s1", "record": "web/demo/bug-double-save.md", "detail_contains": "TODO 预期失败信息里的一段"}})
        out, msgs = self.lint(p)
        self.assertTrue(any("TODO" in m for m in self.errors(msgs, p)), out.stdout)

    def test_unquoted_colon_hint(self):
        Lint.n += 1
        f = self.q / "tests/web/lint/colon.yaml"
        f.write_text(CASE.format(name="colon", n=Lint.n).replace("expect: '标题是「Items」'", "expect: 标题是: Items"), encoding="utf-8")
        out, msgs = self.lint("tests/web/lint/colon.yaml")
        self.assertTrue(any("引号" in m for m in msgs.get("tests/web/lint/colon.yaml", [])), out.stdout)
        self.assertIn("1 条读不出来", out.stdout)

    def test_pending_detail_optional(self):
        """pending 不写 detail_contains 时这一步任何检查没过都算待拍板，lint 不报错。"""
        p = self.pair("nodetail", self.GOOD, {"pending": [{"step": "s2", "decision": "标题要不要改"}]})
        out, msgs = self.lint(p)
        self.assertEqual(self.errors(msgs, p), [], out.stdout)

    def test_known_bug_record_proposed_in_run(self):
        """bug 记录要到收尾 knowledge.py apply 才建，录制时还没有：lint --run 给的那次运行 run.json 里提了（proposals）就先认，只提醒。"""
        run = self.q / "runs/20261206-05-rt"
        run.mkdir(parents=True, exist_ok=True)
        (run / "run.json").write_text(json.dumps({"id": "20261206-05-rt", "mode": "ai", "tests": [], "knowledge": {
            "observations": [], "proposals": [{"path": "web/lint/bug-new.md", "type": "bug", "summary": "新发现的 bug"}]}}, ensure_ascii=False), encoding="utf-8")
        Lint.n += 1
        f = self.q / "tests/web/lint/kbnew.yaml"
        f.write_text(CASE.format(name="kbnew", n=Lint.n).replace("covers:", "tags: [known-bug]\nbug: web/lint/bug-new.md\ncovers:")
                     .replace("    conflict: '现在是 Items'", "    bug: web/lint/bug-new.md"), encoding="utf-8")
        out, msgs = self.lint("tests/web/lint/kbnew.yaml", extra=("--run", "runs/20261206-05-rt"))
        self.assertFalse([m for m in self.errors(msgs, "tests/web/lint/kbnew.yaml") if "bug-new" in m], out.stdout)
        self.assertTrue(any("还没建" in m for m in msgs.get("tests/web/lint/kbnew.yaml", [])), out.stdout)
        out2, msgs2 = self.lint("tests/web/lint/kbnew.yaml")
        self.assertTrue(any("bug-new" in m and "不存在" in m for m in self.errors(msgs2, "tests/web/lint/kbnew.yaml")), "不给 --run 仍然报错")

    def test_pending_detail_todo_still_error(self):
        p = self.pair("detailtodo", self.GOOD, {"pending": [{"step": "s2", "decision": "x", "detail_contains": "TODO 预期失败信息里的一段"}]})
        out, msgs = self.lint(p)
        self.assertTrue(any("detail_contains 还是 TODO" in m for m in self.errors(msgs, p)), out.stdout)


if __name__ == "__main__":
    unittest.main()
