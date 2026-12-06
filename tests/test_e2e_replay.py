"""端到端：replay.py 在本地站点上回放一套录制（Playwright），核对每条的结论、重跑、清理、定型。
夹具在 fixtures/project/replays/web/demo*，站点在 fixtures/site/server.mjs。约 1 分钟。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import helpers as h

SKIP = h.playwright_ready()


def by_name(run: dict) -> dict:
    return {Path(t["replay"]).stem: t for t in run["tests"]}


@unittest.skipIf(SKIP, SKIP or "")
class ReplayVerdicts(unittest.TestCase):
    """replays/web/demo：每种结论一条录制，跑一遍（不带 --verify）。"""

    @classmethod
    def setUpClass(cls):
        cls.site = h.Site().__enter__()
        cls.q, cls.tmp = h.make_project(cls.site.url)
        cls.out = h.run("replay.py", "replays/web/demo", "--run-id", "e2e-demo", project=cls.q)
        cls.run_dir = cls.q / "runs" / "e2e-demo"
        cls.runjson = json.loads((cls.run_dir / "run.json").read_text(encoding="utf-8"))
        cls.t = by_name(cls.runjson)
        cls.items_left = cls.site.state()["items"]

    @classmethod
    def tearDownClass(cls):
        cls.site.__exit__(None, None, None)
        cls.tmp.cleanup()

    def verdict(self, name):
        self.assertIn(name, self.t, self.out.stdout[-2000:])
        return self.t[name]["verdict"]

    def test_pass_and_ui_created_data_cleaned(self):
        self.assertEqual(self.verdict("01-create-pass"), "pass")
        cl = self.t["01-create-pass"]["cleanup"]
        self.assertTrue(any(c["what"].startswith("teardown item") and c["result"].startswith("done") for c in cl), cl)

    def test_fail_is_retried(self):
        self.assertEqual(self.verdict("02-fail"), "fail")
        self.assertTrue((self.run_dir / "demo--02-fail-retry.result.json").exists(), "fail 要重跑一次区分 flaky")

    def test_miss(self):
        self.assertEqual(self.verdict("03-miss"), "miss")

    def test_pending_when_detail_matches(self):
        self.assertEqual(self.verdict("04-pending"), "pending")
        steps = {s["id"]: s["verdict"] for s in self.t["04-pending"]["steps"]}
        self.assertEqual(steps, {"s1": "pass", "s2": "pending", "s3": "pass"}, "待拍板那步之后的照样跑")

    def test_pending_without_detail_matches_any_failure_in_step(self):
        self.assertEqual(self.verdict("05-pending-any"), "pending")

    def test_pending_with_wrong_detail_is_fail(self):
        self.assertEqual(self.verdict("06-pending-mismatch"), "fail")

    def test_resolved(self):
        self.assertEqual(self.verdict("07-resolved"), "resolved?")

    def test_known_bug_not_retried(self):
        self.assertEqual(self.verdict("08-known-bug"), "known-bug")
        self.assertFalse((self.run_dir / "demo--08-known-bug-retry.result.json").exists(), "命中已知 bug 不重跑（会再触发一次 bug）")

    def test_known_bug_step_does_not_stop_later_steps(self):
        """已知 bug 那一步没过，后面的步骤照样跑、照样有人看（以前到这一步就停，后面坏了也不知道）。"""
        self.assertEqual(self.verdict("13-known-then-pass"), "known-bug")
        self.assertEqual({s["id"]: s["verdict"] for s in self.t["13-known-then-pass"]["steps"]}, {"s1": "fail", "s2": "pass"})

    def test_new_failure_after_known_bug_is_fail(self):
        """已知 bug 之后的步骤没过是新问题：整条判 fail，不能被已知 bug 盖住。"""
        self.assertEqual(self.verdict("14-known-then-new-fail"), "fail")
        self.assertIn("s2", self.t["14-known-then-new-fail"]["detail"])

    def test_known_bug_stop(self):
        """known_bug 写了 stop: true 的（bug 之后页面没法接着操作）：到这一步就停，后面不跑。"""
        self.assertEqual(self.verdict("15-known-stop"), "known-bug")
        self.assertEqual([s["id"] for s in self.t["15-known-stop"]["steps"]], ["s1"])

    def test_fixed(self):
        self.assertEqual(self.verdict("09-fixed"), "fixed?")

    def test_soft_expect_counts(self):
        self.assertEqual(self.verdict("10-soft"), "fail")

    def test_missing_step_is_recording_error(self):
        self.assertEqual(self.verdict("11-missing-step"), "error")
        self.assertIn("s2", self.t["11-missing-step"]["detail"])

    def test_setup_fills_url_and_is_torn_down(self):
        self.assertEqual(self.verdict("12-setup"), "pass")
        made = json.loads((self.run_dir / "demo--12-setup.setup.json").read_text(encoding="utf-8"))
        self.assertIn("d", made)

    def test_no_test_data_left(self):
        self.assertEqual(self.items_left, [], "回放造的、界面上建的数据都要删掉")

    def test_unsettled_marked(self):
        self.assertTrue(all(t.get("unsettled") for t in self.runjson["tests"]), "没跑过 --verify 的录制要标出来")

    def test_report_written(self):
        self.assertTrue((self.run_dir / "报告.md").exists())


@unittest.skipIf(SKIP, SKIP or "")
class VerifyAndCleanupIsolation(unittest.TestCase):
    """demo2：01 清理失败，挡住同目录的 02；demo3 照跑。两条都事先定型过，--verify 后看定型怎么变。"""

    @classmethod
    def setUpClass(cls):
        cls.site = h.Site().__enter__()
        cls.q, cls.tmp = h.make_project(cls.site.url)
        replay = h.load("replay", cls.q)
        cls.files = {n: cls.q / "replays/web" / n for n in ("demo2/01-cleanup-fail.json", "demo2/02-blocked.json", "demo3/01-other.json")}
        for n in ("demo2/01-cleanup-fail.json", "demo2/02-blocked.json"):
            replay.mark_verified(cls.files[n], "earlier-run")
        cls.out = h.run("replay.py", "replays/web/demo2", "replays/web/demo3", "--verify", "--run-id", "e2e-verify", project=cls.q)
        cls.rec = {n: json.loads(f.read_text(encoding="utf-8")) for n, f in cls.files.items()}
        cls.runjson = json.loads((cls.q / "runs/e2e-verify/run.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.site.__exit__(None, None, None)
        cls.tmp.cleanup()

    def verdicts(self, name):
        return [t["verdict"] for t in self.runjson["tests"] if t["replay"].endswith(name)]

    def test_cleanup_failure_is_error(self):
        self.assertEqual(self.verdicts("demo2/01-cleanup-fail.json")[0], "error")

    def test_same_dir_blocked_other_dir_runs(self):
        self.assertEqual(self.verdicts("demo2/02-blocked.json"), ["env", "env"])
        self.assertEqual(self.verdicts("demo3/01-other.json"), ["pass", "pass"])

    def test_other_dir_settled(self):
        self.assertIn("verified", self.rec["demo3/01-other.json"])
        self.assertEqual(self.rec["demo3/01-other.json"]["verified"]["run"], "e2e-verify")

    def test_blocked_keeps_old_settlement(self):
        self.assertEqual(self.rec["demo2/02-blocked.json"].get("verified", {}).get("run"), "earlier-run", "被挡着没跑的，定型保持原样")

    def test_failed_recording_loses_settlement_even_if_blocked_later(self):
        """第一遍清理失败、第二遍被自己挡住：跑过且没过，去掉旧的定型（以前当成「没跑、定型保持原样」）。"""
        self.assertNotIn("verified", self.rec["demo2/01-cleanup-fail.json"], self.out.stdout[-1500:])

    def test_exit_code_nonzero(self):
        self.assertNotEqual(self.out.returncode, 0)


if __name__ == "__main__":
    unittest.main()
