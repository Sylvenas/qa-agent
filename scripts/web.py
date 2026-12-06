#!/usr/bin/env python3
"""qa-agent 网页路线（Playwright）：AI 执行用例时开浏览器会话、每步取证；回放 Playwright 录制；给别的脚本跑浏览器作业。
用法见引擎的 executors/playwright/README.md。在项目目录里跑：

  web.py open  --run <id> --test t1 [--role R] [--target 功能] [--url /路径] [--session 名字] [--device "iPhone 13"] [--headed] [--mock 规则.json] [--trace]
                 开一个浏览器会话（一个角色一个；同一条用例要两个角色同时在线时开两个，用 --session 区分）
  web.py step  --run <id> --test t1 s3 [脚本.mjs | -] [--session 名字] [--settle-ms 20000] [--control '{"url": "/…/query/", "body": {}}']
                 执行这一步的操作并取证（截图、请求和返回、页面状态）；脚本不给或写 - 时从标准输入读
  web.py run   --run <id> --test t1 [脚本.mjs | -] [--session 名字]      只执行、不取证（先看一眼页面、读数据）
  web.py close --run <id> [--test t1 | --session 名字 | --all]         关会话（登录态存回 .auth/）
  web.py status                                                       哪些会话开着
  web.py auth  [--role R …]                                           核对、刷新各角色的登录态（doctor.py --login 也调）
  web.py auth  --role R --manual                                      开一个有界面的浏览器，请人登录一次这个角色（账号表里没写密码的），存下登录态
  web.py promote --run <id> --test t1 --to replays/web/<功能>/<用例文件名> [--force]
                 从这次 AI 执行的步骤脚本生成录制（JSON + .spec.mjs 草稿），检查要自己补
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

PW = qa_common.PW_DIR
CLI = PW / "node_modules" / "@playwright" / "test" / "cli.js"


def qa() -> Path:
    return qa_common.project()


def env_info(q: Path, cfg: dict) -> dict:
    """给浏览器那边的项目信息（同 qa.py env）：密码不在里面，要登录时由 host.mjs 自己调 accounts.py 取。"""
    dc = qa_common.data_conf(cfg)
    return {
        "engine": str(qa_common.ENGINE), "project": str(q), "python": sys.executable,
        "web": ((cfg.get("env") or {}).get("web") or "").rstrip("/"),
        "identity": cfg.get("identity"), "login": cfg.get("login"),
        "user": qa_common.user_tag(q), "hosts": qa_common.env_hosts(cfg),
        "data": {"prefix": dc["prefix"], "adapter": str((q / dc["adapter"]).resolve()) if dc["adapter"] else None, "kinds": dc["kinds"]},
    }


def helpers_path(q: Path, cfg: dict) -> str | None:
    h = (cfg.get("playwright") or {}).get("helpers")
    return str((q / h).resolve()) if h else None


def installed() -> str | None:
    """Playwright 装好了没有；没装返回说明。"""
    if not CLI.exists():
        return f"引擎的 Playwright 没装：cd {PW} && npm install && npx playwright install chromium"
    return None


# ---------- 跑一个进程，超时连同子进程一起结束 ----------

def _run(cmd: list[str], timeout: int, log: Path, env: dict | None = None, cwd: Path | None = None) -> str | None:
    with log.open("wb") as fout:
        p = subprocess.Popen(cmd, stdout=fout, stderr=subprocess.STDOUT, start_new_session=True, env=env, cwd=cwd)
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            with log.open("a", encoding="utf-8") as f:
                f.write(f"\n超时（{timeout}s），已结束进程组\n")
            return None
    return log.read_text(encoding="utf-8", errors="replace")


def run_job(run_dir: Path, name: str, module: Path, call: str, job: dict, timeout: int) -> dict | None:
    """把一份作业交给 Playwright（executors/playwright/job.mjs）执行，返回 QA_RESULT；超时或没有结果返回 None。"""
    q = qa()
    cfg = qa_common.config(q)
    info = env_info(q, cfg)
    job = {**{k: info[k] for k in ("project", "engine", "python", "identity", "login")}, "base": info["web"], **job}
    jobs = run_dir / ".jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    jf = jobs / f"{name}.json"
    jf.write_text(json.dumps({"module": str(module), "call": call, "job": job}, ensure_ascii=False), encoding="utf-8")
    out = _run([qa_common.node(), str(PW / "job.mjs"), str(jf)], timeout, jobs / f"{name}.log", cwd=PW)
    if out is None:
        return None
    for line in reversed(out.splitlines()):
        if line.startswith("QA_RESULT "):
            try:
                return json.loads(line[len("QA_RESULT "):])
            except json.JSONDecodeError:
                return None
    return None


# ---------- 回放 Playwright 录制 ----------

def load_yaml(p: Path) -> dict:
    d = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    return d if isinstance(d, dict) else {}


def replay_case(q: Path, cfg: dict, rec: dict, rec_path: Path, run_dir: Path, run_id: str, test_id: str, timeout: int) -> dict:
    """回放一条 driver: playwright 的录制，返回和 replay-runtime 一样的结果：{ verdict, detail, steps, cleanup, identity }。"""
    problem = installed()
    if problem:
        return {"verdict": "env", "detail": problem, "steps": [], "cleanup": []}
    script = rec_path.parent / str(rec.get("script") or "")
    if not rec.get("script") or not script.exists():
        return {"verdict": "error", "detail": f"录制写错：script 指向的 {rec.get('script')} 不存在", "steps": [], "cleanup": []}
    case_file = q / rec["case"]
    case = load_yaml(case_file)
    try:
        tc = qa_common.target_conf(cfg, case.get("target"))
    except RuntimeError as e:
        return {"verdict": "env", "detail": str(e), "steps": [], "cleanup": []}
    mock = None
    if case.get("mock"):
        import mock as mockpy
        mock = run_dir / f"{test_id}-mock.json"
        mock.write_text(json.dumps(mockpy.rules_of(case_file), ensure_ascii=False, indent=2), encoding="utf-8")
    teardown = list(case.get("teardown") or []) + [s["make"] for s in case.get("setup") or [] if isinstance(s, dict) and s.get("make")]
    rec_key = f"{rec_path.parent.name}--{rec_path.stem}"
    job = {"rec": rec, "env": env_info(q, cfg), "runDir": str(run_dir), "runId": run_id, "testId": test_id, "recKey": rec_key,
           "role": rec.get("role") or case.get("role"), "origin": tc["origin"], "device": tc["device"], "script": str(script.resolve()),
           "timeoutMs": timeout * 1000, "helpers": helpers_path(q, cfg), "mock": str(mock) if mock else None,
           "teardown": sorted(set(teardown), key=teardown.index),
           "setup": [x for x in case.get("setup") or [] if isinstance(x, dict) and x.get("make")]}
    jobs = run_dir / ".jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    jf = jobs / f"{test_id}.pw.json"
    jf.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    result = run_dir / f"{test_id}.result.json"
    result.unlink(missing_ok=True)
    log = jobs / f"{test_id}.pw.log"
    out = _run([qa_common.node(), str(CLI), "test", "--config", str(PW / "replay.config.mjs")], timeout + 60, log,
               env={**os.environ, "QA_JOB": str(jf)}, cwd=PW)
    if result.exists():
        return json.loads(result.read_text(encoding="utf-8"))
    tail = (out or "")[-600:] if out else "超时"
    return {"verdict": "error", "detail": f"回放进程没写出结果（{tail.strip()[-300:]}），日志 .jobs/{log.name}", "steps": [], "cleanup": []}


# ---------- 录制代码的解析（lint 和 promote 用）----------

STEP_RE = re.compile(r"""\bstep\(\s*["'`]([A-Za-z0-9_-]+)["'`]""")
CHECK_RE = re.compile(r"\bexpect(?:\.soft|\.poll)?\s*\(")


def spec_steps(text: str) -> dict[str, str]:
    """录制代码里每个 step("sN", …) 的代码（到下一个 step 之前）。"""
    marks = [(m.start(), m.group(1)) for m in STEP_RE.finditer(text)]
    out = {}
    for i, (pos, sid) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        out[sid] = text[pos:end]
    return out


def spec_checks(text: str, whole: str | None = None) -> list[str]:
    """检查：expect(…) 所在的行；给了整份代码时，调用了代码里自己定义、含 expect 的函数（如 const tryName = async …）也算。"""
    out = [l.strip() for l in text.splitlines() if CHECK_RE.search(l) and not l.lstrip().startswith("//")]  # 注释里的不算
    if whole is not None:
        for name in helper_checks(whole):
            if re.search(rf"\b{re.escape(name)}\(", text):
                out.append(f"{name}(…)")
    return out


HELPER_RE = re.compile(r"(?:const|let)\s+(\w+)\s*=\s*async\b|async\s+function\s+(\w+)")


def helper_checks(text: str, pattern: re.Pattern | None = None) -> set[str]:
    """录制代码里自己定义、函数体里有 expect（或 pattern）的函数名（到下一个函数定义或 step( 为止算它的函数体）。"""
    marks = [(m.start(), m.group(1) or m.group(2)) for m in HELPER_RE.finditer(text)]
    ends = sorted([m.start() for m in STEP_RE.finditer(text)] + [pos for pos, _ in marks])
    out = set()
    for pos, name in marks:
        end = next((e for e in ends if e > pos), len(text))
        if (pattern or CHECK_RE).search(text[pos:end]):
            out.add(name)
    return out


def loose(code: str) -> str:
    """代码里的正则写法还原成文字（\\s+ → 空格，\\. → .），找预期里的文字时用。"""
    t = re.sub(r"\\s[+*]", " ", code)
    return re.sub(r"\\([.()\[\]?*+|^$/-])", r"\1", t)


QUOTE_RE = re.compile(r"「([^」]+)」|“([^”]+)”")
REQUEST_RE = re.compile(r"请求|接口|/user/service/|/api/|\bGET\b|\bPOST\b")


def named(lit: str, code: str) -> bool:
    """预期里写「<前缀> {{run}} 后缀」、代码里用 name("后缀") 生成同一个名字的，算检查到了。"""
    if "{{run}}" not in lit or "name(" not in code:
        return False
    suffix = lit.split("{{run}}", 1)[1].strip()
    return not suffix or suffix in code


SETUP_EXPR = r"(?:String\(|Number\()?setup\.([A-Za-z_][\w.\[\]]*)\)?"


def render(code: str, prefix: str) -> str:
    """把代码里生成文字的写法换成预期里的写法，好和预期里引号中的文字对上：
    name("取消") → 「<前缀> {{run}} 取消」，setup.g.name → 「{{g.name}}」（模板字符串的 ${…} 里的也换，去掉 ${ }）。"""
    lead = f"{prefix} {{{{run}}}}"
    t = re.sub(r"""\$\{\s*name\(\s*(["'`])((?:\\.|(?!\1).)*)\1\s*\)\s*\}""", lambda m: f"{lead} {m.group(2)}", code)
    t = re.sub(r"\$\{\s*name\(\s*\)\s*\}", lead, t)
    t = re.sub(r"\$\{\s*" + SETUP_EXPR + r"\s*\}", lambda m: "{{" + m.group(1) + "}}", t)
    t = re.sub(r"""\bname\(\s*(["'`])((?:\\.|(?!\1).)*)\1\s*\)""", lambda m: f'"{lead} {m.group(2)}"', t)
    t = re.sub(r"\bname\(\s*\)", f'"{lead}"', t)
    t = re.sub(r"\b" + SETUP_EXPR, lambda m: "{{" + m.group(1) + "}}", t)
    # 用 + 拼起来的："a" + "b"、setup.d.name + " ($15.00)" 连成一段
    t = re.sub(r"""(["'`])\s*\+\s*(["'`])""", "", t)
    t = re.sub(r"""\}\}\s*\+\s*["'`]""", "}}", t)
    return re.sub(r"""["'`]\s*\+\s*\{\{""", "{{", t)


def templated(lit: str, code: str) -> bool:
    """代码里拼出来的文字（模板字符串，如 `Edit ${n} Email Template`）能拼成预期里的这段：${…} 当任意文字，固定部分至少 4 个字。"""
    for m in re.finditer(r"`((?:\\.|[^`\\])*)`", code):
        parts = re.split(r"\$\{[^}]*\}", m.group(1))
        if len(parts) < 2 or sum(len(x.strip()) for x in parts) < 4:
            continue
        if re.fullmatch(".+?".join(re.escape(x) for x in parts), lit, re.S):
            return True
    return False


def spec_gaps(expect, body: str, whole: str = "", prefix: str = "AI-QA") -> list[str]:
    """预期里回放没检查的：引号里的文字没出现在这一步的代码里（也看代码开头定义的常量、函数）；预期说到请求，代码里却没看请求。
    代码里用 name()、setup.<as>.<字段>、模板字符串拼出来的文字也算出现了。"""
    if not expect:
        return []
    text = expect if isinstance(expect, str) else json.dumps(expect, ensure_ascii=False)
    first = STEP_RE.search(whole)
    seen = loose(body + "\n" + (whole[:first.start()] if first else ""))
    shown = render(seen, prefix)
    out = []
    for m in QUOTE_RE.finditer(text):
        lit = next(g for g in m.groups() if g)
        if lit in seen or lit in shown or REQUEST_RE.search(lit) or named(lit, seen) or templated(lit, shown):
            continue
        out.append(f"预期里的「{lit}」回放不检查")
    looks = re.compile(r"\bnet\.(wait|find)\(|\bapi\(")
    via_helper = any(re.search(rf"\b{re.escape(n)}\(", body) for n in helper_checks(whole, looks)) if whole else False
    if REQUEST_RE.search(text) and not looks.search(body) and not via_helper:
        out.append("预期说到请求或接口，这一步的代码没看请求（net.wait / net.find）也没调接口（api）")
    return out


def web_dir(run_dir: Path) -> Path:
    d = run_dir / ".web"
    d.mkdir(parents=True, exist_ok=True)
    return d


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def session_info(run_dir: Path, name: str) -> dict | None:
    f = web_dir(run_dir) / f"{name}.json"
    if not f.exists():
        return None
    info = json.loads(f.read_text(encoding="utf-8"))
    if not info.get("port") or not alive(int(info.get("pid", 0))):
        return None
    return info


def post(run_dir: Path, name: str, body: dict, timeout: int = 600) -> dict:
    info = session_info(run_dir, name)
    if not info:
        sys.exit(f"会话 {name} 没开着：先 web.py open --run {run_dir.name} --test …")
    req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/", data=json.dumps(body).encode("utf-8"),
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def run_dir_of(q: Path, cfg: dict, rid: str) -> Path:
    d = q / (cfg.get("runs_dir") or "runs") / rid
    d.mkdir(parents=True, exist_ok=True)
    return d


def script_arg(a, run_dir: Path, default_name: str) -> Path:
    """脚本：给了文件就用文件；没给或写 - 就从标准输入读，存进 run 目录。"""
    if a.script and a.script != "-":
        p = Path(a.script).expanduser()
        p = p if p.is_absolute() else Path.cwd() / p
        if not p.exists():
            sys.exit(f"找不到脚本 {a.script}")
        return p.resolve()
    text = sys.stdin.read()
    if not text.strip():
        sys.exit("没有脚本：给脚本文件，或者从标准输入传（heredoc）")
    p = run_dir / default_name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def cmd_open(q: Path, cfg: dict, a) -> int:
    problem = installed()
    if problem:
        sys.exit(problem)
    run_dir = run_dir_of(q, cfg, a.run)
    name = a.session or a.test
    if session_info(run_dir, name):
        sys.exit(f"会话 {name} 已经开着；要重开先 web.py close --run {a.run} --session {name}")
    tc = qa_common.target_conf(cfg, a.target) if a.target else {"origin": ((cfg.get("env") or {}).get("web") or "").rstrip("/"), "device": None, "url": None}
    origin = (a.origin or tc["origin"]).rstrip("/")
    role = a.role or (cfg.get("defaults") or {}).get("role")
    if not role:
        sys.exit("要给 --role（或者在 config.yaml 写 defaults.role）")
    url = a.url if a.url is not None else (tc["url"] or (cfg.get("env") or {}).get("home") or "/")
    conf = {"env": env_info(q, cfg), "role": role, "origin": origin, "device": a.device or tc["device"], "url": url,
            "runDir": str(run_dir), "runId": a.run, "test": a.test, "name": name, "headed": a.headed,
            "mock": str(Path(a.mock).resolve()) if a.mock else None, "trace": a.trace, "hosts": qa_common.env_hosts(cfg),
            "helpers": helpers_path(q, cfg), "target": a.target, "settleMs": ((cfg.get("playwright") or {}).get("settle_ms"))}
    wd = web_dir(run_dir)
    cf = wd / f"{name}.cfg.json"
    cf.write_text(json.dumps(conf, ensure_ascii=False, indent=2), encoding="utf-8")
    info_file = wd / f"{name}.json"
    info_file.unlink(missing_ok=True)
    log = (wd / f"{name}.log").open("wb")
    p = subprocess.Popen([qa_common.node(), str(PW / "session.mjs"), str(cf)], stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True, cwd=PW)
    for _ in range(480):  # 最多 4 分钟：登录核对，加上起始页最多两次各 45 秒
        time.sleep(0.5)
        if info_file.exists():
            info = json.loads(info_file.read_text(encoding="utf-8"))
            if info.get("error"):
                sys.exit(f"会话没开起来：{info['error']}")
            if info.get("port"):
                print(json.dumps({"session": name, **{k: info.get(k) for k in ("role", "who", "switched", "origin", "device", "url")}},
                                 ensure_ascii=False, indent=1))
                return 0
        if p.poll() is not None:
            sys.exit(f"会话进程退出了（{p.returncode}），日志 {wd / (name + '.log')}：\n" + (wd / f"{name}.log").read_text(encoding="utf-8", errors="replace")[-800:])
    sys.exit(f"等了 4 分钟会话还没开起来（测试环境可能很慢），日志 {wd / (name + '.log')}；会话进程可能还在后台，先 web.py close --run {a.run} --session {name} 再开")


def cmd_step(q: Path, cfg: dict, a) -> int:
    run_dir = run_dir_of(q, cfg, a.run)
    name = a.session or a.test
    test = (session_cfg(run_dir, name) or {}).get("test") or a.test
    if a.again:  # 不重做操作，只接着等页面停下来、重新取证
        res = post(run_dir, name, {"cmd": "again", "step": a.step, "settleMs": a.settle_ms})
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0 if res.get("ok") else 1
    script = script_arg(a, run_dir, f"{test}.steps/{a.step}.mjs")
    keep = run_dir / f"{test}.steps" / f"{a.step}.mjs"  # 每一步最后一次执行的脚本留下来，promote 用
    if script != keep.resolve():
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
    meta = keep.with_suffix(".meta.json")  # 这一步的 --control，promote 生成对照查询用
    if a.control:
        meta.write_text(json.dumps({"control": json.loads(a.control)}, ensure_ascii=False), encoding="utf-8")
    else:
        meta.unlink(missing_ok=True)
    body = {"cmd": "step", "step": a.step, "file": str(script), "settleMs": a.settle_ms,
            "control": json.loads(a.control) if a.control else None, "waitMs": a.wait_ms}
    res = post(run_dir, name, body)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res.get("ok") else 1


def cmd_run(q: Path, cfg: dict, a) -> int:
    run_dir = run_dir_of(q, cfg, a.run)
    name = a.session or a.test
    script = script_arg(a, run_dir, f".web/{name}-run-{dt.datetime.now():%H%M%S%f}.mjs")
    res = post(run_dir, name, {"cmd": "run", "file": str(script)})
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    return 0 if res.get("ok") else 1


def session_cfg(run_dir: Path, name: str) -> dict | None:
    f = web_dir(run_dir) / f"{name}.cfg.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def close_one(run_dir: Path, name: str) -> dict:
    info = session_info(run_dir, name)
    if not info:
        return {"session": name, "closed": "没开着"}
    try:
        res = post(run_dir, name, {"cmd": "close"}, timeout=120)
    except Exception as e:  # noqa: BLE001
        res = {"error": str(e)}
    for _ in range(40):
        if not alive(int(info["pid"])):
            break
        time.sleep(0.25)
    else:
        try:
            os.killpg(int(info["pid"]), signal.SIGTERM)
        except OSError:
            pass
    return {"session": name, **res}


def cmd_close(q: Path, cfg: dict, a) -> int:
    run_dir = run_dir_of(q, cfg, a.run)
    names = [p.stem for p in web_dir(run_dir).glob("*.json") if not p.name.endswith(".cfg.json")] if a.all else [a.session or a.test]
    for n in names:
        print(json.dumps(close_one(run_dir, n), ensure_ascii=False))
    return 0


def cmd_status(q: Path, cfg: dict, a) -> int:
    runs = q / (cfg.get("runs_dir") or "runs")
    found = 0
    for f in sorted(runs.glob("*/.web/*.json")):
        if f.name.endswith(".cfg.json"):
            continue
        info = session_info(f.parent.parent, f.stem)
        if info:
            found += 1
            print(f"{f.parent.parent.name}  {f.stem}  {info.get('role')}  {info.get('who')}  {info.get('origin')}  pid {info.get('pid')}")
    if not found:
        print("没有开着的会话")
    return 0


def check_roles(q: Path, cfg: dict, roles: list[str]) -> list[dict]:
    """核对、刷新各角色的登录态（访客：确认不带登录态）。返回 [{ role, ok, who?, switched?, problem? }]。"""
    run_dir = q / "runs" / "_doctor"
    run_dir.mkdir(parents=True, exist_ok=True)
    res = run_job(run_dir, "auth", PW / "auth.mjs", "check", {"roles": roles}, 120 + 30 * len(roles))
    if res is None:
        return [{"role": r, "ok": False, "problem": f"没有结果，日志在 {run_dir / '.jobs' / 'auth.log'}"} for r in roles]
    return res.get("roles") or [{"role": r, "ok": False, "problem": res.get("error")} for r in roles]


def cmd_auth(q: Path, cfg: dict, a) -> int:
    import accounts
    if a.manual:
        if not a.role or len(a.role) != 1:
            sys.exit("--manual 要给一个 --role")
        run_dir = q / "runs" / "_doctor"
        run_dir.mkdir(parents=True, exist_ok=True)
        print(f"在弹出的浏览器里登录角色 {a.role[0]} 的账号（最多等 5 分钟）…", flush=True)
        res = run_job(run_dir, "auth-manual", PW / "auth.mjs", "manual", {"role": a.role[0], "home": (cfg.get("env") or {}).get("home", "/")}, 400)
        if res and res.get("ok"):
            print(f"✅ {a.role[0]}：{res.get('who')}，登录态存进了 .auth/{a.role[0]}.json")
            return 0
        print(f"❌ {a.role[0]}：{(res or {}).get('problem') or '没有结果'}")
        return 1
    roles = a.role or list(accounts.load(q)["roles"])
    if not roles:
        sys.exit("accounts.local.md 里还没有角色")
    bad = 0
    for r in check_roles(q, cfg, roles):
        if r.get("ok"):
            print(f"✅ {r['role']}：" + ("访客（不带登录态）" if r.get("guest") else r.get("who") or r.get("skipped") or "") + (f"（{r['switched']}）" if r.get("switched") else ""))
        else:
            bad += 1
            print(f"❌ {r['role']}：{r.get('problem')}")
    return 1 if bad else 0


# ---------- promote：从 AI 执行的步骤脚本生成录制草稿 ----------

def body_of(script: str) -> str:
    """步骤脚本 export default async (…) => { 主体 } 的主体；认不出就整段当注释。"""
    m = re.search(r"export\s+default\s+async\s*(?:function\s*\w*)?\s*\(([^)]*)\)\s*(?:=>)?\s*\{", script)
    end = script.rfind("}")
    if not m or end <= m.end():
        return "\n".join("// " + l for l in script.splitlines())
    lines = script[m.end():end].strip("\n").splitlines()
    pad = min((len(l) - len(l.lstrip()) for l in lines if l.strip()), default=0)
    return "\n".join(l[pad:] for l in lines).strip()


RETURN_RE = re.compile(r"^return\b\s*;?\s*(.*)$")



# ---------- promote 的候选检查：从核对过的证据里生成 ----------

CAND_MARK = "候选（自动）"   # 自动生成的检查都带这个标记；核对过、留下的删掉标记（cases.py lint 见到标记会报错）
WRITE_RE = re.compile(r"/(?:add|create|update|delete|remove|save|archive|unarchive|edit|set|batch_\w+|submit|copy|duplicate|move|import|upload)(?:[/_?]|$)", re.I)
DROP_KEY = re.compile(r"time|date|_at$|uuid|token|utc_offset|timestamp|nonce", re.I)
VOLATILE = [  # 每次运行都会变的：换成正则
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"), r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}\S*"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I), r"[0-9a-f-]{36}"),
    (re.compile(r"\d{8}-\d{2,}(?:-[a-z0-9]+)?"), r"\d{8}-\d+(?:-[a-z0-9]+)?"),   # 运行编号
    (re.compile(r"\d{4}-\d{2}-\d{2}"), r"\d{4}-\d{2}-\d{2}"),
    (re.compile(r"\d{8,}"), r"\d+"),   # 长 id
]
IDENT = re.compile(r"[A-Za-z_$][\w$]*")
LAYOUT_KEY = re.compile(r"height|width|^top$|^left$|^bottom$|^right$|offset|scroll|^x$|^y$|^size$|px$|rect|bbox", re.I)  # 布局量出来的数，换个窗口就变
ID_KEY = re.compile(r"(?:^|_)(?:id|ids|ID|IDS)$|[a-z0-9](?:Id|Ids|ID)$")  # id 类字段：id、user_id、productId（不认 paid 这种）
LONG_TEXT = 80  # 请求体里超过这么长的文本不整段比（见 JS.value 的 long）


