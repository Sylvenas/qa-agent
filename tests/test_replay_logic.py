"""replay.py 里不用浏览器的判定：已知 bug 命中、要不要重跑、录制指纹和定型、会碰哪些数据、用例指纹。不到 1 秒。"""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

import helpers as h


class ReplayLogic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q, cls.tmp = h.make_project()
        cls.r = h.load("replay", cls.q)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # ---- 已知 bug、重跑 ----
    def res(self, *steps, cleanup=()):
        return {"verdict": "fail", "steps": [{"id": i, "verdict": v, "detail": d} for i, v, d in steps], "cleanup": list(cleanup)}

    def test_known_hit_matches_step_and_detail(self):
        rec = {"known_bug": {"step": "s2", "detail_contains": "Received: 2"}}
        self.assertTrue(self.r.known_hit(rec, self.res(("s1", "pass", ""), ("s2", "fail", "Expected: 1\nReceived: 2"))))
        self.assertFalse(self.r.known_hit(rec, self.res(("s1", "pass", ""), ("s2", "fail", "别的检查没过"))))
        self.assertFalse(self.r.known_hit(rec, self.res(("s1", "fail", "Received: 2"))), "失败在别的步骤不算")
        self.assertFalse(self.r.known_hit(rec, self.res(("s2", "miss", "Received: 2"))), "找不到元素不算已知 bug")

    def test_known_hit_not_when_another_step_failed(self):
        """已知 bug 那一步之后还有别的步骤没过：是新问题，不算命中（不能判成 known-bug）。"""
        rec = {"known_bug": {"step": "s1"}}
        self.assertTrue(self.r.known_hit(rec, self.res(("s1", "fail", "x"), ("s2", "pass", ""))))
        self.assertFalse(self.r.known_hit(rec, self.res(("s1", "fail", "x"), ("s2", "fail", "y"))))
        self.assertFalse(self.r.known_hit(rec, self.res(("s1", "fail", "x"), ("s2", "miss", "y"))))

    def test_known_hit_ignores_pending_steps(self):
        rec = {"known_bug": {"step": "s3"}}
        self.assertTrue(self.r.known_hit(rec, self.res(("s1", "pending", "x"), ("s3", "fail", "y"))))

    def test_known_hit_not_when_cleanup_failed(self):
        rec = {"known_bug": {"step": "s1"}}
        self.assertFalse(self.r.known_hit(rec, self.res(("s1", "fail", ""), cleanup=[{"what": "x", "result": "FAILED 没删掉"}])))

    def test_retry_ok(self):
        args = SimpleNamespace(no_retry=False)
        self.assertTrue(self.r.retry_ok({}, self.res(("s1", "fail", "")), args))
        self.assertFalse(self.r.retry_ok({"known_bug": {"step": "s1"}}, self.res(("s1", "fail", "")), args), "命中已知 bug 不重跑")
        self.assertFalse(self.r.retry_ok({}, self.res(("s1", "fail", ""), cleanup=[{"what": "x", "result": "FAILED"}]), args), "清理失败不重跑")
        self.assertFalse(self.r.retry_ok({}, self.res(("s1", "fail", "")), SimpleNamespace(no_retry=True)))
        self.assertFalse(self.r.retry_ok({}, {"verdict": "pending", "steps": [], "cleanup": []}, args))

    # ---- 指纹、定型 ----
    def fresh_rec(self, name):
        src = self.q / "replays/web/demo/01-create-pass.json"
        f = self.q / f"replays/web/demo/{name}.json"
        rec = json.loads(src.read_text(encoding="utf-8"))
        rec["script"] = f"{name}.spec.mjs"
        f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        (self.q / f"replays/web/demo/{name}.spec.mjs").write_text((self.q / "replays/web/demo/01-create-pass.spec.mjs").read_text(encoding="utf-8"), encoding="utf-8")
        return f

    def test_fingerprint_covers_spec_not_verified(self):
        f = self.fresh_rec("fp")
        rec = json.loads(f.read_text(encoding="utf-8"))
        a = self.r.fingerprint(f, rec)
        self.assertEqual(a, self.r.fingerprint(f, {**rec, "verified": {"sha": "x"}}), "verified 不算进指纹")
        spec = f.with_name("fp.spec.mjs")
        spec.write_text(spec.read_text(encoding="utf-8") + "// 改了\n", encoding="utf-8")
        self.assertNotEqual(a, self.r.fingerprint(f, rec), "改了 .spec.mjs 指纹要变")

    def test_mark_verified_and_settled(self):
        f = self.fresh_rec("mv")
        self.assertTrue(self.r.mark_verified(f, "run-a"))
        rec = json.loads(f.read_text(encoding="utf-8"))
        self.assertTrue(self.r.settled(f, rec))
        spec = f.with_name("mv.spec.mjs")
        spec.write_text(spec.read_text(encoding="utf-8") + "// 定型后改过\n", encoding="utf-8")
        self.assertFalse(self.r.settled(f, rec), "定型后改过录制，定型作废")
        self.assertTrue(self.r.mark_verified(f, None))
        self.assertNotIn("verified", json.loads(f.read_text(encoding="utf-8")))

    def test_mark_verified_refuses_if_changed_during_verify(self):
        f = self.fresh_rec("mc")
        sha0 = self.r.fingerprint(f, json.loads(f.read_text(encoding="utf-8")))
        spec = f.with_name("mc.spec.mjs")
        spec.write_text(spec.read_text(encoding="utf-8") + "// 跑的过程中改的\n", encoding="utf-8")
        self.assertFalse(self.r.mark_verified(f, "run-b", sha0))
        self.assertNotIn("verified", json.loads(f.read_text(encoding="utf-8")))

    # ---- 用例指纹、数据类型 ----
    def case(self, name, text):
        p = self.q / f"tests/web/demo/{name}.yaml"
        p.write_text(text, encoding="utf-8")
        return p

    def test_case_hash_counts_setup_not_annotations(self):
        base = "name: x\nplatform: web\ntarget: demo\nsteps:\n  - do: a\n    expect: b\n"
        a = self.r.case_hash(self.case("h1", base))
        self.assertEqual(a, self.r.case_hash(self.case("h2", base + "covers: [X-1]\nteardown: [item]\n")), "covers、teardown 改了录制不作废")
        self.assertEqual(a, self.r.case_hash(self.case("h3", base.replace("expect: b", "expect: b\n    conflict: 待定"))))
        self.assertNotEqual(a, self.r.case_hash(self.case("h4", base + "setup:\n  - make: item\n")), "setup 改了录制作废")
        self.assertNotEqual(a, self.r.case_hash(self.case("h5", base.replace("expect: b", "expect: c"))))

    def test_data_kinds(self):
        p = self.case("k1", "name: x\nteardown: [item, other]\nsetup:\n  - make: thing\n  - {make: [bad]}\nsteps: []\n")
        res = {"cleanup": [{"what": "teardown item、extra", "result": "done"}]}
        self.assertEqual(self.r.data_kinds(p, res), {"item", "other", "thing", "extra"})
        self.assertEqual(self.r.data_kinds(self.case("k2", "teardown: item\n")), {"item"})
        self.assertEqual(self.r.data_kinds(self.case("k3", "teardown: {a: 1}\nsetup: oops\n")), set(), "写错类型不崩")


if __name__ == "__main__":
    unittest.main()
