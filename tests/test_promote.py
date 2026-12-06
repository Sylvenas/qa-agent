"""web.py promote：从 AI 执行的步骤脚本和证据生成录制草稿和候选检查。不用浏览器，几秒钟。
标了 expectedFailure 的是已知问题：修好后它会变成 unexpected success，到时把标记去掉。"""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest

import helpers as h

RUN = "20261206-09-rt"
LEAD = f"AI-QA {RUN}"

CASE = """name: promote 的夹具
platform: web
target: demo
setup:
  - make: item
    as: d
    label: 详情
steps:
  - do: '点 New，名字填「AI-QA {{run}} A 」（末尾带空格），点 Save'
    expect: '发了 /api/item/create，返回 code 0'
  - do: '打开 setup 造的那条的详情页'
    expect: '标题是它的名字，弹窗「Confirm AI-QA {{run}} 详情」开着'
  - do: '看标题'
    expect: '标题是「Things」'
    conflict: '现在是 Items'
  - do: '点 Cancel，再调一次 list 当对照'
    expect: '没有 POST /api/item/create'
"""


def write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def make_run(q):
    """一次 AI 执行留下的东西：步骤脚本、每步证据、setup 造的数据、run.json 里的步骤结论、会话配置。"""
    write(q / "tests/web/demo/20-promote.yaml", CASE)
    r = q / "runs" / RUN
    write(r / "t1.setup.json", {"d": {"kind": "item", "id": 7, "name": f"{LEAD} 详情"}})
    write(r / ".web/t1.cfg.json", {"url": "http://127.0.0.1:9/demo/item/7"})
    write(r / "run.json", {"id": RUN, "mode": "ai", "tests": [{"id": "t1", "file": "tests/web/demo/20-promote.yaml", "steps": [
        {"id": "s1", "verdict": "pass"}, {"id": "s2", "verdict": "pass"}, {"id": "s3", "verdict": "fail"}, {"id": "s4", "verdict": "pass"}]}]})
    write(r / "t1.steps/s1.mjs", """export default async ({ page }) => {
  await page.getByRole("button", { name: "New" }).click();
  await page.getByLabel("Name").fill("AI-QA 20261206-09-rt A ");
  await page.getByRole("button", { name: "Save" }).click();
  return await page.evaluate(() => ({ name: document.title, height: 300 }));
};""")
    write(r / "t1-s1.extra.json", {"result": {"name": f"{LEAD} A ", "height": 300}, "error": None})
    write(r / "t1-s1.network.json", [
        {"url": "http://127.0.0.1:9/api/item/list", "method": "POST", "status": 200, "postData": "{\"keyword\":\"\"}", "body": "{\"code\":0,\"data\":[]}"},
        {"url": "http://127.0.0.1:9/api/item/create", "method": "POST", "status": 200,
         "postData": json.dumps({"name": f"{LEAD} A ", "created_at": "2026-12-06T10:00:00Z"}),
         "body": json.dumps({"code": 0, "data": {"id": 8, "name": f"{LEAD} A "}})}])
    write(r / "t1-s1.state.json", {"dialogs": []})
    write(r / "t1.steps/s2.mjs", """export default async ({ page }) => {
  await page.goto("/demo/item/7");
  return { id: 7, name: "AI-QA 20261206-09-rt 详情", uid: "0f8fad5b-d9cb-469f-a165-70867728950e" };
};""")
    write(r / "t1-s2.extra.json", {"result": {"id": 7, "name": f"{LEAD} 详情", "uid": "0f8fad5b-d9cb-469f-a165-70867728950e"}, "error": None})
    write(r / "t1-s2.network.json", [{"url": "http://127.0.0.1:9/api/item/update", "method": "POST", "status": 200,
                                      "postData": json.dumps({"id": "7", "count": 7}), "body": "{\"code\":0}"}])
    write(r / "t1-s2.state.json", {"dialogs": [{"title": f"Confirm {LEAD} 详情"}]})
    write(r / "t1.steps/s3.mjs", "export default async ({ page }) => {\n  return await page.title();\n};")
    write(r / "t1-s3.extra.json", {"result": "Items", "error": None})
    write(r / "t1.steps/s4.mjs", "export default async ({ page }) => {\n  await page.getByRole(\"button\", { name: \"Cancel\" }).click();\n};")
    write(r / "t1-s4.network.json", [{"url": "http://127.0.0.1:9/api/item/list", "method": "POST", "status": 200, "postData": "{}", "body": "{\"code\":0}", "control": True}])
    write(r / "t1.steps/s4.meta.json", {"control": {"url": "/api/item/list", "body": {}}})


class PromoteEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q, cls.tmp = h.make_project()
        make_run(cls.q)
        cls.out = h.run("web.py", "promote", "--run", RUN, "--test", "t1", "--to", "replays/web/demo/20-promote", project=cls.q)
        cls.spec = (cls.q / "replays/web/demo/20-promote.spec.mjs").read_text(encoding="utf-8") if cls.out.returncode == 0 else ""
        cls.rec = json.loads((cls.q / "replays/web/demo/20-promote.json").read_text(encoding="utf-8")) if cls.out.returncode == 0 else {}
        web = h.load("web", cls.q)
        cls.steps = web.spec_steps(cls.spec)

    def cands(self, sid):
        """这一步的候选检查（带标记的行）。"""
        return "\n".join(l for l in self.steps[sid].splitlines() if "候选（自动）" in l)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_exit_ok(self):
        self.assertEqual(self.out.returncode, 0, self.out.stdout + self.out.stderr)

    @unittest.skipUnless(shutil.which("node"), "没有 node")
    def test_output_is_valid_js(self):
        p = self.q / "replays/web/demo/20-promote.spec.mjs"
        r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_return_becomes_const(self):
        self.assertIn("const returned = await page.evaluate", self.steps["s1"])
        self.assertNotRegex(self.spec, r"(?m)^\s{4}return\b")

    def test_request_candidates(self):
        s1 = self.steps["s1"]
        self.assertIn('net.wait(_m, "/api/item/create")', s1)
        self.assertIn("expect(_r1.status).toBe(200)", s1)
        self.assertIn("expect(_r1.res?.code).toBe(0)", s1)
        self.assertIn("const _m = net.mark()", s1)
        self.assertNotIn("/api/item/list", self.cands("s1"), "只读的请求、预期里没写的不生成")

    def test_volatile_body_fields_dropped(self):
        self.assertNotIn("created_at", self.cands("s1"))

    def test_layout_values_dropped(self):
        self.assertNotIn("height", self.cands("s1"))

    def test_typed_name_uses_name_helper(self):
        self.assertIn("name(", self.cands("s1"))
        self.assertNotIn(RUN, self.steps["s1"], "写死的运行编号回放时对不上")

    def test_setup_value_becomes_reference(self):
        self.assertIn("setup.d.name", self.steps["s2"])

    def test_setup_ref_keeps_type(self):
        """setup 造的 id 是数字，请求体里是字符串：写成 String(setup.d.id)；不是 id 的短数字（count: 7）不换。"""
        self.assertIn("expect(_r1.body).toMatchObject({ id: String(setup.d.id), count: 7 })", self.steps["s2"])

    def test_short_id_in_step_code_path(self):
        self.assertIn("await page.goto(`/demo/item/${setup.d.id}`)", self.steps["s2"])

    def test_known_bug_detail_optional(self):
        """已知 bug 的用例：known_bug 只写 step 和 record，不生成 detail_contains 的 TODO。"""
        kb = CASE.replace("name: promote 的夹具", "name: promote 的夹具（已知 bug）\ntags: [known-bug]\nbug: web/demo/bug-double-save.md") \
                 .replace("    conflict: '现在是 Items'", "    bug: web/demo/bug-double-save.md")
        write(self.q / "tests/web/demo/21-kb.yaml", kb)
        out = h.run("web.py", "promote", "--run", RUN, "--test", "t1", "--to", "replays/web/demo/21-kb", project=self.q)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        rec = json.loads((self.q / "replays/web/demo/21-kb.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["known_bug"], {"step": "s3", "record": "web/demo/bug-double-save.md"})

    def test_uuid_becomes_regex(self):
        self.assertIn("expect.stringMatching(/^[0-9a-f-]{36}$/)", self.steps["s2"])

    def test_dialog_title_candidate(self):
        self.assertIn('getByRole("dialog", { name: `Confirm ${setup.d.name}` })', self.steps["s2"])

    def test_failed_conflict_step_is_pending_without_candidates(self):
        self.assertEqual([p["step"] for p in self.rec.get("pending", [])], ["s3"])
        self.assertNotIn("候选（自动）", self.steps["s3"])
        self.assertIn("TODO 这一步这次没过", self.steps["s3"])

    def test_control_candidates(self):
        s4 = self.steps["s4"]
        self.assertIn('await api("/api/item/list"', s4)
        self.assertIn('expect(net.find(_m, "/api/item/create")).toHaveLength(0)', s4)

    def test_every_candidate_marked(self):
        for sid, code in self.steps.items():
            for line in code.splitlines():
                if line.strip().startswith(("expect(", "await expect(", "const [_r")):
                    self.assertIn("候选（自动）", line, f"{sid}: {line}")

    def test_trailing_space_kept_in_name(self):
        """运行编号后面的部分原样留着（以前 .strip() 裁掉末尾空格，生成的检查回放时必定失败）。"""
        self.assertIn('name("A ")', self.steps["s1"])

    def test_short_setup_id_becomes_reference(self):
        """3 位以内的 setup id（这里是 7）在 id 类字段上也换成引用（以前只认 4 位以上的，回放时新造的 id 对不上）。"""
        self.assertIn("id: setup.d.id", self.steps["s2"])

    def test_short_setup_id_in_start_url(self):
        """起始页里作为路径一段的短 id 也换成 {{d.id}}。"""
        self.assertEqual(self.rec["url"], "http://127.0.0.1:9/demo/item/{{d.id}}")

    def test_pending_without_detail_todo(self):
        """pending 不生成 detail_contains 的 TODO：失败信息可选，不写时这一步任何检查没过都算待拍板。"""
        self.assertNotIn("detail_contains", self.rec["pending"][0])

    def test_rerun_keeps_existing_spec(self):
        spec = self.q / "replays/web/demo/20-promote.spec.mjs"
        spec.write_text(spec.read_text(encoding="utf-8") + "// 手改过\n", encoding="utf-8")
        out = h.run("web.py", "promote", "--run", RUN, "--test", "t1", "--to", "replays/web/demo/20-promote", "--force", project=self.q)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertTrue(spec.read_text(encoding="utf-8").endswith("// 手改过\n"))
        self.assertTrue((self.q / "replays/web/demo/20-promote.spec.draft.mjs").exists())


class PromoteHelpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q, cls.tmp = h.make_project(overlay=False)
        cls.web = h.load("web", cls.q)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def js(self, values=()):
        return self.web.JS(list(values), "AI-QA", RUN)

    def test_string_name(self):
        self.assertEqual(self.js().string(f"{LEAD} 主数据"), 'name("主数据")')
        self.assertEqual(self.js().string(LEAD), "name()")

    def test_string_setup_whole_and_inside(self):
        js = self.js([("p.name", f"{LEAD} 主数据")])
        self.assertEqual(js.string(f"{LEAD} 主数据"), "setup.p.name")
        self.assertEqual(js.string(f"Copy of {LEAD} 主数据"), "`Copy of ${setup.p.name}`")

    def test_string_volatile_regex(self):
        self.assertEqual(self.js().string("at 2026-12-06T10:00:00Z"), r"expect.stringMatching(/^at \d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}\S*$/)")

    def test_regex_escapes_newline(self):
        self.assertNotIn("\n", self.js().regex("a\n2026-12-06"))

    def test_value_big_int_any_number(self):
        self.assertEqual(self.js().value(1733486400000), "expect.any(Number)")

    def test_setup_values_skip_plain_words(self):
        vals = dict(self.web.setup_values({"p": {"kind": "proposal", "id": 12817, "name": f"{LEAD} x"}}))
        self.assertIn("p.id", vals)
        self.assertNotIn("p.kind", vals, "没有数字的普通词会误换")

    def test_use_setup(self):
        code = 'await page.goto("/detail/12817"); await x.fill("AI-QA 20261206-09-rt 名字");'
        out = self.web.use_setup(code, [("p.id", "12817")], LEAD)
        self.assertIn("`/detail/${setup.p.id}`", out)
        self.assertIn("`${name()} 名字`", out)

    def test_no_return(self):
        n = []
        out = self.web.no_return("const a = 1;\nreturn { a };\nif (x) {\n  return 2;\n}", n)
        self.assertIn("const returned = { a };", out)
        self.assertIn("  return 2;", out, "函数里面的 return 不动")
        self.assertEqual(n, [1])


if __name__ == "__main__":
    unittest.main()