def is_long(v: str) -> bool:
    """够长、带数字的值（id、带运行编号的名字）：夹在别的文字里也认得出，不会误换。短的（3 位以内的 id）只按整个值、id 类字段认。"""
    return len(v) >= 4 and bool(re.search(r"\d", v))


def short_in(text: str, v: str) -> bool:
    """短 id 是不是作为路径的一段出现（/detail/7、?id=7）。"""
    return bool(re.search(rf"(?<=[/=]){re.escape(v)}(?=$|[/?#&\"'`])", text))


def short_sub(text: str, v: str, to: str) -> str:
    return re.sub(rf"(?<=[/=]){re.escape(v)}(?=$|[/?#&\"'`])", lambda _: to, text)


def js_re(s: str) -> str:
    s = re.sub(r"[\\^$.*+?()[\]{}|/]", lambda m: "\\" + m.group(0), s)
    return s.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


class JS:
    """把执行时看到的值写成录制里的 JS：setup 造的换成引用、带运行编号的名字换成 name()、会变的换成正则。
    types：setup 值原来是数字还是字符串（引用路径 → "int" / "str"），和执行时看到的类型不同时补 Number() / String()。"""

    def __init__(self, values: list[tuple[str, str]], prefix: str, run: str, types: dict | None = None):
        self.values, self.lead, self.types = values, f"{prefix} {run}", types or {}

    def ref(self, p: str, seen: str) -> str:
        t = self.types.get(p)
        if t is None or t == seen:
            return f"setup.{p}"
        return f"Number(setup.{p})" if seen == "int" else f"String(setup.{p})"

    def exact(self, s: str, key: str | None) -> str | None:
        """整个值等于 setup 造的某个值：长的直接认；短的（3 位以内的 id）只在 id 类字段上认，免得把 count: 7 也换掉。"""
        for p, v in self.values:
            if s == v and (is_long(v) or (key is not None and ID_KEY.search(str(key)))):
                return p
        return None

    def volatile(self, s: str) -> bool:
        return any(rx.search(s) for rx, _ in VOLATILE)

    def regex(self, s: str) -> str:
        """字符串里会变的部分换成正则，返回 /^…$/。"""
        spans = []
        for rx, pat in VOLATILE:
            for m in rx.finditer(s):
                if not any(a < m.end() and m.start() < b for a, b, _ in spans):
                    spans.append((m.start(), m.end(), pat))
        out, i = "", 0
        for a, b, pat in sorted(spans):
            out += js_re(s[i:a]) + pat
            i = b
        return "/^" + out + js_re(s[i:]) + "$/"

    def string(self, s: str, as_name: bool = False, key: str | None = None) -> str:
        """as_name：用在 getByRole 的 name 里，会变的给正则字面量，不给 expect.stringMatching。key：这个值所在的字段名。"""
        p = self.exact(s, key)
        if p:
            return self.ref(p, "str")
        # name(label) 生成「<前缀> <运行编号> <label>」：只去掉中间那个空格，label 首尾的空白（末尾空格、\t、\n）原样留着
        if s == self.lead:
            return "name()"
        if s.startswith(self.lead + " "):
            rest = s[len(self.lead) + 1:]
            if rest and not self.volatile(rest):
                return f"name({json.dumps(rest, ensure_ascii=False)})"
        hit = [(p, v) for p, v in self.values if is_long(v) and v in s]
        rest = s
        for _, v in hit:
            rest = rest.replace(v, "")
        if hit and not self.volatile(rest):
            body = s.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")
            for p, v in hit:
                body = body.replace(v, "${setup." + p + "}")
            return f"`{body}`"
        if self.volatile(s):
            r = self.regex(s)
            return r if as_name else f"expect.stringMatching({r})"
        return json.dumps(s, ensure_ascii=False)

    def value(self, v, depth: int = 0, key: str | None = None, long: bool = False) -> str | None:
        """long=True（请求体用）：长文本（超过 80 个字或带换行，如邮件正文、富文本）不整段写进检查——里面多半混着环境里的内容，
        别人一改就误判失败。带运行编号的写成 expect.stringContaining(name())，只查填进去的那段在；不带的这个字段不比（返回 None）。"""
        if long and isinstance(v, str) and (len(v) > LONG_TEXT or "\n" in v) and not self.exact(v, key):
            return "expect.stringContaining(name())" if self.lead in v else None
        if v is None or isinstance(v, bool):
            return json.dumps(v)
        if isinstance(v, int):
            p = self.exact(str(v), key)
            if p:
                return self.ref(p, "int")
            return "expect.any(Number)" if abs(v) >= 10 ** 9 else str(v)
        if isinstance(v, float):
            return repr(v)
        if isinstance(v, str):
            return self.string(v, key=key)
        if isinstance(v, list):
            return "[" + ", ".join(self.value(x, depth + 1, key, long) or "expect.anything()" for x in v) + "]"
        if isinstance(v, dict):
            items = []
            for k, x in v.items():
                if LAYOUT_KEY.search(str(k)):
                    continue
                code = self.value(x, depth + 1, str(k), long)
                if code is None:
                    continue
                name = k if IDENT.fullmatch(str(k)) else json.dumps(str(k), ensure_ascii=False)
                items.append(f"{name}: {code}")
            return "{ " + ", ".join(items) + " }"
        return json.dumps(str(v), ensure_ascii=False)


