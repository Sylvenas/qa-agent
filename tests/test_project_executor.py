"""项目自己的执行工具（.qa-agent/executors/<名字>/executor.py）：引擎把回放、录制检查、用例检查、自检转交给它。
用一个假的执行工具 fake 测转交本身，不碰任何真实的 App。几秒钟。"""
from __future__ import annotations

import json
import unittest

import helpers as h

EXECUTOR = '''"""回归测试用的假执行工具。"""
def replay_case(qa, cfg, rec, rec_path, run_dir, run_id, test_id, timeout):
    v = rec.get("fake_verdict", "pass")
    return {"verdict": v, "detail": None if v == "pass" else "fake 说没过",
            "steps": [{"id": s["id"], "verdict": v} for s in rec["steps"]], "cleanup": []}


def lint_recording(path, rec, old):
    side = path.with_name(path.stem + ".extra.json")
    return {"problems": [] if side.exists() else [("错误", "s1", "fake 的录制缺附带文件")], "weak": []}


def lint_case(case, cfg):
    return [("提醒", "", "fake 看过这条用例")]


def doctor(qa, cfg):
    return [("ok", "fake 执行工具在", ""), ("warn", "fake 的服务没起", "起一下")]
'''

CASE = """name: 项目执行工具的夹具
platform: app
target: appdemo
steps:
  - do: '打开 App'
    expect: '看到首页'
    basis: 通用
"""


class ProjectExecutor(unittest.TestCase):
    def project(self, executor=True, driver="fake", verdict=None, sidecar=True):
        q, tmp = h.make_project()
        self.addCleanup(tmp.cleanup)
        cfg = q / "config.yaml"
        cfg.write_text(cfg.read_text(encoding="utf-8")
                       .replace("  web: playwright\n", "  web: playwright\n  app: fake\n")
                       .replace("  demo3: { platform: web, url: /demo }\n", "  demo3: { platform: web, url: /demo }\n  appdemo: { platform: app, device: macos }\n"),
                       encoding="utf-8")
        if executor:
            d = q / "executors/fake"
            d.mkdir(parents=True)
            (d / "executor.py").write_text(EXECUTOR, encoding="utf-8")
        case = q / "tests/app/appdemo/01-open.yaml"
        case.parent.mkdir(parents=True)
        case.write_text(CASE, encoding="utf-8")
        replay = h.load("replay", q)
        rec = {"case": "tests/app/appdemo/01-open.yaml", "case_hash": replay.case_hash(case), "role": None, "driver": driver,
               "script": "01-open.scenario.yaml", "steps": [{"id": "s1", "do": "打开 App"}]}
        if verdict:
            rec["fake_verdict"] = verdict
        r = q / "replays/app/appdemo"
        r.mkdir(parents=True)
        (r / "01-open.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        if sidecar:  # 附带文件：两段后缀，里面不是录制
            (r / "01-open.extra.json").write_text(json.dumps({"steps": {"s1": {}}}), encoding="utf-8")
        return q

    def replay(self, q, rid):
        out = h.run("replay.py", "replays/app/appdemo", "--run-id", rid, project=q)
        return out, json.loads((q / "runs" / rid / "run.json").read_text(encoding="utf-8"))["tests"]

    def test_replay_goes_to_project_executor_and_skips_sidecars(self):
        out, tests = self.replay(self.project(), "pe-pass")
        self.assertEqual([t["verdict"] for t in tests], ["pass"], out.stdout[-800:])
        self.assertEqual(len(tests), 1, "附带的 .extra.json 不当录制跑")

    def test_failed_replay_is_retried_once(self):
        out, tests = self.replay(self.project(verdict="fail"), "pe-fail")
        self.assertEqual(tests[0]["verdict"], "fail")
        self.assertIn("fake 说没过", tests[0]["detail"])

    def test_unknown_driver_is_error_not_silently_run_as_something_else(self):
        out, tests = self.replay(self.project(executor=False), "pe-none")
        self.assertEqual(tests[0]["verdict"], "error")
        self.assertIn("executors/fake/executor.py", tests[0]["detail"])

    def test_lint_recording_and_case_hooks(self):
        q = self.project(sidecar=False)
        out = h.run("cases.py", "lint", "replays/app/appdemo", "tests/app/appdemo", "--base", "none", project=q)
        self.assertIn("fake 的录制缺附带文件", out.stdout)
        self.assertIn("fake 看过这条用例", out.stdout)
        self.assertNotEqual(out.returncode, 0)
        ok = h.run("cases.py", "lint", "replays/app/appdemo", "--base", "none", project=self.project())
        self.assertNotIn("fake 的录制缺附带文件", ok.stdout)
        self.assertNotIn("01-open.extra.json", ok.stdout, "附带文件不当录制查")

    def test_lint_without_executor_says_where_to_put_it(self):
        out = h.run("cases.py", "lint", "replays/app/appdemo", "tests/app/appdemo", "--base", "none", project=self.project(executor=False))
        self.assertIn("driver「fake」找不到执行工具", out.stdout)
        self.assertIn("executors 里写的 fake 找不到", out.stdout)

    def test_doctor_hook(self):
        out = h.run("doctor.py", project=self.project())
        self.assertIn("fake 执行工具在", out.stdout)
        self.assertIn("fake 的服务没起", out.stdout)


if __name__ == "__main__":
    unittest.main()
