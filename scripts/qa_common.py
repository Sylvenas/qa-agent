"""qa-agent 引擎的公共部分：找项目目录、读配置、检查格式版本、代码仓库在哪、命令怎么写。

引擎（本仓库，挂在 ~/.claude/skills/qa-agent）只放方法和工具；每个项目自己的东西放在项目里的 `.qa-agent/`：
config.yaml、knowledge/、tests/、replays/、data/、runs/。脚本从当前目录往上找 `.qa-agent/config.yaml`，
也可以用环境变量 QA_AGENT_PROJECT 指定（写到 .qa-agent 这一层）。
"""
from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

# 项目目录（.qa-agent/）的格式版本。只加可选字段不升；改了会让老项目出错的格式才升，同时在 init.py 的 MIGRATIONS 里写升级办法。
FORMAT = 1
ENGINE = Path(__file__).resolve().parent.parent
_LINK = Path.home() / ".claude" / "skills" / "qa-agent"
# 装好时引擎挂在 ~/.claude/skills/qa-agent（允许列表按这个路径写）；没挂上就用引擎实际所在的目录
SKILL_HOME = "~/.claude/skills/qa-agent" if _LINK.exists() and _LINK.resolve() == ENGINE else str(ENGINE)


def cmd(script: str) -> str:
    """给人看的命令写法。"""
    return f"python3 {SKILL_HOME}/scripts/{script}"


BUILTIN_DRIVERS = ("playwright", "agent-device", "hurl")   # 引擎自带的录制执行工具（录制 JSON 的 driver）
_EXECUTORS: dict[tuple[str, str], object] = {}


def project_executor(qa: Path, name: str | None):
    """项目自己的执行工具（某个 App 自己的测试服务这类，不进引擎）：`.qa-agent/executors/<名字>/executor.py`。
    没有这个文件返回 None。引擎按名字把回放、录制检查、自检转交给它，它可以有这些（都可选）：
      replay_case(qa, cfg, rec, rec_path, run_dir, run_id, test_id, timeout) -> {verdict, detail, steps, cleanup}
      lint_recording(path, rec, old) -> {"problems": [(级别, 步骤, 说明)], "weak": [说明]}；old(p) 给出 p 在上次提交里的内容（没有就 None）
      lint_case(case, cfg) -> [(级别, 步骤, 说明)]
      doctor(qa, cfg) -> [("ok" | "warn" | "fail", 说明, 下一步)]
    加载时引擎的 scripts/ 在 sys.path 里，可以直接 import qa_common、accounts 等。"""
    if not name:
        return None
    key = (str(qa), str(name))
    if key not in _EXECUTORS:
        f = qa / "executors" / str(name) / "executor.py"
        mod = None
        if f.exists():
            import importlib.util
            scripts = str(Path(__file__).resolve().parent)
            if scripts not in sys.path:
                sys.path.insert(0, scripts)
            if str(f.parent) not in sys.path:
                sys.path.insert(0, str(f.parent))   # 它自己目录里的模块（executor.py 旁边的脚本）
            spec = importlib.util.spec_from_file_location(f"qa_project_executor_{re.sub(r'[^A-Za-z0-9_]', '_', str(name))}", f)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        _EXECUTORS[key] = mod
    return _EXECUTORS[key]


def project_executors(qa: Path) -> dict[str, object]:
    d = qa / "executors"
    names = sorted(p.parent.name for p in d.glob("*/executor.py")) if d.is_dir() else []
    return {n: m for n in names if (m := project_executor(qa, n))}


def is_sidecar(p: Path) -> bool:
    """录制的附带文件（如 <名字>.expected.json）：两段后缀、里面又不是录制（没有 case 和 steps）。扫目录找录制时跳过。"""
    if len(p.suffixes) < 2:
        return False
    try:
        import json
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    return not (isinstance(d, dict) and isinstance(d.get("steps"), list) and "case" in d)


def find_project(start: Path | None = None) -> Path | None:
    env = os.environ.get("QA_AGENT_PROJECT")
    if env:
        p = Path(env).expanduser().resolve()
        if p.name != ".qa-agent" and (p / ".qa-agent" / "config.yaml").exists():
            p = p / ".qa-agent"
        return p if (p / "config.yaml").exists() else None
    cur = (start or Path.cwd()).resolve()
    for d in [cur, *cur.parents]:
        if d.name == ".qa-agent" and (d / "config.yaml").exists():
            return d
        if (d / ".qa-agent" / "config.yaml").exists():
            return d / ".qa-agent"
    return None


def project(check: bool = True) -> Path:
    """项目的 .qa-agent 目录；check 时顺便核对格式版本，对不上直接退出（init.py 用 check=False）。"""
    p = find_project()
    if p is None:
        sys.exit(f"从当前目录往上找不到 .qa-agent/config.yaml。新项目先在项目根目录跑：{cmd('init.py')}")
    if check:
        check_format(read_config(p), p)
    return p


def read_config(qa: Path) -> dict:
    return yaml.safe_load((qa / "config.yaml").read_text(encoding="utf-8")) or {}