def parse_json(s):
    if not isinstance(s, str):
        return s
    try:
        return json.loads(s)
    except (json.JSONDecodeError, TypeError):
        return s


def clean_body(v):
    """请求体里每次都会变的字段（时间、uuid、token…）去掉，剩下的用 toMatchObject 比。"""
    if isinstance(v, dict):
        return {k: clean_body(x) for k, x in v.items() if not DROP_KEY.search(str(k))}
    if isinstance(v, list):
        return [clean_body(x) for x in v]
    return v


def path_of(url: str) -> str:
    return re.sub(r"^https?://[^/]+", "", url).split("?")[0]


def mentions(text: str, p: str) -> bool:
    """预期里写到了这个接口：整段路径出现，前后不接着别的路径字符（/groups/ 不算写到了 /groups/add/）。"""
    return bool(re.search(rf"(?<![\w/.-]){re.escape(p)}(?![\w/.-])", text)) or bool(p.endswith("/") and re.search(rf"(?<![\w/.-]){re.escape(p[:-1])}(?![\w/.-])", text))


def path_code(p: str, js: JS) -> str | None:
    """请求路径写进录制：setup 造的 id 换成引用；还有别的每次会变的段（页面上刚建的数据的 id）就不生成（回放时对不上）。"""
    code = use_setup(json.dumps(p, ensure_ascii=False), js.values, js.lead)
    rest = p.replace(js.lead, "")
    for _, v in js.values:
        rest = rest.replace(v, "") if is_long(v) else short_sub(rest, v, "")
    return None if js.volatile(rest) or re.search(r"/\d+(?=/|$)", rest) else code


