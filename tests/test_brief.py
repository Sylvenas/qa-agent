"""qa.py brief：交给核对 agent 的说明。不到 1 秒。"""
from __future__ import annotations

import unittest

import helpers as h

CASE = """name: 核对说明的夹具
platform: web
target: demo
setup:
  - make: item
    as: d
steps:
  - do: '打开「{{d.name}}」'
    expect: '标题是它的名字'
    basis: [需求, 代码]
  - do: '点 Cancel，再查一次 list 当对照'
    expect: '没有 POST /api/item/create'
    basis: 通用
    conflict: '现在会发'
"""


class Brief(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q, cls.tmp = h.make_project()
        (cls.q / "tests/web/demo/30-brief.yaml").write_text(CASE, encoding="utf-8")
        r = cls.q / "runs/20261206-30-rt"
        r.mkdir(parents=True)
        for f in ("t1-s1.png", "t1-s1.state.json", "t1.setup.json"):
            (r / f).write_text("{}", encoding="utf-8")
        cls.out = h.run("qa.py", "brief", "--run", "20261206-30-rt", "--test", "t1", "--case", "tests/web/demo/30-brief.yaml", project=cls.q)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_steps_and_evidence(self):
        o = self.out.stdout
        self.assertEqual(self.out.returncode, 0, self.out.stderr)
        self.assertIn("s1 做：打开「{{d.name}}」", o)
        self.assertIn("证据：t1-s1.png、t1-s1.state.json", o)
        self.assertIn("依据：需求、代码", o)
        self.assertIn("conflict", o)
        self.assertIn("运行编号 20261206-30-rt", o)
        self.assertIn("t1.setup.json", o)
        self.assertIn("control 为 true", o, "「没发请求」的判定规则要带上")

    def test_missing_evidence_warned(self):
        self.assertIn("没有证据文件：s2", self.out.stdout)


if __name__ == "__main__":
    unittest.main()
