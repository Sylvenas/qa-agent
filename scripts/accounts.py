#!/usr/bin/env python3
"""qa-agent：读项目的测试账号表 knowledge/accounts.local.md（不进 git）。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/accounts.py list     每个角色 → ego profile、账号、能不能自动登录、用来做什么、限制（不打印密码）
                                                                  AI 看账号用它，不要直接读 accounts.local.md（里面有密码）

表的写法见引擎 templates/project/knowledge/accounts.example.md：
  「角色 key」表：一行一个角色，列 角色 key、对应下表的角色、ego profile、账号（邮箱）
  账号明细表：一行一个账号，列里有 邮箱（测试环境账号）、密码、用来做什么……
老写法（角色表没有账号列、明细表按 **profile 名** 对应账号）也认。

密码只给脚本用：`_secret <角色>` 由 ego 里的登录函数（evidence.mjs 的 ensureLogin）和 device.py login 调，
要带环境变量 QA_AGENT_INTERNAL=1，否则不打印。不要在对话、报告、提交说明里出现密码。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
GUEST_RE = re.compile(r"保持未登录|未登录访客")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Markdown 表格：[(表头, [行 …])]。"""
    out, lines, i = [], text.splitlines(), 0
    while i < len(lines) - 1:
        if lines[i].lstrip().startswith("|") and re.fullmatch(r"\s*\|?[\s:|-]+\|?\s*", lines[i + 1]) and "-" in lines[i + 1]:
            head, rows, i = _cells(lines[i]), [], i + 2
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            out.append((head, rows))
        else:
            i += 1
    return out


def _col(head: list[str], *keys: str) -> int | None:
    for k in keys:
        for i, h in enumerate(head):
            if k in h:
                return i
    return None


def _get(row: list[str], i: int | None) -> str:
    return row[i] if i is not None and i < len(row) else ""


def _plain(s: str) -> str:
    """去掉 Markdown 的 ` 和 **、括号里的备注。"""
    s = re.split(r"[（(]", s)[0]
    return s.replace("`", "").replace("*", "").strip()


def _profile(cell: str) -> str:
    m = re.search(r"\*\*([^*]+)\*\*", cell)
    name = m.group(1) if m else _plain(cell)
    return "" if not name or "缺" in name or name in ("—", "-") else name.strip()


def _email(cell: str) -> str | None:
    m = EMAIL_RE.search(cell or "")
    return m.group(0) if m else None


def load(qa: Path) -> dict:
    """{"roles": {key: {...}}, "accounts": [{...}]}；文件不存在时都是空的。"""
    f = qa / "knowledge" / "accounts.local.md"
    roles: dict[str, dict] = {}
    accounts: list[dict] = []
    if not f.exists():
        return {"roles": roles, "accounts": accounts, "file": str(f)}
    for head, rows in tables(f.read_text(encoding="utf-8")):
        if _col(head, "角色 key", "角色key") is not None:
            ck, cd, cp, ce = 0, _col(head, "对应", "说明"), _col(head, "profile"), _col(head, "账号", "邮箱")
            for r in rows:
                m = re.fullmatch(r"`([^`]+)`", _get(r, ck))
                if not m:
                    continue
                line = " | ".join(r)
                roles[m.group(1)] = {"key": m.group(1), "desc": _get(r, cd), "profile": _profile(_get(r, cp)),
                                     "email": _email(_get(r, ce)) if ce is not None else None,
                                     "guest": bool(GUEST_RE.search(line))}
            continue
        ce = _col(head, "邮箱", "账号")
        if ce is None and _col(head, "profile") is None:
            continue
        cp, cw, cu, cl = _col(head, "profile"), _col(head, "密码"), _col(head, "用来", "用途"), _col(head, "限制")
        for r in rows:
            line = " | ".join(r)
            accounts.append({"role": _get(r, 0), "profile": _profile(_get(r, cp)) if cp is not None else "",
                             "email": _email(_get(r, ce)) or _email(line), "password": _plain_secret(_get(r, cw)),
                             "purpose": _get(r, cu), "limits": _get(r, cl), "guest": bool(GUEST_RE.search(line))})
    return {"roles": roles, "accounts": accounts, "file": str(f)}


def _plain_secret(cell: str) -> str | None:
    s = cell.strip()
    if s.startswith("`") and s.endswith("`") and len(s) >= 2:
        s = s[1:-1]
    return None if not s or s in ("—", "-") else s


def resolve(qa: Path, key: str, data: dict | None = None) -> dict:
    """角色 → {key, profile, email, guest, password}。角色不在表里抛 RuntimeError。"""
    data = data or load(qa)
    r = data["roles"].get(key)
    if not r:
        raise RuntimeError(f"角色 {key} 不在 knowledge/accounts.local.md 的「角色 key」表里")
    email, guest = r["email"], r["guest"]
    acc = None
    if email:
        acc = next((a for a in data["accounts"] if a["email"] and a["email"].lower() == email.lower()), None)
    elif r["profile"]:  # 老写法：明细表按 profile 名对应账号
        acc = next((a for a in data["accounts"] if a["profile"] == r["profile"]), None)
        email = acc["email"] if acc else None
    if acc and acc["guest"]:
        guest, email = True, None
    return {"key": key, "profile": r["profile"], "email": None if guest else email, "guest": guest, "desc": r["desc"],
            "password": None if guest or not acc else acc["password"],
            "purpose": acc["purpose"] if acc else "", "limits": acc["limits"] if acc else ""}


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if len(sys.argv) >= 3 and sys.argv[1] == "_secret":
        if os.environ.get("QA_AGENT_INTERNAL") != "1":
            sys.exit("_secret 只给脚本用")
        qa = Path(os.environ["QA_AGENT_PROJECT"]) if os.environ.get("QA_AGENT_PROJECT") else None
        if qa is None:
            import qa_common
            qa = qa_common.project()
        try:
            print(json.dumps(resolve(qa, sys.argv[2]), ensure_ascii=False))
        except RuntimeError as e:
            sys.exit(str(e))
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "list":
        import qa_common
        qa = qa_common.project()
        data = load(qa)
        if not data["roles"]:
            sys.exit(f"{data['file']} 不存在或没有「角色 key」表")
        for k in data["roles"]:
            r = resolve(qa, k, data)
            who = "保持未登录" if r["guest"] else (r["email"] or "（没有账号）")
            pw = "" if r["guest"] else ("，有密码（能自动登录）" if r["password"] else "，没有密码（不能自动登录）")
            print(f"{k}\tprofile {r['profile'] or '（没有）'}\t{who}{pw}")
            for label, v in (("角色", r["desc"]), ("用来做什么", r["purpose"]), ("限制", r["limits"])):
                if v and v not in ("—", "-"):
                    print(f"\t{label}：{v}")
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