def candidates(run_dir: Path, test: str, sid: str, expect_text: str, js: JS, returned: int) -> tuple[list[str], list[str]]:
    """一步的候选检查：(要放在步骤开头的行, 放在操作后面的行)。只给核对通过的步骤用。
    宁可少、不要错：只生成按真实语料统计留得下来的几类，并且请求按方法 + 完整路径精确对上。
    执行时脚本返回的值、结束时开着的弹窗不再生成检查（以前生成的几乎全被删改：返回值里混着随环境变的数，弹窗标题和预期重复）。"""
    head: list[str] = []
    tail: list[str] = []
    base = run_dir / f"{test}-{sid}"
    expect_text = str(expect_text or "")
    # 1. 执行时脚本返回的值：只放一行参考注释（不是候选，不用逐条处理），检查按预期自己写
    extra = base.with_name(base.name + ".extra.json")
    if returned == 1 and extra.exists():
        ex = json.loads(extra.read_text(encoding="utf-8"))
        val = ex.get("result")
        if not ex.get("error") and val is not None:
            shown = js.value(val).replace("\n", " ")   # 和检查一样的写法：setup 的值是引用、名字是 name()，抄过去也对
            tail.append(f"    // 执行时 returned = {shown[:300]}{' …' if len(shown) > 300 else ''}（参考：按预期写检查，随环境变的数不要写死）")
    # 2. 请求：看起来会改数据的接口，和预期里写到完整路径的接口；按方法 + 路径分组。--control 补发的对照请求另算
    net_file = base.with_name(base.name + ".network.json")
    meta_file = run_dir / f"{test}.steps" / f"{sid}.meta.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    reqs = json.loads(net_file.read_text(encoding="utf-8")) if net_file.exists() else []
    picked: dict[tuple[str, str], list[dict]] = {}
    for r in reqs:
        if r.get("control") or r.get("mocked"):
            continue
        p = path_of(r.get("url", ""))
        if p and (WRITE_RE.search(p) or mentions(expect_text, p)):
            picked.setdefault(((r.get("method") or "GET").upper(), p), []).append(r)
    n = 0
    waits = 0
    for (method, p), rs in picked.items():
        pc = path_code(p, js)
        if pc is None:
            continue
        n += 1
        waits += 1
        r = rs[0]
        v = f"_r{n}"
        write = bool(WRITE_RE.search(p))
        count = f", {{ count: {len(rs)} }}" if write and len(rs) > 1 else ""  # 读接口发几次随页面刷新变，只等一个
        tail.append(f"    const [{v}] = await net.wait(_m, {{ method: {json.dumps(method)}, path: {pc} }}{count}); // {CAND_MARK}：执行时发了 {len(rs)} 次")
        if r.get("status") is not None:
            tail.append(f"    expect({v}.status).toBe({r['status']}); // {CAND_MARK}")
        res = parse_json(r.get("body"))
        if isinstance(res, dict) and "code" in res:
            tail.append(f"    expect({v}.res?.code).toBe({js.value(res['code'])}); // {CAND_MARK}")
        body = clean_body(parse_json(r.get("postData")))
        if write and isinstance(body, dict) and body:  # 读接口的请求体（分页、排序）多半不是这一步要看的
            code = js.value(body, long=True)
            if code and code != "{  }" and len(code) <= 1200:
                tail.append(f"    expect({v}.body).toMatchObject({code}); // {CAND_MARK}：请求体（去掉了时间、uuid 这类每次会变的字段）")
    if meta.get("control"):
        c = meta["control"]
        url = str(c.get("url") or "")
        method = str(c.get("method") or "POST").upper()   # 和 evidence.mjs 的 api() 默认一样
        body = use_setup(json.dumps(c.get("body") or {}, ensure_ascii=False), js.values, js.lead)  # 原样发：请求体里不能放 expect.* 检查写法
        cp = path_code(path_of(url), js)
        tail.append(f"    await api({use_setup(json.dumps(url, ensure_ascii=False), js.values, js.lead)}, {body}, {json.dumps(method)}); // {CAND_MARK}：执行时的对照查询")
        if cp is not None:
            tail.append(f"    await net.wait(_m, {{ method: {json.dumps(method)}, path: {cp} }}); // {CAND_MARK}：对照请求录到了，说明网络记录开着")
        banned = re.findall(r"没有\s*(?:(?:POST|GET|PUT|DELETE|PATCH)\s+)?(/[\w/.\-{}]+)", expect_text)
        for b in dict.fromkeys(banned):
            tail.append(f"    expect(net.find(_m, {json.dumps(b)})).toHaveLength(0); // {CAND_MARK}：预期里说没发这个请求（片段匹配，越宽越严）")
        if not banned:
            tail.append(f"    // {CAND_MARK}：预期里没写出没发的是哪个请求，补上：net.find(_m, \"/…/\") 应为空")
    if waits or meta.get("control"):
        head.append(f"    const _m = net.mark(); // {CAND_MARK}：从这里开始记这一步的请求")
    return head, tail


