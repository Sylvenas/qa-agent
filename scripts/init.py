#!/usr/bin/env python3
"""建一个项目的 .qa-agent/，或者把老格式升级到引擎现在的格式。

  python3 ~/.claude/skills/qa-agent/scripts/init.py [项目根目录] --web https://test.example.com [--name 项目名] [--prefix AI-QA] [--role tester]
  python3 ~/.claude/skills/qa-agent/scripts/init.py --upgrade [项目根目录]     按 config.yaml 的 format 一版一版升到引擎现在的版本
  python3 ~/.claude/skills/qa-agent/scripts/init.py --check [项目根目录]       只看格式版本对不对得上

项目根目录不写就是当前目录。已经有 .qa-agent/config.yaml 的不会覆盖。
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

TEMPLATE = qa_common.ENGINE / "templates" / "project"
FORMATTED = {"config.yaml", "README.md", "knowledge/policies/global.md"}  # 这几个文件里有 {web} {prefix} 之类的占位


def init(root: Path, web: str, name: str, prefix: str, role: str) -> None:
    qa = root / ".qa-agent"
    if (qa / "config.yaml").exists():
        sys.exit(f"{qa} 已经有 config.yaml：要升级格式用 --upgrade，要看版本用 --check")
    values = {"web": web, "name": name, "prefix": prefix, "role": role}
    for src in sorted(TEMPLATE.rglob("*")):
        if src.is_dir():
            continue
        rel = src.relative_to(TEMPLATE)
        dst = qa / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if str(rel) in FORMATTED:
            dst.write_text(src.read_text(encoding="utf-8").format(**values), encoding="utf-8")
        else:
            shutil.copyfile(src, dst)
    for f in ("accounts", "data"):
        ex, loc = qa / "knowledge" / f"{f}.example.md", qa / "knowledge" / f"{f}.local.md"
        if not loc.exists():
            shutil.copyfile(ex, loc)
    print(f"建好了：{qa}（格式第 {qa_common.FORMAT} 版）")
    print(f"""
接下来：
1. 填 {qa / 'config.yaml'}：要登录的网站写 identity（拿当前用户的接口和字段）；被测功能写进 targets；按改动挑用例要的话写 code。
2. 填 {qa / 'knowledge' / 'accounts.local.md'}：测试账号、密码、用来做什么，角色 key 对应哪个账号（网页、App、接口共用；网页的登录态自动存在 .auth/）。不进 git。
   要让 AI 自己登录、切换账号：在 config.yaml 写 login（登录接口和测试环境域名）。
3. 用例会造数据的，在 {qa / 'data' / 'adapter.mjs'} 写每类数据怎么造、查、删，类型写进 config.yaml 的 data.kinds。
4. 第一个功能：在 tests/web/<功能>/ 写功能地图.md，再写用例，跑 {qa_common.cmd('cases.py')} lint。
   流程和格式见 {qa_common.ENGINE / 'SKILL.md'} 和 docs/。""")


# ---------- 升级：MIGRATIONS[n] 把第 n 版升到第 n+1 版，只改文本，保留注释 ----------

def m0_to_1(qa: Path, text: str) -> tuple[str, list[str], list[str]]:
    """第 0 版：引擎和项目数据还在同一个 .qa-agent 里（拆分前）。"""
    done, todo = [], []
    if not re.search(r"^format:", text, re.M):
        lines = text.split("\n")
        i = next((k for k, l in enumerate(lines) if l.strip() and not l.startswith("#")), len(lines))
        lines.insert(i, "format: 1                 # 本目录的格式版本，由引擎管理；对不上时脚本会停下，提示跑 init.py --upgrade\n")
        text = "\n".join(lines)
        done.append("加了 format: 1")
    prefix = "AI-QA"
    m = re.search(r'^\s*data_prefix:\s*"?([^"\n#]+?)"?\s*(#.*)?$', text, re.M)
    if m:
        prefix = m.group(1).strip()
        text = text[:m.start()] + text[m.end() + 1:]
        done.append(f"defaults.data_prefix 挪到 data.prefix（{prefix}）")
    if not re.search(r"^data:", text, re.M):
        text = text.rstrip("\n") + f"""

