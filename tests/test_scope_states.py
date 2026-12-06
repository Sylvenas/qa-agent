"""scope.py 的状态图：有状态的对象，每个状态下每个动作能不能做。检查写法、找没定的格子和走不到的状态、连用例、画图。不到 2 秒。"""
from __future__ import annotations

import json
import unittest

import helpers as h

STATE_MAP = """object: Order
initial: draft
states:
  - { id: draft, name: Draft }
  - { id: sent, name: Sent }
  - { id: signed, name: Signed, final: true }
  - { id: expired, name: Expired }
  - { id: closed, name: Closed, final: true }
actions:
  - { id: edit, name: Edit, who: 销售 }
  - { id: send, name: Send, who: 销售 }
  - { id: sign, name: Sign, who: 客户 }
  - { id: withdraw, name: Withdraw, who: 销售 }
  - { id: expire, name: 到期, who: 系统 }
cells:
  - { state: draft, action: edit, to: draft, basis: 代码 }
  - { state: draft, action: send, to: sent, basis: 需求 }
  - { state: sent, action: sign, to: signed, basis: 需求 }
  - { state: sent, action: withdraw, to: draft, basis: 代码 }
  - { state: sent, action: expire, to: expired, skip: 要等 30 天 }
  - { state: signed, action: edit, deny: 按钮不显示，接口也拒绝, basis: 通用 }
  - { state: sent, action: edit, ask: 发出后还能改吗？需求没说，代码里能改 }
  - { state: [draft, expired], action: sign, na: 客户手里没有能签的链接 }
  - { state: "*", action: expire, na: 只有 Sent 会到期 }
"""

CASE = """name: 状态图的夹具
platform: web
target: order
steps:
  - do: '在 Draft 的 order 上点 Send'
    expect: '状态变成「Sent」'
    basis: 需求
    cells: [draft.send]
  - do: '客户签署'
    expect: '状态变成「Signed」'
    basis: 需求
    cells: [sent.sign]
  - do: '打开已签的 order'
    expect: '没有「Edit」按钮'
    basis: 通用
    cells: [signed.edit]
"""


class StateMap(unittest.TestCase):
    def project(self, state_map=STATE_MAP, case=CASE):
        q, tmp = h.make_project(overlay=False)
        self.addCleanup(tmp.cleanup)
        d = q / "tests/web/order"
        d.mkdir(parents=True)
        (d / "状态图.yaml").write_text(state_map, encoding="utf-8")
        if case:
            (d / "01-flow.yaml").write_text(case, encoding="utf-8")
        return q

    def test_check_lists_undecided_cells_and_gaps(self):
        """「* × 到期」那条和 sent × 到期 写了两遍，是错误；其余：没写的格子算要你判断，走不到的状态、没出路的状态给提醒。"""
        q = self.project(STATE_MAP.replace('  - { state: "*", action: expire, na: 只有 Sent 会到期 }\n',
                                           "  - { state: [draft, signed, expired, closed], action: expire, na: 只有 Sent 会到期 }\n"))
        out = h.run("scope.py", "check", "order", project=q)
        o = out.stdout
        self.assertEqual(out.returncode, 0, o + out.stderr)
        self.assertIn("要你判断：sent.edit（Sent 时 Edit）发出后还能改吗", o)
        self.assertIn("要你判断：draft.withdraw（Draft 时 Withdraw）这个状态下做这个动作会怎样？状态图里没写", o)
        self.assertIn("状态 closed（Closed）从 draft 走不到", o)
        self.assertIn("状态 expired（Expired）没有去别的状态的路", o)
        self.assertIn("要补用例 2 格：draft.edit、sent.withdraw", o)
        self.assertIn("没有这种组合，不算", o)

    def test_cell_written_twice_is_error(self):
        out = h.run("scope.py", "check", "order", project=self.project())
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("格子 sent.expire 写了两遍", out.stdout)

    def test_bad_cells_are_errors(self):
        bad = STATE_MAP.replace("to: sent, basis: 需求", "to: nowhere").replace("to: signed, basis: 需求", "to: signed, deny: 也不可以")
        out = h.run("scope.py", "check", "order", project=self.project(bad, case=None))
        self.assertIn("的 to「nowhere」不在 states 里", out.stdout)
        self.assertIn("其中一个", out.stdout)

    def test_case_cannot_test_undecided_or_na_cell(self):
        case = CASE.replace("cells: [draft.send]", "cells: [draft.sign]").replace("cells: [sent.sign]", "cells: [sent.edit]").replace("cells: [signed.edit]", "cells: [signed.fly]")
        q = self.project(case=case)
        out = h.run("scope.py", "check", "order", project=q)
        self.assertIn("没有这种组合」的 draft.sign", out.stdout)
        self.assertIn("还没定的 sent.edit", out.stdout)
        self.assertIn("signed.fly 不在", out.stdout)
        lint = h.run("cases.py", "lint", "tests/web/order", "--base", "none", project=q)
        self.assertIn("cells 里的 draft.sign 在状态图里是 na", lint.stdout)
        self.assertIn("cells 里的 signed.fly 状态图里没写这一格", lint.stdout)
        self.assertNotIn("状态图.yaml", lint.stdout, "状态图不是用例，lint 不当用例查")

    def good(self):
        return self.project(STATE_MAP.replace('  - { state: "*", action: expire, na: 只有 Sent 会到期 }\n', ""))

    def test_scope_drawing(self):
        q = self.good()
        out = h.run("scope.py", "draw", "order", "--run", "20261206-40-rt", project=q)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        html = (q / "runs/20261206-40-rt/范围图.html").read_text(encoding="utf-8")
        self.assertIn("Order · 状态图", html)
        self.assertIn("<svg", html)
        self.assertIn('class="e e-has"', html, "有用例的流转是实线")
        self.assertIn('class="e e-todo"', html, "还没用例的流转是蓝色虚线")
        self.assertIn('class="e e-skip"', html)
        self.assertIn("→ Sent", html)
        self.assertIn("→ 状态不变", html)
        self.assertIn("不可以", html)
        self.assertIn('<td class="na"', html)
        self.assertIn("要你判断", html)

    def test_result_drawing(self):
        q = self.good()
        run = q / "runs/20261206-41-rt"
        run.mkdir(parents=True)
        (run / "run.json").write_text(json.dumps({"id": "20261206-41-rt", "mode": "ai", "tests": [{
            "id": "t1", "file": "tests/web/order/01-flow.yaml", "verdict": "fail",
            "steps": [{"id": "s1", "verdict": "pass"}, {"id": "s2", "verdict": "fail"}]}]}, ensure_ascii=False), encoding="utf-8")
        out = h.run("scope.py", "draw", "order", "--run", "20261206-41-rt", "--result", project=q)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        html = (run / "结果图.html").read_text(encoding="utf-8")
        self.assertIn('class="e e-pass"', html, "draft → sent 通过")
        self.assertIn('class="e e-fail"', html, "sent → signed 失败")
        self.assertIn("没测到", html, "signed.edit 那一步没执行到")


if __name__ == "__main__":
    unittest.main()