def no_return(body: str, count: list | None = None) -> str:
    """步骤脚本主体里顶层的 return 改掉：拷进录制的 step 里，return 会让后面补的检查永远不执行。"""
    out = []
    n = 0
    for line in body.splitlines():
        m = RETURN_RE.match(line)
        if m and line == line.lstrip():  # 顶层（主体已经去掉缩进）
            rest = m.group(1)
            if rest and not rest.startswith("//"):
                n += 1
                out.append(f"const returned{n if n > 1 else ''} = {rest}")
            else:
                out.append("// （执行时这里 return 了，录制里去掉）")
        else:
            out.append(line)
    if count is not None:
        count.append(n)
    return "\n".join(out)


def step_verdicts(q: Path, run: str, test: str) -> dict:
    """run.json 里这条用例每一步的结论（还没写 run.json 时是空的）。"""
    f = q / "runs" / run / "run.json"
    try:
        t = next((t for t in json.loads(f.read_text(encoding="utf-8")).get("tests") or [] if t.get("id") == test), None)
    except (OSError, json.JSONDecodeError):
        return {}
    return {s.get("id"): s.get("verdict") for s in (t or {}).get("steps") or []}


def setup_values(made: dict, types: dict | None = None) -> list[tuple[str, str]]:
    """setup 造出来的数据里能认的值：(引用路径, 值)，如 ("p.id", "12817")、("p.options[0].id", "15057")；长的在前。
    只认带数字的：够长的（id、带运行编号的名字），和 id 类字段上的短值（如 id: 7）；proposal 这种普通词、amount: 7 这种短数字会误换。
    types 给了就顺便记下每个值原来是数字还是字符串（"int" / "str"）。"""
    out: list[tuple[str, str]] = []

    def walk(v, path: str, key: str) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if re.fullmatch(r"[A-Za-z_]\w*", str(k)):
                    walk(x, f"{path}.{k}", str(k))
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]", key)
        elif isinstance(v, (str, int)) and not isinstance(v, bool) and re.search(r"\d", str(v)) and (is_long(str(v)) or ID_KEY.search(key)):
            out.append((path, str(v)))
            if types is not None:
                types[path] = "int" if isinstance(v, int) else "str"
    for as_, v in (made or {}).items():
        if re.fullmatch(r"[A-Za-z_]\w*", str(as_)) and as_ != "run":
            walk(v, as_, "")
    return sorted(out, key=lambda x: -len(x[1]))