# 造数和清理（scripts/data.py）：名字一律「<prefix> <运行编号> …」
data:
  prefix: "{prefix}"
  adapter: data/adapter.mjs   # 本项目每类数据怎么造、查、删
  kinds: {{}}                   # 能造和删的类型 → 造它要的参数，和 adapter.mjs 对得上
"""
        todo.append("项目会造数据的话：写 data/adapter.mjs（模板在引擎 templates/project/data/），类型填进 data.kinds")
    if not re.search(r"^identity:", text, re.M):
        text = text.rstrip("\n") + """

# 怎么核对登录的是谁。公开页面写 identity: null
identity:
  request: { method: POST, url: /TODO }   # 拿当前登录用户的接口
  ok: { path: code, equals: 0 }          # 返回里哪个字段等于什么才算已登录（不需要就删掉这行）
  email: data.email
  name: data.name
  org: data.org_name
  roles: data.roles
"""
        todo.append("填 config.yaml 的 identity（拿当前登录用户的接口和字段路径），公开页面写 identity: null")
    leftovers = [p for p in ("scripts", "skill", "executors/ego/evidence.mjs", "executors/ego/replay-runtime.mjs",
                             "executors/ego/mock.mjs", "executors/ego/data.mjs", "tests/README.md", "knowledge/README.md",
                             "replays/README.md") if (qa / p).exists()]
    if leftovers:
        todo.append("这些是拆分前留在项目里的引擎文件，现在用全局引擎，可以删：" + "、".join(leftovers))
    return text, done, todo


MIGRATIONS = {0: m0_to_1}


def upgrade(root: Path) -> None:
    qa = root / ".qa-agent" if (root / ".qa-agent").exists() else root
    cfg_path = qa / "config.yaml"
    if not cfg_path.exists():
        sys.exit(f"{qa} 里没有 config.yaml，先 init")
    text = cfg_path.read_text(encoding="utf-8")
    cur = qa_common.read_config(qa).get("format", 0)
    if cur > qa_common.FORMAT:
        sys.exit(f"{qa} 是第 {cur} 版，比引擎（第 {qa_common.FORMAT} 版）新：先更新引擎")
    if cur == qa_common.FORMAT:
        print(f"{qa} 已经是第 {cur} 版，不用升级")
        return
    all_done, all_todo = [], []
    while cur < qa_common.FORMAT:
        step = MIGRATIONS.get(cur)
        if step is None:
            sys.exit(f"没有从第 {cur} 版升级的办法")
        text, done, todo = step(qa, text)
        all_done += [f"第 {cur}→{cur + 1} 版：{d}" for d in done]
        all_todo += todo
        cur += 1
    cfg_path.write_text(text, encoding="utf-8")
    print(f"{qa} 升到第 {cur} 版")
    for d in all_done:
        print(f"  改了：{d}")
    for t in all_todo:
        print(f"  要你处理：{t}")


def check(root: Path) -> None:
    qa = qa_common.find_project(root)
    if qa is None:
        sys.exit(f"{root} 往上找不到 .qa-agent/config.yaml，先 init")
    f = qa_common.read_config(qa).get("format", 0)
    state = "对得上" if f == qa_common.FORMAT else ("要升级（--upgrade）" if f < qa_common.FORMAT else "引擎太旧，先更新引擎")
    print(f"{qa}：项目第 {f} 版，引擎第 {qa_common.FORMAT} 版，{state}")
    sys.exit(0 if f == qa_common.FORMAT else 1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--web", help="被测网页的测试环境地址，如 https://test.example.com")
    ap.add_argument("--name", help="项目名（写进 .qa-agent/README.md），默认用目录名")
    ap.add_argument("--prefix", default="AI-QA", help="测试数据的名字前缀，默认 AI-QA")
    ap.add_argument("--role", default="tester", help="默认角色 key，默认 tester")
    ap.add_argument("--upgrade", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    root = Path(a.root).expanduser().resolve()
    if a.upgrade:
        upgrade(root)
    elif a.check:
        check(root)
    else:
        if not a.web:
            sys.exit("init 要写 --web <测试环境地址>")
        init(root, a.web.rstrip("/"), a.name or root.name, a.prefix, a.role)


if __name__ == "__main__":
    main()
