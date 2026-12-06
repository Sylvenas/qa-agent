"""回归测试的共用工具：建临时项目、起本地站点、跑引擎脚本。测试不碰任何真实项目和测试环境。"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ENGINE = TESTS.parent
SCRIPTS = ENGINE / "scripts"
FIXTURES = TESTS / "fixtures"
USER = "rt"  # 运行编号里的个人标识

CONFIG = """format: 1
env:
  name: test
  web: {web}
  home: /demo
identity: null
targets:
  demo: {{ platform: web, url: /demo }}
  demo2: {{ platform: web, url: /demo }}
  demo3: {{ platform: web, url: /demo }}
executors:
  web: playwright
playwright:
  settle_ms: 3000
defaults:
  role: tester
data:
  prefix: "AI-QA"
  adapter: data/adapter.mjs
  kinds:
    item: []
"""


def env(project: Path) -> dict:
    return {**os.environ, "QA_AGENT_PROJECT": str(project), "QA_AGENT_USER": USER, "PYTHONDONTWRITEBYTECODE": "1"}


def make_project(web: str = "http://127.0.0.1:9", overlay: bool = True) -> tuple[Path, tempfile.TemporaryDirectory]:
    """临时项目：init.py 建好空项目，换上测试用的 config.yaml，叠上 fixtures/project（用例、录制、造数接口）。
    返回 (.qa-agent 目录, TemporaryDirectory)；调用方负责 cleanup()。"""
    tmp = tempfile.TemporaryDirectory(prefix="qa-agent-rt-")
    root = Path(tmp.name)
    out = subprocess.run([sys.executable, str(SCRIPTS / "init.py"), str(root), "--web", web, "--prefix", "AI-QA", "--role", "tester"],
                         capture_output=True, text=True, env={**os.environ, "QA_AGENT_USER": USER})
    if out.returncode != 0:
        raise RuntimeError(f"init.py 失败：{out.stdout}{out.stderr}")
    q = root / ".qa-agent"
    (q / "config.yaml").write_text(CONFIG.format(web=web), encoding="utf-8")
    if overlay:
        shutil.copytree(FIXTURES / "project", q, dirs_exist_ok=True)
        fill_case_hashes(q)
    return q, tmp


def fill_case_hashes(q: Path) -> None:
    """夹具里的录制按现在的用例算 case_hash（夹具里写的是占位）。"""
    replay = load("replay", q)
    for f in (q / "replays").rglob("*.json"):
        rec = json.loads(f.read_text(encoding="utf-8"))
        rec["case_hash"] = replay.case_hash(q / rec["case"])
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load(name: str, project: Path):
    """按这个项目重新 import 引擎脚本（replay.py、report.py 在 import 时就定下项目目录）。"""
    os.environ["QA_AGENT_PROJECT"] = str(project)
    os.environ["QA_AGENT_USER"] = USER
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    for m in (name, "qa_common"):
        sys.modules.pop(m, None)
    return importlib.import_module(name)


def run(script: str, *args: str, project: Path, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], capture_output=True, text=True,
                          env=env(project), cwd=str(project), timeout=timeout)


class Site:
    """本地站点（fixtures/site/server.mjs）：with Site() as s: s.url、s.state()。"""

    def __enter__(self) -> "Site":
        node = shutil.which("node") or "node"
        self.p = subprocess.Popen([node, str(FIXTURES / "site" / "server.mjs")], stdout=subprocess.PIPE, text=True)
        line = self.p.stdout.readline().strip()
        if not line.startswith("PORT "):
            self.p.kill()
            raise RuntimeError(f"本地站点没起来：{line}")
        self.url = f"http://127.0.0.1:{line.split()[1]}"
        return self

    def state(self) -> dict:
        import urllib.request
        req = urllib.request.Request(self.url + "/api/_state", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def __exit__(self, *exc) -> None:
        self.p.terminate()
        try:
            self.p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.p.kill()


def playwright_ready() -> str | None:
    """引擎的 Playwright 装好了没有；没装返回原因（端到端测试跳过）。"""
    if not (ENGINE / "executors" / "playwright" / "node_modules" / "@playwright" / "test").exists():
        return "引擎的 Playwright 没装（python3 scripts/install.py）"
    if not shutil.which("node"):
        return "没有 node"
    return None