def check_format(cfg: dict, qa: Path) -> None:
    f = cfg.get("format")
    if f is None:
        sys.exit(f"{qa} 还是拆分前的格式（config.yaml 没有 format）：先跑 {cmd('init.py')} --upgrade")
    if not isinstance(f, int):
        sys.exit(f"{qa}/config.yaml 的 format 要是整数，现在是 {f!r}")
    if f < FORMAT:
        sys.exit(f"{qa} 是第 {f} 版格式，引擎是第 {FORMAT} 版：先跑 {cmd('init.py')} --upgrade")
    if f > FORMAT:
        sys.exit(f"{qa} 是第 {f} 版格式，引擎只认到第 {FORMAT} 版：先更新引擎（cd {ENGINE} && git pull）")


def config(qa: Path | None = None) -> dict:
    qa = qa or project()
    cfg = read_config(qa)
    check_format(cfg, qa)
    return cfg


def main_checkout_root(qa: Path) -> Path:
    """项目所在 git 仓库的主 checkout 根目录（在 worktree 里也返回主 checkout）；不在 git 里就是 .qa-agent 的上一层。"""
    out = subprocess.run(["git", "-C", str(qa), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return qa.parent
    return Path(out.stdout.strip()).parent


def code_repos(cfg: dict, qa: Path) -> dict[str, dict]:
    """config.yaml 的 code：被测代码在哪个仓库、测试环境部署哪个分支。

    code:
      web: develop                       # 简写：仓库在 code_root/web，分支 develop
      api: { path: services/api, branch: main }
    code_root 不写时是项目所在 git 仓库的主 checkout 根目录（worktree 里没有代码仓库时也找得到）；相对路径相对它。
    """
    base = main_checkout_root(qa)
    root = cfg.get("code_root")
    root = (base / root).resolve() if root and not Path(str(root)).is_absolute() else Path(root) if root else base
    out = {}
    for name, v in (cfg.get("code") or {}).items():
        if isinstance(v, dict):
            out[name] = {"path": (root / v.get("path", name)).resolve(), "branch": v.get("branch", "main")}
        else:
            out[name] = {"path": (root / name).resolve(), "branch": str(v)}
    return out


def data_conf(cfg: dict) -> dict:
    """造数：前缀、项目的造数接口文件、能造和删的类型（类型 → 造它要的参数）。"""
    d = cfg.get("data") or {}
    return {"prefix": d.get("prefix", "AI-QA"), "adapter": d.get("adapter"), "kinds": d.get("kinds") or {}}


def user_tag(qa: Path | None = None) -> str:
    """运行编号里的个人标识：同事共用测试账号时，靠它分清是谁造的数据，清理时只删自己的。
    依次取：环境变量 QA_AGENT_USER、项目的 .qa-agent/local.yaml 的 user（不进 git）、git 的 user.email @ 前面的部分。"""
    raw = os.environ.get("QA_AGENT_USER")
    if not raw and qa and (qa / "local.yaml").exists():
        raw = (yaml.safe_load((qa / "local.yaml").read_text(encoding="utf-8")) or {}).get("user")
    if not raw:
        out = subprocess.run(["git", "config", "user.email"], capture_output=True, text=True)
        raw = out.stdout.strip().split("@")[0] if out.returncode == 0 else ""
    tag = re.sub(r"[^a-z0-9]", "", str(raw or "").lower())[:12]
    return tag or "me"


def new_run_id(qa: Path, runs: Path | None = None) -> str:
    """YYYYMMDD-NN-<个人标识>，如 20261130-01-xt。"""
    runs = runs or qa / "runs"
    day, tag = dt.date.today().strftime("%Y%m%d"), user_tag(qa)
    n = 1
    while (runs / f"{day}-{n:02d}-{tag}").exists():
        n += 1
    return f"{day}-{n:02d}-{tag}"


# ---------- 网页的执行工具 ----------

PW_DIR = ENGINE / "executors" / "playwright"


def web_executor(cfg: dict) -> str:
    """网页用哪个执行工具：config.yaml 的 executors.web，默认 playwright；写 ego 是旧做法（0.7 起不再维护）。"""
    return str((cfg.get("executors") or {}).get("web") or "playwright")


def env_hosts(cfg: dict) -> list[str]:
    """测试环境的域名（env 里所有网址的域名）：取证时这些域名上的接口请求都留，不只留和页面同一主域名的。"""
    from urllib.parse import urlparse
    out = []
    for v in (cfg.get("env") or {}).values():
        if isinstance(v, str) and v.startswith("http"):
            h = urlparse(v).hostname
            if h and h not in out:
                out.append(h)
    return out


def target_conf(cfg: dict, target: str | None) -> dict:
    """被测功能在哪个域名上、用什么设备：{ origin, device, url }。
    targets.<功能>.base 写 env 里的 key（如 h5、web_alt）或完整网址，默认 env.web；
    device 写 Playwright 的设备名（如 "iPhone 13"），不写是桌面浏览器。"""
    env = cfg.get("env") or {}
    t = (cfg.get("targets") or {}).get(target or "") or {}
    base = t.get("base") or "web"
    origin = base if str(base).startswith("http") else env.get(base)
    if not origin:
        raise RuntimeError(f"targets.{target}.base 是 {base}，但 config.yaml 的 env 里没有 {base}")
    return {"origin": str(origin).rstrip("/"), "device": t.get("device"), "url": t.get("url")}


def node() -> str:
    import shutil
    return shutil.which("node") or "node"
