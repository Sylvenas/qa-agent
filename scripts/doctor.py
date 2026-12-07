#!/usr/bin/env python3
"""自检：装好了没有、当前项目能不能直接测。agent 装完、每次开测前都跑一下，按结果告诉用户还差什么。

  python3 ~/.claude/skills/qa-agent/scripts/doctor.py                 检查引擎、工具，以及当前目录所在项目的 .qa-agent
  python3 ~/.claude/skills/qa-agent/scripts/doctor.py --login         另外核对每个角色的登录态（.auth/<角色>.json）是不是对的人，配了自动登录的顺手登好
  python3 ~/.claude/skills/qa-agent/scripts/doctor.py --project <目录>

每一项是 ✅ 好了、⚠️ 可以先不管（写了什么时候要管）、❌ 要先处理。最后一行 QA_DOCTOR_RESULT <JSON>：ok 为 false 时 next 是下一步。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
LINK = Path.home() / ".claude" / "skills" / "qa-agent"
SETTINGS = Path.home() / ".claude" / "settings.json"
EGO_URL = "https://lite.ego.app/"
PLACEHOLDER_WEB = ("example.com", "TODO")

items: list[tuple[str, str, str]] = []  # (级别, 内容, 下一步)


def ok(msg: str) -> None:
    items.append(("ok", msg, ""))


def warn(msg: str, nxt: str = "") -> None:
    items.append(("warn", msg, nxt))


def bad(msg: str, nxt: str) -> None:
    items.append(("fail", msg, nxt))


def check_engine() -> bool:
    if sys.version_info < (3, 9):
        bad(f"Python {sys.version.split()[0]}", "要 Python 3.9 以上")
    else:
        ok(f"Python {sys.version.split()[0]}")
    try:
        import yaml  # noqa: F401
        ok("PyYAML")
        has_yaml = True
    except ImportError:
        bad("没有 PyYAML", f"跑 python3 {ENGINE / 'scripts' / 'install.py'}")
        has_yaml = False
    if not shutil.which("git"):
        bad("没有 git", "装 git")
    if LINK.exists() and LINK.resolve() == ENGINE:
        ok(f"skill 挂在 {LINK}")
    else:
        bad(f"{LINK} 没有指向本引擎", f"跑 python3 {ENGINE / 'scripts' / 'install.py'}")
    version = (ENGINE / "VERSION").read_text(encoding="utf-8").strip() if (ENGINE / "VERSION").exists() else "?"
    up = subprocess.run(["git", "-C", str(ENGINE), "rev-parse", "--abbrev-ref", "@{u}"], capture_output=True, text=True)
    if up.returncode != 0:
        ok(f"引擎版本 {version}（没有远端，不查更新）")
    else:
        try:
            subprocess.run(["git", "-C", str(ENGINE), "fetch", "-q"], capture_output=True, timeout=8)
            fetched = True
        except subprocess.TimeoutExpired:
            fetched = False
        behind = subprocess.run(["git", "-C", str(ENGINE), "rev-list", "--count", "HEAD..@{u}"], capture_output=True, text=True).stdout.strip()
        if not fetched:
            warn(f"引擎版本 {version}，连远端超时（8 秒），没查到有没有更新", f"网络好了再 cd {ENGINE} && git fetch")
        elif behind and behind != "0":
            warn(f"引擎版本 {version}，远端新了 {behind} 个提交", f"cd {ENGINE} && git pull，再看 CHANGELOG.md 有没有要升级项目格式")
        else:
            ok(f"引擎版本 {version}，是最新的")
    return has_yaml


def check_playwright(needs_web: bool) -> bool:
    """网页的执行工具 Playwright：Node、引擎里装的 Playwright、Chromium。"""
    pw = ENGINE / "executors" / "playwright"
    fix = f"cd {pw} && npm install && npx playwright install chromium"
    level = bad if needs_web else (lambda m, n: warn(m, "只有做网页测试才需要；到时候 " + n))
    if not shutil.which("node"):
        level("没有 Node.js（网页测试用 Playwright，要 Node 18 以上）", "装 Node.js（如 brew install node），再 " + fix)
        return False
    if not (pw / "node_modules" / "@playwright" / "test" / "cli.js").exists():
        level("引擎里还没装 Playwright", fix)
        return False
    out = subprocess.run(["node", "-e", "import('playwright').then(m => console.log(m.chromium.executablePath()))"],
                         cwd=str(pw), capture_output=True, text=True, timeout=60)
    exe = out.stdout.strip()
    if not exe or not Path(exe).exists():
        level("Playwright 的 Chromium 没装", f"cd {pw} && npx playwright install chromium")
        return False
    ver = subprocess.run(["node", str(pw / "node_modules" / "@playwright" / "test" / "cli.js"), "--version"], cwd=str(pw),
                         capture_output=True, text=True, timeout=60).stdout.strip()
    ok(f"Playwright {ver.replace('Version ', '')}（网页的执行工具）")
    try:
        cfg = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
        allow = " ".join((cfg.get("permissions") or {}).get("allow") or [])
    except (OSError, json.JSONDecodeError):
        allow = ""
    if "qa-agent/scripts" not in allow:
        warn("Claude Code 允许列表里没有 qa-agent 的脚本，跑测试会弹很多次确认",
             f"征得用户同意后跑 python3 {ENGINE / 'scripts' / 'install.py'} --allow-permissions")
    return True


def check_tools(needs_web: bool) -> bool:
    """ego（旧做法，config.yaml 写 executors.web: ego 时才用）。"""
    if not shutil.which("ego-browser"):
        if needs_web:
            bad("没有 ego-browser，这个项目有网页用例", f"到 {EGO_URL} 下载 ego lite，装好按它的引导走一遍，再重跑自检")
        else:
            warn("没有 ego-browser", f"只有做网页测试才需要，到时候到 {EGO_URL} 下载 ego lite")
        return False
    ok("ego-browser")
    try:
        cfg = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
        allow = " ".join((cfg.get("permissions") or {}).get("allow") or [])
    except (OSError, json.JSONDecodeError):
        allow = ""
    if "qa-agent/scripts" in allow and "ego-browser" in allow:
        ok("Claude Code 允许列表里有 qa-agent 和 ego-browser")
    else:
        warn("Claude Code 允许列表里没有 qa-agent 或 ego-browser，跑测试会弹很多次确认",
             f"征得用户同意后跑 python3 {ENGINE / 'scripts' / 'install.py'} --allow-permissions")
    return True


def accounts_roles(qa: Path) -> tuple[dict[str, str], dict[str, str | None]]:
    """accounts.local.md：角色 key → profile 名；角色 key → 邮箱（访客是 "GUEST"）。"""
    import accounts
    data = accounts.load(qa)
    roles, emails = {}, {}
    for k in data["roles"]:
        r = accounts.resolve(qa, k, data)
        roles[k] = r["profile"]
        emails[k] = "GUEST" if r["guest"] else r["email"]
    return roles, emails


def check_login_conf(qa: Path, cfg: dict, emails: dict) -> None:
    """自动登录：config.yaml 的 login、账号表有没有密码、账号表有没有被提交进 git。"""
    f = qa / "knowledge" / "accounts.local.md"
    if f.exists():
        p = subprocess.run(["git", "ls-files", "--error-unmatch", str(f)], cwd=str(qa), capture_output=True, text=True)
        if p.returncode == 0:
            bad("knowledge/accounts.local.md 被 git 跟踪了：里面有测试账号的密码，不能提交",
                f"git rm --cached {f}，并确认 .qa-agent/.gitignore 里有 *.local.md")
    login = cfg.get("login")
    with_pw = []
    if f.exists():
        import accounts
        data = accounts.load(qa)
        with_pw = [k for k in data["roles"] if accounts.resolve(qa, k, data)["password"]]
    if not login:
        if with_pw:
            warn("accounts.local.md 写了密码，但 config.yaml 没有 login：不会自动登录",
                 "在 config.yaml 写 login（登录接口、只在哪些测试域名上自动登录），见模板")
        return
    hosts = login.get("hosts") or []
    if not (login.get("request") or {}).get("url") or not hosts:
        bad("config.yaml 的 login 不完整", "要有 request.url（登录接口）和 hosts（只在这些测试环境域名上自动登录）")
        return
    need = [k for k, e in emails.items() if e and e != "GUEST" and k not in with_pw]
    ok(f"自动登录：{', '.join(hosts)}；能自动登录的角色 {len(with_pw)} 个" + (f"，没写密码的：{'、'.join(need)}" if need else ""))


def check_agent_device(qa: Path) -> None:
    """App 用例用 agent-device 时：命令、设备、被测 App（细节在 device.py check）。"""
    p = subprocess.run([sys.executable, str(ENGINE / "scripts" / "device.py"), "check"], capture_output=True, text=True,
                       timeout=300, env={**os.environ, "QA_AGENT_PROJECT": str(qa)})
    lines = [l.split("\t") for l in p.stdout.splitlines() if l.count("\t") == 2]
    if not lines:
        bad("agent-device 检查没有结果", (p.stderr or p.stdout).strip()[-300:] or "单独跑 device.py check 看报错")
    for level, msg, nxt in lines:
        {"ok": lambda: ok(msg), "warn": lambda: warn(msg, nxt), "fail": lambda: bad(msg, nxt)}.get(level, lambda: warn(msg, nxt))()


def check_api(qa: Path) -> None:
    """有接口用例时：Hurl（hurlfmt 解析 .hurl）、ego-browser、接口地址（细节在 api.py check）。"""
    p = subprocess.run([sys.executable, str(ENGINE / "scripts" / "api.py"), "check"], capture_output=True, text=True,
                       timeout=120, env={**os.environ, "QA_AGENT_PROJECT": str(qa)})
    lines = [l.split("\t") for l in p.stdout.splitlines() if l.count("\t") == 2]
    if not lines:
        bad("接口路线检查没有结果", (p.stderr or p.stdout).strip()[-300:] or "单独跑 api.py check 看报错")
    for level, msg, nxt in lines:
        {"ok": lambda: ok(msg), "warn": lambda: warn(msg, nxt), "fail": lambda: bad(msg, nxt)}.get(level, lambda: warn(msg, nxt))()


def check_project(qa: Path, has_ego: bool, login: bool, executor: str = "playwright") -> None:
    sys.path.insert(0, str(ENGINE / "scripts"))
    import qa_common
    cfg = qa_common.read_config(qa)
    f = cfg.get("format")
    if f != qa_common.FORMAT:
        bad(f"{qa}：格式第 {f if f is not None else 0} 版，引擎第 {qa_common.FORMAT} 版",
            f"跑 python3 {ENGINE / 'scripts' / 'init.py'} --upgrade" if (f or 0) < qa_common.FORMAT else f"更新引擎：cd {ENGINE} && git pull")
        return
    ok(f"项目 {qa}（格式第 {f} 版）")
    web = (cfg.get("env") or {}).get("web", "")
    if not web or any(p in web for p in PLACEHOLDER_WEB):
        bad("config.yaml 的 env.web 还没填", "问用户测试环境的网址，填进去")
    else:
        ok(f"测试环境 {web}")
    ident = cfg.get("identity", "missing")
    if ident == "missing" or (isinstance(ident, dict) and "TODO" in json.dumps(ident)):
        bad("config.yaml 的 identity 没填好", "要登录的网站写拿当前用户的接口和字段；公开页面写 identity: null")
    elif ident is None:
        ok("不用登录（identity: null）")
    else:
        ok(f"登录核对接口 {ident.get('request', {}).get('url')}")
    targets = cfg.get("targets") or {}
    if targets:
        ok(f"被测功能 {len(targets)} 个：{'、'.join(list(targets)[:8])}" + (f" 等（全部见 config.yaml 的 targets）" if len(targets) > 8 else ""))
    else:
        warn("还没有被测功能（targets 是空的）", "第一次测某个功能时，在 config.yaml 的 targets 里加一项")
    roles, emails = accounts_roles(qa)
    default_role = (cfg.get("defaults") or {}).get("role")
    filled = {r: p for r, p in roles.items() if p}
    if executor != "ego":  # Playwright：角色对应到账号就行，不用 ego profile
        if not (qa / "knowledge" / "accounts.local.md").exists():
            bad("没有 knowledge/accounts.local.md", "复制 accounts.example.md，问用户要测试账号和密码，填角色 key 和账号")
        elif not emails:
            bad("accounts.local.md 里还没有角色", "问用户要测试账号和密码，把角色 key 和账号填进表（网页、App、接口共用这一份）")
        else:
            ok("角色：" + "、".join(f"{r}→{'访客' if e == 'GUEST' else e or '（没写账号）'}" for r, e in emails.items()))
            if default_role and default_role not in emails:
                warn(f"默认角色 {default_role} 不在 accounts.local.md 里", "填进 accounts.local.md，或者改 config.yaml 的 defaults.role")
        filled = {}
    elif not (qa / "knowledge" / "accounts.local.md").exists():
        bad("没有 knowledge/accounts.local.md", "复制 accounts.example.md，问用户要测试账号，填角色和 ego profile")
    elif not filled and not any((t or {}).get("platform", "web") == "web" for t in (cfg.get("targets") or {}).values()) and cfg.get("targets"):
        warn("accounts.local.md 里还没有角色", "只测 App 时，把角色和设备上登录的账号写进表（不用 ego profile）")
    elif not filled:
        bad("accounts.local.md 里还没有角色对应到 ego profile", "问用户要测试账号和密码、用哪个 ego profile；在那个 profile 里登录后，把角色 key 和 profile 名填进表")
    else:
        ok(f"角色：{'、'.join(f'{r}→{p}' for r, p in filled.items())}")
        if default_role and default_role not in filled:
            warn(f"默认角色 {default_role} 没有对应的 profile", "填进 accounts.local.md，或者改 config.yaml 的 defaults.role")
    check_login_conf(qa, cfg, emails)
    if not (qa / "knowledge" / "data.local.md").exists():
        warn("没有 knowledge/data.local.md（常备测试数据）", "复制 data.example.md；测到要常备数据的功能时再填")
    ok(f"个人标识 {qa_common.user_tag(qa)}（运行编号和测试数据名里用，同事共用账号时靠它分清；改用 .qa-agent/local.yaml 的 user）")
    dc = qa_common.data_conf(cfg)
    if dc["kinds"]:
        adapter = qa / (dc["adapter"] or "")
        if dc["adapter"] and adapter.exists():
            ok(f"造数：{'、'.join(dc['kinds'])}")
        else:
            bad(f"data.kinds 写了，但造数接口 {adapter} 不存在", "写 data/adapter.mjs，或者清空 data.kinds")
    else:
        warn("没有造数接口（data.kinds 是空的）", "用例要造数据时再写 data/adapter.mjs")
    missing = [n for n, info in qa_common.code_repos(cfg, qa).items() if not info["path"].exists()]
    if missing:
        warn(f"config.yaml 的 code 里这些仓库本机找不到：{'、'.join(missing)}",
             "按改动挑用例、知识过期检测会跳过它们；要用的话在 code 里写对 path，或写 code_root")
    elif cfg.get("code"):
        ok(f"代码仓库 {len(cfg['code'])} 个都找得到")
    if cfg.get("agent_device") or "agent-device" in (cfg.get("executors") or {}).values():
        check_agent_device(qa)
    for name, ex in qa_common.project_executors(qa).items():   # 项目自己的执行工具（.qa-agent/executors/<名字>/executor.py）
        if not hasattr(ex, "doctor"):
            ok(f"项目的执行工具 {name}")
            continue
        try:
            for level, msg, nxt in ex.doctor(qa, cfg) or []:
                {"ok": lambda: ok(msg), "warn": lambda: warn(msg, nxt), "fail": lambda: bad(msg, nxt)}.get(level, lambda: warn(msg, nxt))()
        except Exception as e:  # noqa: BLE001  项目的代码出错不让自检崩
            bad(f"项目的执行工具 {name} 自检出错：{e}", f"看 executors/{name}/executor.py 的 doctor()")
    if (cfg.get("executors") or {}).get("api") or any((t or {}).get("platform") == "api" for t in (cfg.get("targets") or {}).values()):
        check_api(qa)
    if login and executor != "ego":
        if not has_ego:
            bad("要核对登录，但 Playwright 没装好", "按上面 Playwright 那一项装好")
            return
        if not emails:
            return
        os.environ["QA_AGENT_PROJECT"] = str(qa)
        import web
        for r in web.check_roles(qa, qa_common.read_config(qa), list(emails)):
            if r.get("ok"):
                ok(f"{r['role']}：" + ("访客（不带登录态）" if r.get("guest") else r.get("who") or r.get("skipped") or "") + (f"（{r['switched']}）" if r.get("switched") else ""))
            else:
                prob = r.get("problem") or ""
                default = (qa_common.read_config(qa).get("defaults") or {}).get("role")
                level = bad if r["role"] == default or "没成功" in prob else warn  # 没账号、没密码的角色：用到它的用例才跑不了
                level(f"{r['role']}：{prob}",
                      "核对 accounts.local.md 里这个账号的密码（登录接口限频，改好再试）" if "没成功" in prob
                      else "要用这个角色时：问用户要测试账号，填进 accounts.local.md" if "没有账号" in prob
                      else f"要用这个角色时：在 accounts.local.md 补上密码，或者请用户跑 {qa_common.cmd('web.py')} auth --role {r['role']} --manual 在弹出的浏览器里登录一次")
        return
    if login:
        if not has_ego:
            bad("要核对登录，但没有 ego-browser", f"到 {EGO_URL} 下载 ego lite")
            return
        if not filled:
            return
        os.environ["QA_AGENT_PROJECT"] = str(qa)
        import replay
        jobs = qa / "runs" / "_doctor"
        jobs.mkdir(parents=True, exist_ok=True)
        res = replay.ego(jobs, "doctor-login", "cli", {
            "base": web.rstrip("/"), "home": (cfg.get("env") or {}).get("home", "/"), "identity": cfg.get("identity"),
            "roles": [{"role": r, "profile": p, "email": None if emails.get(r) == "GUEST" else emails.get(r), "guest": emails.get(r) == "GUEST"}
                      for r, p in filled.items()],
            **replay.login_fields(cfg, None),
        }, 300 + 60 * len(filled), runtime=ENGINE / "executors" / "ego" / "doctor.mjs")
        for r in (res or {}).get("roles", []):
            if r.get("ok"):
                how = f"（{r['switched']}）" if r.get("switched") else ""
                ok(f"{r['role']}（{r['profile']}）" + ("保持未登录" if r.get("guest") else f"已登录：{r.get('who') or '不用登录'}") + how)
            else:
                bad(f"{r['role']}（{r['profile']}）：{r.get('problem')}",
                    f"在 ego 里打开 {r['profile']}，到测试环境退出登录" if r.get("guest")
                    else "核对 accounts.local.md 里这个账号的密码（登录接口限频，改好再试）" if "没成功" in (r.get("problem") or "")
                    else "在 accounts.local.md 补上这个账号的密码（配了 config.yaml 的 login 就能自动登录），"
                         f"或在 ego 里打开 {r['profile']}，用这个角色的测试账号登录")
        if res is None:
            bad("用 ego 核对登录失败（没有结果）", f"看 {qa / 'runs' / '_doctor' / '.jobs'} 里的日志")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", help="项目目录（默认当前目录往上找 .qa-agent）")
    ap.add_argument("--login", action="store_true", help="核对每个角色的登录态（配了自动登录的顺手登好）")
    a = ap.parse_args()
    has_yaml = check_engine()
    qa = None
    if has_yaml:
        sys.path.insert(0, str(ENGINE / "scripts"))
        import qa_common
        qa = qa_common.find_project(Path(a.project).resolve() if a.project else None)
    needs_web = False
    executor = "playwright"
    if qa:
        import yaml
        pcfg = yaml.safe_load((qa / "config.yaml").read_text(encoding="utf-8")) or {}
        targets = pcfg.get("targets") or {}
        needs_web = any((t or {}).get("platform", "web") in ("web", "api") for t in targets.values())
        executor = str((pcfg.get("executors") or {}).get("web") or "playwright")
    if executor == "ego":
        warn("网页用的是 ego（config.yaml 的 executors.web: ego）：0.7 起改用 Playwright，ego 不再维护",
             "把 executors.web 改成 playwright（或删掉这一行），跑 doctor.py --login 让各角色登录一次")
        has_browser = check_tools(needs_web)
    else:
        has_browser = check_playwright(needs_web)
    if qa:
        check_project(qa, has_browser, a.login, executor)
    elif has_yaml:
        warn("当前目录不在有 .qa-agent 的项目里", f"要测这个项目：在项目根目录跑 python3 {ENGINE / 'scripts' / 'init.py'} --web <测试环境地址>")
    icon = {"ok": "✅", "warn": "⚠️ ", "fail": "❌"}
    for level, msg, nxt in items:
        print(f"{icon[level]} {msg}" + (f"\n   → {nxt}" if nxt else ""))
    fails = [m for lv, m, _ in items if lv == "fail"]
    print("QA_DOCTOR_RESULT " + json.dumps({
        "ok": not fails, "project": str(qa) if qa else None,
        "fail": fails, "warn": [m for lv, m, _ in items if lv == "warn"],
        "next": [n for lv, _, n in items if lv == "fail" and n],
    }, ensure_ascii=False))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