STRING_RE = re.compile(r"""(["'`])((?:\\.|(?!\1)[^\\])*)\1""", re.S)


def use_setup(code: str, values: list[tuple[str, str]], lead: str | None = None) -> str:
    """代码里字符串中写死的 setup 值换成引用：整个字符串就是这个值的换成 setup.p.id，夹在别的文字里的改成模板字符串。
    lead（「<前缀> <这次的运行编号>」）：字符串里写死的这一段换成 ${name()}，回放时用回放的运行编号。"""
    if not values and not lead:
        return code

    def one(m: re.Match) -> str:
        q, body = m.group(1), m.group(2)
        hit = [(p, v) for p, v in values if (v in body if is_long(v) else (body == v or short_in(body, v)))]
        if lead and lead in body:
            hit.append(("__lead__", lead))
        if not hit:
            return m.group(0)
        if q != "`" and len(hit) == 1 and body == hit[0][1]:
            return f"setup.{hit[0][0]}"
        if q != "`":
            body = body.replace("`", "\\`").replace("${", "\\${")
        for p, v in hit:
            to = "${name()}" if p == "__lead__" else "${setup." + p + "}"
            body = body.replace(v, to) if p == "__lead__" or is_long(v) else short_sub(body, v, to)
        return f"`{body}`"
    return STRING_RE.sub(one, code)


