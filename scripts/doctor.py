#!/usr/bin/env python3
"""自检：装好了没有、当前项目能不能直接测。agent 装完、每次开测前都跑一下，按结果告诉用户还差什么。

  python3 ~/.claude/skills/qa-agent/scripts/doctor.py                 检查引擎、工具，以及当前目录所在项目的 .qa-agent
  python3 ~/.claude/skills/qa-agent/scripts/doctor.py --login         另外用 ego 打开每个角色的 profile，核对登录的是不是对的人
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
        subprocess.run(["git", "-C", str(ENGINE), "fetch", "-q"], capture_output=True, timeout=30)
        behind = subprocess.run(["git", "-C", str(ENGINE), "rev-list", "--count", "HEAD..@{u}"], capture_output=True, text=True).stdout.strip()
        if behind and behind != "0":
            warn(f"引擎版本 {version}，远端新了 {behind} 个提交", f"cd {ENGINE} && git pull，再看 CHANGELOG.md 有没有要升级项目格式")
        else:
            ok(f"引擎版本 {version}，是最新的")
    return has_yaml


def check_tools(needs_web: bool) -> bool:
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
    """accounts.local.md：角色 key → profile 名；profile 名 → 邮箱。"""
    roles, emails = {}, {}
    f = qa / "knowledge" / "accounts.local.md"
    if not f.exists():
        return roles, emails
    for line in f.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        m = re.fullmatch(r"`([^`]+)`", cells[0]) if cells else None
        if m and len(cells) >= 3:
            name = re.split(r"[（(]", cells[2])[0].strip().strip("*")
            roles[m.group(1)] = "" if not name or "缺" in name else name
        pm = re.search(r"\*\*([^*]+)\*\*", line)
        if pm:
            em = re.search(r"`([^`@\s]+@[^`\s]+)`", line)
            # 明细里写了「保持未登录」的是访客：登录着反而不对
            emails.setdefault(pm.group(1).strip(), "GUEST" if "未登录" in line else (em.group(1) if em else None))
    return roles, emails


def check_agent_device(qa: Path) -> None:
    """App 用例用 agent-device 时：命令、设备、被测 App（细节在 device.py check）。"""
    p = subprocess.run([sys.executable, str(ENGINE / "scripts" / "device.py"), "check"], capture_output=True, text=True,
                       timeout=300, env={**os.environ, "QA_AGENT_PROJECT": str(qa)})
    lines = [l.split("\t") for l in p.stdout.splitlines() if l.count("\t") == 2]
    if not lines:
        bad("agent-device 检查没有结果", (p.stderr or p.stdout).strip()[-300:] or "单独跑 device.py check 看报错")
    for level, msg, nxt in lines:
        {"ok": lambda: ok(msg), "warn": lambda: warn(msg, nxt), "fail": lambda: bad(msg, nxt)}.get(level, lambda: warn(msg, nxt))()


def check_arcsite(qa: Path) -> None:
    """ArcSite App 用 ArcSite MCP 测时：MCP 服务、用 -m 编的 App（细节在 arcsite.py check）。"""
    p = subprocess.run([sys.executable, str(ENGINE / "scripts" / "arcsite.py"), "check"], capture_output=True, text=True,
                       timeout=120, env={**os.environ, "QA_AGENT_PROJECT": str(qa)})
    lines = [l.split("\t") for l in p.stdout.splitlines() if l.count("\t") == 2]
    if not lines:
        bad("ArcSite MCP 检查没有结果", (p.stderr or p.stdout).strip()[-300:] or "单独跑 arcsite.py check 看报错")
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


def check_project(qa: Path, has_ego: bool, login: bool) -> None:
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
        ok(f"被测功能 {len(targets)} 个：{'、'.join(list(targets)[:8])}")
    else:
        warn("还没有被测功能（targets 是空的）", "第一次测某个功能时，在 config.yaml 的 targets 里加一项")
    roles, emails = accounts_roles(qa)
    default_role = (cfg.get("defaults") or {}).get("role")
    filled = {r: p for r, p in roles.items() if p}
    if not (qa / "knowledge" / "accounts.local.md").exists():
        bad("没有 knowledge/accounts.local.md", "复制 accounts.example.md，问用户要测试账号，填角色和 ego profile")
    elif not filled and not any((t or {}).get("platform", "web") == "web" for t in (cfg.get("targets") or {}).values()) and cfg.get("targets"):
        warn("accounts.local.md 里还没有角色", "只测 App 时，把角色和设备上登录的账号写进表（不用 ego profile）")
    elif not filled:
        bad("accounts.local.md 里还没有角色对应到 ego profile", "问用户要测试账号和密码、用哪个 ego profile；在那个 profile 里登录后，把角色 key 和 profile 名填进表")
    else:
        ok(f"角色：{'、'.join(f'{r}→{p}' for r, p in filled.items())}")
        if default_role and default_role not in filled:
            warn(f"默认角色 {default_role} 没有对应的 profile", "填进 accounts.local.md，或者改 config.yaml 的 defaults.role")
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
    if cfg.get("arcsite_mcp") or "arcsite-mcp" in (cfg.get("executors") or {}).values():
        check_arcsite(qa)
    if (cfg.get("executors") or {}).get("api") or any((t or {}).get("platform") == "api" for t in (cfg.get("targets") or {}).values()):
        check_api(qa)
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
            "roles": [{"role": r, "profile": p, "email": None if emails.get(p) == "GUEST" else emails.get(p), "guest": emails.get(p) == "GUEST"}
                      for r, p in filled.items()],
        }, 300, runtime=ENGINE / "executors" / "ego" / "doctor.mjs")
        for r in (res or {}).get("roles", []):
            if r.get("ok"):
                ok(f"{r['role']}（{r['profile']}）" + ("保持未登录" if r.get("guest") else f"已登录：{r.get('who') or '不用登录'}"))
            else:
                bad(f"{r['role']}（{r['profile']}）：{r.get('problem')}",
                    f"在 ego 里打开 {r['profile']}，到测试环境退出登录" if r.get("guest")
                    else f"在 ego 里打开 {r['profile']}，到测试环境用这个角色的测试账号登录（问用户要账号和密码）")
        if res is None:
            bad("用 ego 核对登录失败（没有结果）", f"看 {qa / 'runs' / '_doctor' / '.jobs'} 里的日志")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", help="项目目录（默认当前目录往上找 .qa-agent）")
    ap.add_argument("--login", action="store_true", help="用 ego 核对每个角色的登录态")
    a = ap.parse_args()
    has_yaml = check_engine()
    qa = None
    if has_yaml:
        sys.path.insert(0, str(ENGINE / "scripts"))
        import qa_common
        qa = qa_common.find_project(Path(a.project).resolve() if a.project else None)
    needs_web = False
    if qa:
        import yaml
        targets = (yaml.safe_load((qa / "config.yaml").read_text(encoding="utf-8")) or {}).get("targets") or {}
        needs_web = any((t or {}).get("platform", "web") == "web" for t in targets.values())
    has_ego = check_tools(needs_web)
    if qa:
        check_project(qa, has_ego, a.login)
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
