#!/usr/bin/env python3
"""装 qa-agent（给 agent 跑的，重复跑也不会出错）。在克隆下来的引擎目录里：

  python3 scripts/install.py                       装依赖、挂成 Claude Code 的 skill、检查可选工具
  python3 scripts/install.py --allow-permissions   另外把 qa-agent 的脚本加进 Claude Code 的允许列表（先征得用户同意）

做的事：
  1. 检查 Python（3.9+）、git。
  2. 没有 PyYAML 就装（pip --user）。
  3. 把引擎挂到 ~/.claude/skills/qa-agent（引擎本来就在那里就跳过；那里已有别的目录就停下，不覆盖）。
  4. 装网页测试用的 Playwright 和 Chromium（在 executors/playwright/ 里 npm install；没有 Node 只提醒，不算失败）。
  5. --allow-permissions 时改 ~/.claude/settings.json 的 permissions.allow，改之前先备份。
最后打印一行 QA_INSTALL_RESULT <JSON>，agent 按它告诉用户结果。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
LINK = Path.home() / ".claude" / "skills" / "qa-agent"
SETTINGS = Path.home() / ".claude" / "settings.json"
PERMISSIONS = [
    "Bash(python3 ~/.claude/skills/qa-agent/scripts/*)",
    "Bash(python3 ~/.claude/skills/qa-agent/scripts/:*)",
]


def have_yaml() -> bool:
    r = subprocess.run([sys.executable, "-c", "import yaml"], capture_output=True)
    return r.returncode == 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--allow-permissions", action="store_true", help="把 qa-agent 的脚本加进 Claude Code 的允许列表")
    a = ap.parse_args()
    done, warn, fail = [], [], []

    if sys.version_info < (3, 9):
        fail.append(f"Python 是 {sys.version.split()[0]}，要 3.9 以上")
    else:
        done.append(f"Python {sys.version.split()[0]}")
    if shutil.which("git"):
        done.append("git")
    else:
        fail.append("没有 git")

    if have_yaml():
        done.append("PyYAML 已装")
    else:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--quiet", "pyyaml"], capture_output=True, text=True)
        if r.returncode == 0 and have_yaml():
            done.append("装了 PyYAML")
        else:
            fail.append(f"PyYAML 装不上：{(r.stderr or r.stdout).strip()[-300:]}；手动跑 {sys.executable} -m pip install pyyaml")

    try:
        same = LINK.exists() and LINK.resolve() == ENGINE
        if same:
            done.append(f"skill 已挂在 {LINK}")
        elif LINK.is_symlink():
            LINK.unlink()
            LINK.symlink_to(ENGINE)
            done.append(f"skill 改挂到 {ENGINE}（原来的链接指向别处）")
        elif LINK.exists():
            fail.append(f"{LINK} 已经是一个目录（不是本引擎），没有覆盖：请用户确认后删掉它，或者把引擎克隆到那里")
        else:
            LINK.parent.mkdir(parents=True, exist_ok=True)
            LINK.symlink_to(ENGINE)
            done.append(f"skill 挂到 {LINK} → {ENGINE}")
    except OSError as e:
        fail.append(f"挂 skill 失败：{e}")

    pw = ENGINE / "executors" / "playwright"
    if not shutil.which("node") or not shutil.which("npm"):
        warn.append("没有 Node.js：网页测试（Playwright）要 Node 18 以上，装好（如 brew install node）后重跑本脚本；只测 App、接口的不用")
    else:
        if not (pw / "node_modules" / "@playwright" / "test" / "cli.js").exists():
            r = subprocess.run(["npm", "install", "--no-audit", "--no-fund"], cwd=str(pw), capture_output=True, text=True, timeout=900)
            if r.returncode != 0:
                fail.append(f"装 Playwright 失败：{(r.stderr or r.stdout).strip()[-300:]}；手动跑 cd {pw} && npm install")
        if (pw / "node_modules" / "@playwright" / "test" / "cli.js").exists():
            r = subprocess.run(["npx", "playwright", "install", "chromium"], cwd=str(pw), capture_output=True, text=True, timeout=1800)
            if r.returncode == 0:
                done.append("Playwright 和 Chromium 已装（网页测试用）")
            else:
                fail.append(f"装 Chromium 失败：{(r.stderr or r.stdout).strip()[-300:]}；手动跑 cd {pw} && npx playwright install chromium")

    if a.allow_permissions:
        try:
            cfg = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
            allow = cfg.setdefault("permissions", {}).setdefault("allow", [])
            added = [p for p in PERMISSIONS if p not in allow]
            if added:
                if SETTINGS.exists():
                    shutil.copyfile(SETTINGS, SETTINGS.with_suffix(".json.qa-agent.bak"))
                allow.extend(added)
                SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                SETTINGS.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                done.append(f"加进允许列表：{'、'.join(added)}（原文件备份在 {SETTINGS.with_suffix('.json.qa-agent.bak')}）")
            else:
                done.append("允许列表里已经有 qa-agent 的脚本")
        except (OSError, json.JSONDecodeError) as e:
            fail.append(f"改 {SETTINGS} 失败：{e}")

    version = (ENGINE / "VERSION").read_text(encoding="utf-8").strip() if (ENGINE / "VERSION").exists() else "?"
    for d in done:
        print(f"✅ {d}")
    for w in warn:
        print(f"⚠️  {w}")
    for f in fail:
        print(f"❌ {f}")
    print("QA_INSTALL_RESULT " + json.dumps({"ok": not fail, "version": version, "engine": str(ENGINE), "done": done, "warn": warn, "fail": fail}, ensure_ascii=False))
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