def cmd_promote(q: Path, cfg: dict, a) -> int:
    from replay import case_hash
    run_dir = run_dir_of(q, cfg, a.run)
    to = Path(a.to)
    to = (q / to) if not to.is_absolute() else to
    to = to.with_suffix("") if to.suffix in (".json", ".mjs") else to
    rel = to.relative_to(q / "replays")
    case_file = q / "tests" / rel.parent / f"{rel.name}.yaml"
    if not case_file.exists():
        sys.exit(f"找不到对应的用例 {case_file.relative_to(q)}（录制和用例一一对应：replays/<平台>/<功能>/<名字> ↔ tests/<平台>/<功能>/<名字>.yaml）")
    case = load_yaml(case_file)
    steps_dir = run_dir / f"{a.test}.steps"
    if not steps_dir.exists():
        sys.exit(f"没有 {steps_dir.relative_to(q)}：这条用例不是用 web.py step 执行的")
    js, spec = to.with_suffix(".json"), to.parent / f"{to.name}.spec.mjs"
    have = [x.relative_to(q) for x in (js, spec) if x.exists()]
    if have and not a.force:
        sys.exit(f"已经有了 {'、'.join(map(str, have))}：要重新生成 JSON 加 --force（已有的 .spec.mjs 不会被覆盖，草稿另存成 .spec.draft.mjs）")
    if spec.exists():  # 手写过的录制代码不覆盖
        spec = to.parent / f"{to.name}.spec.draft.mjs"

    csteps = [s for s in case.get("steps") or [] if isinstance(s, dict)]
    ids = [f"s{i}" for i in range(1, len(csteps) + 1)]
    sc = session_cfg(run_dir, a.test) or {}
    # 这次执行前 data.py setup 造出来的（<用例编号>.setup.json）：录制里写死的 id、名字换成 setup 引用，回放时用新造的
    made = {}
    for f in (run_dir / f"{a.test}.setup.json", run_dir / "setup.json"):
        if f.exists():
            made = json.loads(f.read_text(encoding="utf-8"))
            break
    types: dict = {}
    values = setup_values(made, types)
    url = sc.get("url") or qa_common.target_conf(cfg, case.get("target")).get("url")
    for p_, v in values:
        if url:
            url = url.replace(v, "{{" + p_ + "}}") if is_long(v) else short_sub(url, v, "{{" + p_ + "}}")
    rec = {"case": str(case_file.relative_to(q)), "case_hash": case_hash(case_file),
           "recorded_from": f"run {a.run}（AI 执行）", "role": case.get("role"), "driver": "playwright",
           "script": f"{to.name}.spec.mjs", "url": url,
           "steps": [{"id": sid, "do": s.get("do")} for sid, s in zip(ids, csteps)]}
    if case.get("bug") or "known-bug" in (case.get("tags") or []):
        kb_step = next((sid for sid, s in zip(ids, csteps) if s.get("bug")), None)
        rec["known_bug"] = {"step": kb_step, "record": case.get("bug")}
    # 待拍板的步骤（写了 conflict、没写 bug）：这次执行没过的，回放时失败在这一步算「待拍板仍在」，接着跑后面的。
    # 哪些没过：--pending 指定；没给就看 run.json 里这条用例的步骤结论；两样都没有就不猜，提示用 --pending 标
    conflict_steps = [sid for sid, s in zip(ids, csteps) if s.get("conflict") and not s.get("bug")]
    judged = step_verdicts(q, a.run, a.test)
    unsure = []
    if a.pending is not None:
        pend = [x.strip() for x in a.pending.split(",") if x.strip()]
        odd = [x for x in pend if x not in conflict_steps]
        if odd:
            sys.exit(f"--pending 里的 {'、'.join(odd)} 在用例里没写 conflict（或写了 bug）：只有待拍板的步骤能标 pending")
    elif judged:
        pend = [sid for sid in conflict_steps if judged.get(sid) != "pass"]
    else:
        pend, unsure = [], conflict_steps
    if pend:
        rec["pending"] = [{"step": sid, "decision": "TODO 待拍板的问题（一句话）"} for sid in pend]
    out = [f"// {rec['case']} 的录制（Playwright）。由 replay.py 回放，写法见引擎的 docs/replays.md「网页的录制（Playwright）」。",
           "// 每步先操作、再 expect 检查；检查从核对通过的证据里提炼，环境里会变的值用 snap() 或接口取，不写死，不用 waitForTimeout。",
           "export default async ({ page, step, expect, net, api, snap, name, run, h, cleanup, setup }) => {"]
    js_ = JS(values, (cfg.get("data") or {}).get("prefix") or "AI-QA", a.run, types)
    kb_sid = (rec.get("known_bug") or {}).get("step")
    n_cand = 0
    for sid, s in zip(ids, csteps):
        f = steps_dir / f"{sid}.mjs"
        out.append(f"  await step(\"{sid}\", async () => {{")
        out.append(f"    // 做：{s.get('do')}")
        if s.get("expect"):
            out.append(f"    // 预期：{s.get('expect')}")
        # 这次没过的（待拍板、已知 bug、run.json 里不是 pass 的）不能照这次看到的值写检查：那是现状，不是预期
        failed_here = sid in pend or sid == kb_sid or s.get("bug") or (judged and judged.get(sid) not in (None, "pass")) or (sid in unsure)
        head: list[str] = []
        tail: list[str] = []
        if f.exists():
            nret: list[int] = []
            body = use_setup(no_return(body_of(f.read_text(encoding="utf-8")), nret), values, f"{(cfg.get('data') or {}).get('prefix') or 'AI-QA'} {a.run}")
            if s.get("expect") and not failed_here:
                head, tail = candidates(run_dir, a.test, sid, s.get("expect"), js_, nret[0] if nret else 0)
            out += head
            out += ["    " + l if l.strip() else "" for l in body.splitlines()]
        else:
            out.append("    // （这一步 AI 执行时没有脚本）")
        if failed_here and s.get("expect"):
            out.append("    // TODO 这一步这次没过（待拍板 / 已知 bug）：按用例的预期写检查，不要照这次看到的值写")
        elif s.get("expect"):
            out += tail
            n_cand += sum(1 for l in tail if CAND_MARK in l and "TODO" not in l and "expect" in l)
            if not any(CAND_MARK in l for l in tail):
                out.append("    // TODO 检查：按用例的预期写（这一步没有能自动生成的）")
        out.append("  });")
    out.append("};")
    to.parent.mkdir(parents=True, exist_ok=True)
    js.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    spec.write_text("\n".join(out) + "\n", encoding="utf-8")
    # 换不掉的：代码里还有这次造的值（不在字符串里，如数字）、这次的运行编号
    code = "\n".join(out)
    def left(line: str, v: str) -> bool:  # 这一行还写死着 setup 造的值：长的直接找；短的只找 id 类字段的值和路径里的一段
        if is_long(v):
            return v in line
        return short_in(line, v) or bool(re.search(rf"""(?:\b(?:id|ids|ID)|[a-z0-9](?:Id|Ids|ID)|_ids?)["']?\s*:\s*\[?\s*["']?{re.escape(v)}(?![\w.])""", line))
    stuck = [f"第 {n} 行：{line.strip()[:80]}" for n, line in enumerate(out, 1)
             if not line.lstrip().startswith("//") and (any(left(line, v) for _, v in values) or a.run in line)]
    print(f"写好了 {js.relative_to(q)} 和 {spec.relative_to(q)}（草稿）：")
    if values:
        print(f"  setup 造出来的 {len(values)} 个值（{'、'.join(p for p, _ in values[:6])}{' 等' if len(values) > 6 else ''}）在起始页和代码里换成了引用（setup.<as>.<字段>）；")
    elif case.get("setup"):
        print(f"  ⚠ 用例有 setup，但没找到这次造数的记录（runs/{a.run}/{a.test}.setup.json，data.py setup 要带 --test {a.test}）：起始页和代码里写死的 id、名字要自己换成 setup.<as>.<字段>；")
    if stuck:
        print("  ⚠ 这些行还写死了这次造的值或运行编号，回放时会对不上，手改（名字用 name()、造的数据用 setup.<as>.<字段>）：")
        for s_ in stuck[:10]:
            print(f"     {s_}")
    if unsure:
        print(f"  ⚠ 写了 conflict 的步骤 {'、'.join(unsure)}：run.json 里还没有这条用例的步骤结论，不知道这次过没过，没标 pending。这次没过的用 --pending {','.join(unsure)}（只写没过的）重新生成；")
    if spec.name.endswith(".draft.mjs"):
        print(f"  已有的 {to.name}.spec.mjs 没动，草稿在 {spec.name}，要用的部分自己拷过去；")
    print(f"  1. 生成了 {n_cand} 条候选检查（标着「{CAND_MARK}」）：只有请求（按方法 + 完整路径等到、状态、返回的 code、改数据接口的请求体）和对照查询。")
    print("     对的删掉标记留下，不对的删掉；页面上看得到的（文字、弹窗、列表）按预期自己写，执行时 returned 的值在注释里供参考。")
    print("     还有标记时 cases.py lint 报错。没过的步骤只留了 TODO，按预期写；")
    if rec.get("known_bug") or rec.get("pending"):
        print("  2. 已知 bug、待拍板的那一步：照样按用例的预期写检查（不要改成现状）；这一步里任何一条检查没过都算命中。")
        print("     同一步里还有别的检查、只想让其中一条算的，才在 known_bug / pending 里写 detail_contains（预期失败信息里的一段）；")
    if rec.get("pending"):
        print(f"     待拍板的步骤 {'、'.join(p['step'] for p in rec['pending'])}：pending 里的 decision 写待拍板的问题（一句话）；")
    print(f"  然后 cases.py lint {js.relative_to(q)}，再 replay.py {js.relative_to(q)} --verify。")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open")
    o.add_argument("--run", required=True)
    o.add_argument("--test", required=True)
    o.add_argument("--session")
    o.add_argument("--role")
    o.add_argument("--target", help="config.yaml 的 targets 里的功能：决定域名（base）、设备（device）、起始页（url）")
    o.add_argument("--url", help="起始页（相对域名的路径或完整网址）；默认功能的 url，再默认 env.home")
    o.add_argument("--origin", help="域名（完整网址），默认按功能的 base")
    o.add_argument("--device", help='Playwright 的设备名，如 "iPhone 13"；默认按功能的 device，不写是桌面')
    o.add_argument("--headed", action="store_true", help="开有界面的浏览器（默认无界面）")
    o.add_argument("--mock", help="接口假数据规则（mock.py rules 生成的 json）")
    o.add_argument("--trace", action="store_true", help="录 Playwright trace，关会话时存成 <会话>.trace.zip")
    for n in ("step", "run"):
        s = sub.add_parser(n)
        s.add_argument("--run", required=True)
        s.add_argument("--test", required=True)
        s.add_argument("--session")
        if n == "step":
            s.add_argument("step", help="步骤编号，如 s3")
            s.add_argument("--settle-ms", type=int, help="最多等页面停下来多久（默认 config.yaml 的 playwright.settle_ms，再默认 10000；--again 默认 30000）")
            s.add_argument("--again", action="store_true", help="不重做操作：刚做完的这一步证据不全（settled 为 false）时，接着等、重新取证")
            s.add_argument("--control", help='「没发请求」的对照查询：\'{"url": "/…/query/", "body": {}}\'')
            s.add_argument("--wait-ms", type=int, help="发对照查询前等多久（默认 1000）")
        s.add_argument("script", nargs="?", help="脚本文件；不给或写 - 从标准输入读（step --again 不要脚本）")
    c = sub.add_parser("close")
    c.add_argument("--run", required=True)
    c.add_argument("--test")
    c.add_argument("--session")
    c.add_argument("--all", action="store_true")
    sub.add_parser("status")
    au = sub.add_parser("auth")
    au.add_argument("--role", action="append")
    au.add_argument("--manual", action="store_true", help="开有界面的浏览器请人登录一次")
    p = sub.add_parser("promote")
    p.add_argument("--run", required=True)
    p.add_argument("--test", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--force", action="store_true")
    p.add_argument("--pending", help="这次没过的待拍板步骤（用例里写了 conflict 的），逗号分隔，如 s4,s5；不给就看 run.json")
    a = ap.parse_args()
    q = qa()
    cfg = qa_common.config(q)
    if a.cmd == "close" and not (a.all or a.test or a.session):
        ap.error("close 要给 --test、--session 或 --all")
    fn = {"open": cmd_open, "step": cmd_step, "run": cmd_run, "close": cmd_close, "status": cmd_status, "auth": cmd_auth,
          "promote": cmd_promote}[a.cmd]
    sys.exit(fn(q, cfg, a))


if __name__ == "__main__":
    main()
