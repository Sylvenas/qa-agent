#!/usr/bin/env python3
"""定范围：字段地图（页面上有什么）、状态图（有状态的对象：每个状态下每个动作能不能做）、需求清单（这次要做什么）对上用例，
画成给人确认的范围图、测完的结果图。不调模型，只看文件。

  python3 ~/.claude/skills/qa-agent/scripts/scope.py check [功能 ...] [--req tests/需求/<名字>.yaml ...]
  python3 ~/.claude/skills/qa-agent/scripts/scope.py draw  [功能 ...] [--req ...] --run <id> [--result]

check：检查字段地图、状态图和需求清单的写法；列出要人判断的、还没有用例的；需求清单写了 diff 的，列出改了但还没对上需求的代码文件。
       功能目录下有 状态图.yaml 就一起查、一起画：没写的格子算要你判断，从起点走不到的状态、没有出路又不是终态的状态给提醒。
       有错误（写法不对、改动文件没判断）时退出码为 1。
draw：画范围图（runs/<id>/范围图.html）；加 --result 按这次 run.json 的结果画结果图（runs/<id>/结果图.html）。
功能不写时：给了 --req 就用需求清单的 targets，否则用所有有字段地图的功能。
在项目目录里跑（往上找 .qa-agent/）。做法和格式见引擎的 docs/scope.md。
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

QA = qa_common.project()
CFG = qa_common.config(QA)
TESTS = QA / "tests"
REQ_DIR = TESTS / "需求"
FIELD_MAP = "字段地图.yaml"
STATE_MAP = "状态图.yaml"

KINDS =("页面", "标签页", "分区", "弹窗", "字段", "选项", "按钮", "列", "状态")
SEEN = ("两边", "页面", "代码")
STATUS = ("要测", "问开发", "待拍板", "不可测")
UNMATCHED = ("待拍板", "不用测")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{0,7}$")
SID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")   # 状态、动作的 id：不含点，格子写成 <状态>.<动作>
CELL_KINDS = ("to", "deny", "na", "ask")       # 一格只能是其中一种：可以（去到哪）/ 不可以 / 没有这种组合 / 说不清

# 图上的状态：图标、给人看的名字、样式
STATES = {
    "has": ("●", "已有用例", "has"),
    "todo": ("○", "要补用例", "todo"),
    "ask": ("?", "要你判断", "ask"),
    "skip": ("◌", "不测", "skip"),
    "pass": ("✓", "通过", "pass"),
    "fail": ("✕", "失败", "fail"),
    "known": ("✕", "已知问题", "fail"),
    "decide": ("?", "待拍板", "ask"),
    "changed": ("?", "行为变了", "ask"),
    "notrun": ("○", "没测到", "todo"),
}
SCOPE_ORDER = ("ask", "todo", "has", "skip")
RESULT_ORDER = ("fail", "known", "decide", "changed", "ask", "notrun", "pass", "skip")
STEP_VERDICTS = ("pass", "fail", "blocked", "untested")


class Problems:
    def __init__(self) -> None:
        self.items: dict[str, list[tuple[str, str]]] = {}

    def add(self, where: str, level: str, msg: str) -> None:
        self.items.setdefault(where, []).append((level, msg))

    def errors(self) -> int:
        return sum(1 for v in self.items.values() for lv, _ in v if lv == "错误")

    def of(self, where: str) -> list[tuple[str, str]]:
        return sorted(self.items.get(where, []), key=lambda x: x[0] != "错误")


def rel(p: Path) -> str:
    try:
        return str(p.relative_to(QA))
    except ValueError:
        return str(p)


def as_list(v) -> list:
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def load_yaml(p: Path):
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        return e


def platform_of(target: str) -> str | None:
    t = (CFG.get("targets") or {}).get(target) or {}
    if t.get("platform"):
        return t["platform"]
    found = [d.parent.name for d in TESTS.glob(f"*/{target}") if d.is_dir() and d.parent.name != "需求"]
    return found[0] if found else None


def path_hits(changed: str, entry: str) -> bool:
    entry, changed = entry.strip().lstrip("/").rstrip("/"), changed.rstrip("/")
    return changed == entry or changed.startswith(entry + "/") or entry.startswith(changed + "/")


def split_code(entry: str) -> tuple[str, str]:
    repo, _, p = str(entry).replace("`", "").partition(":")
    return repo.strip(), p.strip().lstrip("/")


# ---------- 字段地图 ----------

@dataclass
class Node:
    id: str
    name: str
    kind: str
    seen: str
    when: str = ""
    rule: str = ""
    skip: str = ""
    note: str = ""
    parent: "Node | None" = None
    children: list["Node"] = field(default_factory=list)
    refs: list[tuple[str, int]] = field(default_factory=list)  # (用例相对路径, 第几步)
    reqs: list[str] = field(default_factory=list)              # 连着的需求条目

    def skipped(self) -> str:
        n: Node | None = self
        while n:
            if n.skip:
                return n.skip
            n = n.parent
        return ""


@dataclass
class FieldMap:
    target: str
    platform: str
    path: Path
    title: str
    nodes: dict[str, Node]
    roots: list[Node]


def load_field_map(target: str, probs: Problems) -> FieldMap | None:
    platform = platform_of(target)
    if not platform:
        probs.add(target, "错误", f"功能 {target} 不在 config.yaml 的 targets 里，tests/ 下也没有这个目录")
        return None
    path = TESTS / platform / target / FIELD_MAP
    where = rel(path)
    if not path.exists():
        return None
    data = load_yaml(path)
    if isinstance(data, Exception) or not isinstance(data, dict):
        probs.add(where, "错误", f"解析不了：{data}" if isinstance(data, Exception) else "内容要是一个字典（page、looked、code、items）")
        return None
    if not data.get("looked"):
        probs.add(where, "提醒", "没写 looked：字段地图要对照页面看过，写是哪次运行看的（look- 截图在那次的 run 目录）")
    if CFG.get("code") and not data.get("code"):
        probs.add(where, "提醒", "没写 code：读了哪些代码（仓库:路径）。只看页面会漏掉有条件才出现的项")
    repos = set((CFG.get("code") or {}).keys())
    for c in as_list(data.get("code")):
        repo, p = split_code(c)
        if not p or (repos and repo not in repos):
            probs.add(where, "错误", f"code「{c}」要写成 仓库:路径，仓库是 config.yaml 的 code 里的名字")
    nodes: dict[str, Node] = {}

    def walk(items, parent: Node | None, trail: str) -> list[Node]:
        out = []
        if not isinstance(items, list):
            probs.add(where, "错误", f"{trail or '顶层'} 的 items 要写成列表")
            return out
        for i, it in enumerate(items, 1):
            at = f"{trail}/{i}" if trail else str(i)
            if not isinstance(it, dict):
                probs.add(where, "错误", f"第 {at} 项要写成 id、name、kind、seen")
                continue
            nid = str(it.get("id") or "")
            if not nid:
                probs.add(where, "错误", f"第 {at} 项（{it.get('name', '')}）没写 id")
                continue
            if not ID_RE.match(nid):
                probs.add(where, "错误", f"{nid}：id 只用小写英文、数字、点、横线，用例里要引用它")
            if nid in nodes:
                probs.add(where, "错误", f"id {nid} 重复")
            for k in ("name", "kind", "seen"):
                if not it.get(k):
                    probs.add(where, "错误", f"{nid} 没写 {k}")
            if it.get("kind") and it["kind"] not in KINDS:
                probs.add(where, "错误", f"{nid} 的 kind 只能是 {' / '.join(KINDS)}")
            if it.get("seen") and it["seen"] not in SEEN:
                probs.add(where, "错误", f"{nid} 的 seen 只能是 {' / '.join(SEEN)}")
            if "skip" in it and not str(it.get("skip") or "").strip():
                probs.add(where, "错误", f"{nid} 写了 skip 没写原因")
            n = Node(nid, str(it.get("name") or ""), str(it.get("kind") or ""), str(it.get("seen") or ""),
                     str(it.get("when") or ""), str(it.get("rule") or ""), str(it.get("skip") or ""),
                     str(it.get("note") or ""), parent)
            nodes.setdefault(nid, n)
            if it.get("items") is not None:
                n.children = walk(it.get("items"), n, at)
            out.append(n)
        return out

    roots = walk(data.get("items"), None, "")
    if not roots:
        probs.add(where, "错误", "items 是空的")
    return FieldMap(target, platform, path, str(data.get("page") or target), nodes, roots)


def scope_state(n: Node) -> str:
    if n.skipped():
        return "skip"
    if n.seen == "代码" and not n.when and not n.refs:
        return "ask"
    return "has" if n.refs else "todo"


def counted(n: Node) -> bool:
    """算进计数的：叶子项；被步骤直接引用的父项；本身要你判断的父项。只是装子项的父项不单独算。"""
    return not n.children or bool(n.refs) or scope_state(n) == "ask"


# ---------- 状态图（有状态的对象：每个状态下每个动作能不能做、做完去哪） ----------

@dataclass
class Cell:
    state: str
    action: str
    to: str = ""       # 可以：做完去到哪个状态（和 state 相同是状态不变）
    deny: str = ""     # 不可以：怎么个不可以（按钮不显示、接口拒绝…）
    na: str = ""       # 没有这种组合：原因；不用测、不算数
    ask: str = ""      # 说不清：要问的问题
    skip: str = ""     # 可以 / 不可以的格子不测的原因
    basis: str = ""
    note: str = ""
    missing: bool = False                                      # 状态图里没写这一格：要你判断
    refs: list[tuple[str, int]] = field(default_factory=list)  # (用例相对路径, 第几步)

    @property
    def id(self) -> str:
        return f"{self.state}.{self.action}"


@dataclass
class StateMap:
    target: str
    platform: str
    path: Path
    title: str
    states: dict[str, dict]    # id → { name, final }
    actions: dict[str, dict]   # id → { name, who }
    initial: str
    cells: dict[str, Cell]     # 整张矩阵：每个 状态 × 动作 一格，没写的 missing


def cell_state(c: Cell) -> str:
    if c.na:
        return "na"
    if c.skip:
        return "skip"
    if c.ask or c.missing:
        return "ask"
    return "has" if c.refs else "todo"


def load_state_map(target: str, probs: Problems) -> StateMap | None:
    platform = platform_of(target)
    if not platform:
        return None
    path = TESTS / platform / target / STATE_MAP
    where = rel(path)
    if not path.exists():
        return None
    data = load_yaml(path)
    if isinstance(data, Exception) or not isinstance(data, dict):
        probs.add(where, "错误", f"解析不了：{data}" if isinstance(data, Exception) else "内容要是一个字典（object、initial、states、actions、cells）")
        return None
    repos = set((CFG.get("code") or {}).keys())
    if CFG.get("code") and not data.get("code"):
        probs.add(where, "提醒", "没写 code：状态和流转定义在哪（仓库:路径）。只看页面会漏掉界面上没露出来的状态")
    for c in as_list(data.get("code")):
        repo, p = split_code(c)
        if not p or (repos and repo not in repos):
            probs.add(where, "错误", f"code「{c}」要写成 仓库:路径，仓库是 config.yaml 的 code 里的名字")

    def named(key: str, what: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        rows = data.get(key)
        if not isinstance(rows, list) or not rows:
            probs.add(where, "错误", f"{key} 要写成列表：[{{id, name}}]（{what}）")
            return out
        for i, it in enumerate(rows, 1):
            if not isinstance(it, dict) or not it.get("id"):
                probs.add(where, "错误", f"{key} 第 {i} 项要写 id 和 name")
                continue
            sid = str(it["id"])
            if not SID_RE.match(sid):
                probs.add(where, "错误", f"{key} 的 {sid}：id 只用小写英文、数字、横线、下划线（不能有点），用例里按 <状态>.<动作> 引用")
            if sid in out:
                probs.add(where, "错误", f"{key} 的 id {sid} 重复")
            if not it.get("name"):
                probs.add(where, "错误", f"{key} 的 {sid} 没写 name（界面上叫什么）")
            out.setdefault(sid, {**it, "name": str(it.get("name") or sid)})
        return out

    states = named("states", "对象有哪些状态")
    actions = named("actions", "用户或系统能做的动作")
    initial = str(data.get("initial") or "")
    if states and initial not in states:
        probs.add(where, "错误", "initial 要写对象刚建出来时的状态 id" + (f"（现在是 {initial}，不在 states 里）" if initial else ""))
    cells = {f"{s}.{a}": Cell(s, a, missing=True) for s in states for a in actions}
    rows = data.get("cells")
    if not isinstance(rows, list):
        probs.add(where, "错误", "cells 要写成列表：每格 {state, action, to / deny / na / ask 之一}")
        rows = []

    def expand(v, known: dict, what: str, at: str) -> list[str]:
        vals = list(known) if v == "*" else [str(x) for x in as_list(v)]
        if not vals:
            probs.add(where, "错误", f"{at} 没写 {what}")
        for x in vals:
            if x not in known:
                probs.add(where, "错误", f"{at} 的 {what}「{x}」不在 {what}s 里")
        return [x for x in vals if x in known]

    for i, it in enumerate(rows, 1):
        at = f"cells 第 {i} 条"
        if not isinstance(it, dict):
            probs.add(where, "错误", f"{at} 要写成 {{state, action, to / deny / na / ask 之一}}")
            continue
        kinds = [k for k in CELL_KINDS if it.get(k) not in (None, "")]
        if len(kinds) != 1:
            probs.add(where, "错误", f"{at}（{it.get('state')} × {it.get('action')}）要写 to（做完去到哪个状态）、deny（不可以）、na（没有这种组合）、ask（说不清）其中一个")
            continue
        kind = kinds[0]
        if kind == "to" and str(it["to"]) not in states:
            probs.add(where, "错误", f"{at} 的 to「{it['to']}」不在 states 里")
            continue
        if "skip" in it and not str(it.get("skip") or "").strip():
            probs.add(where, "错误", f"{at} 写了 skip 没写原因")
        if it.get("skip") and kind in ("na", "ask"):
            probs.add(where, "错误", f"{at}：{kind} 的格子本来就不测，不用写 skip")
        for s in expand(it.get("state"), states, "state", at):
            for a in expand(it.get("action"), actions, "action", at):
                c = cells[f"{s}.{a}"]
                if not c.missing:
                    probs.add(where, "错误", f"格子 {c.id} 写了两遍")
                    continue
                cells[c.id] = Cell(s, a, **{kind: str(it[kind])}, skip=str(it.get("skip") or "") if kind in ("to", "deny") else "",
                                   basis="、".join(str(x) for x in as_list(it.get("basis"))), note=str(it.get("note") or ""))

    # 顺着「可以」的流转走一遍：走不到的状态、没有出路又不是终态的状态
    if initial in states:
        nxt: dict[str, set[str]] = {s: set() for s in states}
        for c in cells.values():
            if c.to and c.to != c.state:
                nxt[c.state].add(c.to)
        seen, todo = {initial}, [initial]
        while todo:
            for t in nxt[todo.pop()]:
                if t not in seen:
                    seen.add(t)
                    todo.append(t)
        for s in states:
            if s not in seen:
                probs.add(where, "提醒", f"状态 {s}（{states[s]['name']}）从 {initial} 走不到：少写了一条流转，或者它是别处直接建出来的（那就在 note 里写明）")
            final = bool(states[s].get("final"))
            if not nxt[s] and not final:
                probs.add(where, "提醒", f"状态 {s}（{states[s]['name']}）没有去别的状态的路：是终态就写 final: true，不是就补上流转")
            if nxt[s] and final:
                probs.add(where, "提醒", f"状态 {s}（{states[s]['name']}）写了 final，却能去到 {'、'.join(sorted(nxt[s]))}")
    return StateMap(target, platform, path, str(data.get("object") or target), states, actions, initial, cells)


# ---------- 需求清单 ----------

@dataclass
class Requirement:
    path: Path
    key: str
    title: str
    targets: list[str]
    sources: dict
    items: list[dict]
    unmatched: list[dict]
    changed: list[tuple[str, str]] = field(default_factory=list)
    unjudged: list[str] = field(default_factory=list)
    refs: dict[str, list[tuple[str, int]]] = field(default_factory=dict)


def load_requirement(path: Path, maps: dict[str, FieldMap], probs: Problems) -> Requirement | None:
    where = rel(path)
    if not path.exists():
        probs.add(where, "错误", "需求清单不存在")
        return None
    data = load_yaml(path)
    if isinstance(data, Exception) or not isinstance(data, dict):
        probs.add(where, "错误", f"解析不了：{data}" if isinstance(data, Exception) else "内容要是一个字典（key、title、sources、items）")
        return None
    key = str(data.get("key") or "")
    if not KEY_RE.match(key):
        probs.add(where, "错误", "key 要写成 1–8 位大写字母开头的短名（如 PP），条目编号是 <key>-01")
    if not data.get("title"):
        probs.add(where, "错误", "没写 title")
    targets = [str(t) for t in as_list(data.get("targets"))]
    known_targets = set((CFG.get("targets") or {}).keys())
    for t in targets:
        if known_targets and t not in known_targets:
            probs.add(where, "错误", f"targets 里的 {t} 不在 config.yaml 的 targets 里")
    sources = data.get("sources") or {}
    if not isinstance(sources, dict) or not sources:
        probs.add(where, "错误", "sources 要写成 {简称: {kind, ref}}：读过的 PRD、Jira、Slack 讨论、对话")
        sources = {}
    for k, s in sources.items():
        if not isinstance(s, dict) or not s.get("kind") or not s.get("ref"):
            probs.add(where, "错误", f"来源 {k} 要写 kind（PRD / Jira / Slack / 会议 / 对话）和 ref（链接、文件或日期）")
    repos = set((CFG.get("code") or {}).keys())
    items = data.get("items") if isinstance(data.get("items"), list) else []
    if not items:
        probs.add(where, "错误", "items 是空的")
    seen_ids: set[str] = set()
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            probs.add(where, "错误", f"第 {i} 条要写成 id、text、quote、from、status")
            continue
        iid = str(it.get("id") or f"第 {i} 条")
        if not re.match(rf"^{re.escape(key)}-\d{{2,}}$", iid):
            probs.add(where, "错误", f"{iid}：编号要写成 {key or '<key>'}-01")
        if iid in seen_ids:
            probs.add(where, "错误", f"编号 {iid} 重复")
        seen_ids.add(iid)
        st = it.get("status")
        if st not in STATUS:
            probs.add(where, "错误", f"{iid} 的 status 只能是 {' / '.join(STATUS)}")
        if not it.get("text"):
            probs.add(where, "错误", f"{iid} 没写 text：一句能验证的话")
        src = str(it.get("from") or "").split()
        if not src:
            probs.add(where, "错误", f"{iid} 没写 from：出自哪个来源、哪一节或哪条消息")
        elif src[0] not in sources:
            probs.add(where, "错误", f"{iid} 的 from 要以 sources 里的简称开头（{'、'.join(sources) or '先写 sources'}）")
        if st == "要测" and not it.get("quote"):
            probs.add(where, "错误", f"{iid} 要测的条目要有 quote：来源里的原话，原样保留")
        if st in ("问开发", "不可测") and not it.get("ask"):
            probs.add(where, "错误", f"{iid} 是{st}，ask 写要问的问题（一句）")
        if st == "待拍板" and not (it.get("conflict") or it.get("ask")):
            probs.add(where, "错误", f"{iid} 是待拍板，conflict 写两边的原话和出处")
        for c in as_list(it.get("code")):
            repo, p = split_code(c)
            if not p or (repos and repo not in repos):
                probs.add(where, "错误", f"{iid} 的 code「{c}」要写成 仓库:路径")
        for f in as_list(it.get("fields")):
            t, _, fid = str(f).rpartition(":")
            t = t or (targets[0] if len(targets) == 1 else "")
            if not t:
                probs.add(where, "错误", f"{iid} 的 fields「{f}」要写成 功能:id（需求涉及多个功能）")
            elif t in maps and fid not in maps[t].nodes:
                probs.add(where, "错误", f"{iid} 的 fields「{f}」在 {t} 的字段地图里找不到")
            elif t not in maps:
                probs.add(where, "提醒", f"{iid} 连到 {t} 的字段，但 {t} 还没有字段地图")
    unmatched = data.get("unmatched") or []
    if not isinstance(unmatched, list):
        probs.add(where, "错误", "unmatched 要写成列表：[{code, note, status}]")
        unmatched = []
    for u in unmatched:
        if not isinstance(u, dict) or not u.get("code"):
            probs.add(where, "错误", f"unmatched 每条要写 code（仓库:路径）、note、status：{u}")
            continue
        if u.get("status") not in UNMATCHED:
            probs.add(where, "错误", f"unmatched 的 {u['code']}：status 只能是 {' / '.join(UNMATCHED)}")
        if not u.get("note"):
            probs.add(where, "错误", f"unmatched 的 {u['code']}：note 写改了什么（待拍板）或为什么不用测")
    req = Requirement(path, key, str(data.get("title") or key), targets, sources, items, unmatched)

    # 对账：改动的每个文件，要么在某条的 code 里，要么在 unmatched 里
    code_repos = qa_common.code_repos(CFG, QA)
    for spec in as_list(data.get("diff")):
        repo, _, rng = str(spec).partition("=")
        if not rng or repo not in code_repos:
            probs.add(where, "错误", f"diff「{spec}」要写成 仓库=范围（如 web=origin/main..origin/feature-x），仓库在 config.yaml 的 code 里")
            continue
        r = subprocess.run(["git", "-C", str(code_repos[repo]["path"]), "diff", "--name-only", rng],
                           capture_output=True, text=True)
        if r.returncode != 0:
            probs.add(where, "错误", f"{repo} 的 git diff {rng} 失败（先 fetch？）：{r.stderr.strip()[:200]}")
            continue
        req.changed += [(repo, p) for p in r.stdout.split() if p]
    if as_list(data.get("diff")):
        claimed = [split_code(c) for it in items if isinstance(it, dict) for c in as_list(it.get("code"))]
        claimed += [split_code(u["code"]) for u in unmatched if isinstance(u, dict) and u.get("code")]
        for repo, p in req.changed:
            if not any(r2 == repo and path_hits(p, e) for r2, e in claimed):
                req.unjudged.append(f"{repo}:{p}")
        if req.unjudged:
            probs.add(where, "错误", f"{len(req.unjudged)} 个改动文件还没对上需求：每个写进某条的 code，或写进 unmatched"
                      "（用户能感知的写 待拍板，纯重构、样式、测试文件写 不用测 并说明）")
        for it in items:
            if isinstance(it, dict) and it.get("status") == "要测" and not it.get("code"):
                probs.add(where, "错误", f"{it.get('id')} 要测但没写 code：改动里找不到对应代码的，改成 问开发")
    return req


def all_requirements() -> list[Path]:
    return sorted(REQ_DIR.glob("*.y*ml")) if REQ_DIR.exists() else []


# ---------- 用例里的引用 ----------

def link_cells(smaps: dict[str, StateMap], probs: Problems) -> None:
    """用例步骤的 cells（测了状态图的哪几格，写 <状态>.<动作>）连到状态图上。"""
    for t, sm in smaps.items():
        for p in sorted((TESTS / sm.platform / t).glob("*.y*ml")):
            if p.name in (FIELD_MAP, STATE_MAP):
                continue
            case = load_yaml(p)
            if not isinstance(case, dict):
                continue
            for i, s in enumerate(case.get("steps") or [], 1):
                if not isinstance(s, dict):
                    continue
                for cid in as_list(s.get("cells")):
                    c = sm.cells.get(str(cid))
                    if c is None:
                        probs.add(rel(p), "错误", f"s{i} 的 cells 里 {cid} 不在 {rel(sm.path)} 里（写成 <状态 id>.<动作 id>）")
                    elif c.na:
                        probs.add(rel(p), "错误", f"s{i} 测了状态图里写着「没有这种组合」的 {cid}：能测到说明组合存在，把那一格改成 to 或 deny")
                    elif c.missing or c.ask:
                        probs.add(rel(p), "错误", f"s{i} 测了状态图里还没定的 {cid}：先在状态图里写清这一格是 to 还是 deny，再按它写预期")
                    else:
                        c.refs.append((rel(p), i))
                        if c.skip:
                            probs.add(rel(p), "提醒", f"s{i} 测了写了 skip 的 {cid}：去掉状态图里的 skip，或这一步不标它")


def link_cases(maps: dict[str, FieldMap], reqs: list[Requirement], probs: Problems, targets: list[str]) -> None:
    req_ids = {str(it.get("id")): r for r in reqs for it in r.items if isinstance(it, dict)}
    other_req_ids: set[str] = set()
    for p in all_requirements():
        d = load_yaml(p)
        if isinstance(d, dict):
            other_req_ids |= {str(it.get("id")) for it in d.get("items") or [] if isinstance(it, dict)}
    for t, fm in maps.items():
        for p in sorted((TESTS / fm.platform / t).glob("*.y*ml")):
            if p.name in (FIELD_MAP, STATE_MAP):
                continue
            case = load_yaml(p)
            if not isinstance(case, dict):
                continue
            for i, s in enumerate(case.get("steps") or [], 1):
                if not isinstance(s, dict):
                    continue
                for fid in as_list(s.get("items")):
                    if str(fid) in fm.nodes:
                        fm.nodes[str(fid)].refs.append((rel(p), i))
                        if fm.nodes[str(fid)].skipped():
                            probs.add(rel(p), "提醒", f"s{i} 测了写了 skip 的 {fid}：去掉字段地图里的 skip，或这一步不标它")
                    else:
                        probs.add(rel(p), "错误", f"s{i} 的 items 里 {fid} 不在 {rel(fm.path)} 里")
    # 需求条目的用例可以在任何功能下；引用错了只报这次检查的功能里的
    scope_dirs = [TESTS / pf / t for t in targets if (pf := platform_of(t))]
    for p in sorted(TESTS.rglob("*.y*ml")):
        if p.name in (FIELD_MAP, STATE_MAP) or REQ_DIR in p.parents or "checklists" in p.parts:
            continue
        case = load_yaml(p)
        if not isinstance(case, dict):
            continue
        for i, s in enumerate(case.get("steps") or [], 1):
            if not isinstance(s, dict):
                continue
            for rid in as_list(s.get("req")):
                r = req_ids.get(str(rid))
                if r:
                    r.refs.setdefault(str(rid), []).append((rel(p), i))
                elif str(rid) not in other_req_ids and any(d in p.parents for d in scope_dirs):
                    probs.add(rel(p), "错误", f"s{i} 的 req 里 {rid} 不在任何需求清单（tests/需求/）里")
    # 需求条目连着的字段
    for r in reqs:
        for it in r.items:
            if not isinstance(it, dict):
                continue
            for f in as_list(it.get("fields")):
                t, _, fid = str(f).rpartition(":")
                t = t or (r.targets[0] if len(r.targets) == 1 else "")
                if t in maps and fid in maps[t].nodes:
                    maps[t].nodes[fid].reqs.append(str(it.get("id")))


def req_scope_state(it: dict, refs: list) -> str:
    st = it.get("status")
    if st in ("问开发", "待拍板", "不可测"):
        return "ask"
    return "has" if refs else "todo"


# ---------- 这次运行的结果 ----------

def step_results(run_dir: Path) -> dict[tuple[str, int], str]:
    """(用例相对路径, 第几步) → pass / fail / known / decide；没执行到的不在里面。"""
    from report import step_kind  # noqa: E402  失败的那一步怎么算，和报告用同一套
    rj = run_dir / "run.json"
    if not rj.exists():
        sys.exit(f"{rj} 不存在：先写 run.json（结果图按它画）")
    run = json.loads(rj.read_text(encoding="utf-8"))
    out: dict[tuple[str, int], str] = {}
    kind_of = {"fail": "fail", "known-bug": "known", "decision": "decide", "changed": "changed"}
    for t in run.get("tests") or []:
        f = t.get("file")
        if not f:
            continue
        if not (QA / f).exists():
            print(f"提醒：run.json 里 {t.get('id')} 的用例 {f} 不在了（改名或删了），它的结果不画")
            continue
        case = load_yaml(QA / f)
        csteps = (case.get("steps") or []) if isinstance(case, dict) else []
        rsteps = t.get("steps") or []
        if not rsteps:  # 只有整条的结论：通过的每步都算通过，其余说不清是哪步，不算
            if t.get("verdict") == "pass":
                for i in range(1, len(csteps) + 1):
                    out[(f, i)] = "pass"
            continue
        for s in rsteps:
            m = re.match(r"^s(\d+)", str(s.get("id", "")))
            if not m:
                continue
            n = int(m.group(1))
            v = s.get("verdict")
            if v not in STEP_VERDICTS:
                print(f"提醒：run.json 里 {t.get('id')}-{s.get('id')} 的 verdict「{v}」不认识（{' / '.join(STEP_VERDICTS)}），按没测到画")
            if v == "pass":
                out[(f, n)] = "pass"
            elif v == "fail":
                cs = csteps[n - 1] if 0 < n <= len(csteps) else None
                out[(f, n)] = kind_of.get(step_kind(cs), "fail")
    return out


def result_state(refs: list[tuple[str, int]], results: dict, fallback: str) -> str:
    """fallback：没有引用它的步骤时的状态（不测、要你判断、要补用例）。"""
    if not refs:
        return "notrun" if fallback == "todo" else fallback
    done = [results[r] for r in refs if r in results]
    if not done:
        return "notrun"
    for k in ("fail", "known", "decide", "changed"):
        if k in done:
            return k
    return "pass"


# ---------- 画图 ----------

CSS = """
:root{--bg:#ffffff;--fg:#161616;--muted:#6f6f6f;--card:#f4f4f4;--line:#c6c6c6;--group:#fafafa;
--blue:#0f62fe;--on-blue:#ffffff;--green:#198038;--red:#da1e28;--red-bg:#fff1f1;}
@media (prefers-color-scheme: dark){:root{--bg:#161616;--fg:#f4f4f4;--muted:#a8a8a8;--card:#262626;--line:#525252;
--group:#1c1c1c;--blue:#4589ff;--on-blue:#ffffff;--green:#42be65;--red:#fa4d56;--red-bg:#2d0709;}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 -apple-system,BlinkMacSystemFont,"PingFang SC","Segoe UI",sans-serif;padding:20px 16px 40px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 6px}h3{font-size:14px;margin:16px 0 6px;color:var(--muted)}
.sub{color:var(--muted);font-size:12px}
.legend,.counts{display:flex;flex-wrap:wrap;gap:6px 14px;margin:10px 0;font-size:12px;color:var(--muted)}
.legend span,.counts span{display:inline-flex;align-items:center;gap:4px}
.ic{display:inline-flex;width:16px;justify-content:center;font-weight:700;flex:none}
.tree{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-start}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:8px}
.group{background:var(--group);border:1px solid var(--line);border-radius:8px;padding:8px;flex:1 1 280px;min-width:0}
.group .group{flex-basis:auto}
.gh{display:flex;gap:6px;align-items:baseline;font-weight:600;margin:0 0 6px;border:1px solid transparent;border-radius:6px;padding:2px 6px}
.gh .k{font-weight:400;color:var(--muted);font-size:12px}
.kids{display:flex;flex-direction:column;gap:6px}
.card{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;min-width:0}
.row{display:flex;gap:6px;align-items:baseline}
.name{font-weight:500;overflow-wrap:anywhere}
.meta{color:var(--muted);font-size:12px;margin:2px 0 0 22px;overflow-wrap:anywhere}
.tag{font-size:11px;border:1px solid var(--blue);color:var(--blue);border-radius:9px;padding:0 6px;margin-left:auto;white-space:nowrap}
.has .ic{color:var(--muted)}
.todo{background:transparent;border:1.5px dashed var(--blue)}.todo .ic{color:var(--blue)}
.ask{background:var(--blue);border-color:var(--blue);color:var(--on-blue)}.ask .meta,.ask .k{color:var(--on-blue);opacity:.9}
.ask .tag{border-color:var(--on-blue);color:var(--on-blue)}
.skip{background:transparent;border:1.5px dotted var(--line);color:var(--muted)}
.pass .ic{color:var(--green)}
.fail{border:1.5px solid var(--red);background:var(--red-bg)}.fail .ic{color:var(--red)}
.c-has,.c-skip{color:var(--muted)}.c-todo,.c-notrun,.c-ask,.c-decide{color:var(--blue)}.c-pass{color:var(--green)}.c-fail,.c-known{color:var(--red)}
.group.skip{background:transparent;border:1.5px dotted var(--line);color:var(--muted)}
.gh.has,.gh.pass{background:var(--card);border-color:var(--line)}
.svgwrap,.mxwrap{overflow-x:auto}
.mx{border-collapse:separate;border-spacing:6px;margin:4px 0 0 -6px}
.mx th{font-weight:600;font-size:12px;text-align:left;vertical-align:bottom;padding:2px 4px;white-space:nowrap}
.mx th .k{font-weight:400;color:var(--muted)}
.mx tr>th:first-child{vertical-align:top;padding-top:8px}
.mx td{vertical-align:top;min-width:128px;max-width:230px}
.mx td.na{color:var(--line);text-align:center;vertical-align:middle}
.sn{fill:var(--card);stroke:var(--line);stroke-width:1.2}.sn-init{stroke:var(--fg);stroke-width:2}.sn-in{fill:none;stroke:var(--line)}
text.st{fill:var(--fg);font-size:13px;font-weight:600}text.sk{fill:var(--muted);font-size:10px}
.e{fill:none;stroke-width:1.6}.e-has{stroke:var(--muted)}.e-todo{stroke:var(--blue);stroke-dasharray:5 4}
.e-skip{stroke:var(--line);stroke-dasharray:1 4}.e-pass{stroke:var(--green)}.e-fail{stroke:var(--red);stroke-width:2.2}.e-ask{stroke:var(--blue);stroke-width:2.4}
.m-has{fill:var(--muted)}.m-todo,.m-ask{fill:var(--blue)}.m-skip{fill:var(--line)}.m-pass{fill:var(--green)}.m-fail{fill:var(--red)}
text.el{font-size:11px;paint-order:stroke;stroke:var(--bg);stroke-width:4px;stroke-linejoin:round}
.el-has{fill:var(--fg)}.el-todo,.el-ask{fill:var(--blue)}.el-skip{fill:var(--muted)}.el-pass{fill:var(--green)}.el-fail{fill:var(--red)}
"""


def esc(s) -> str:
    return html.escape(str(s or ""))


def card(state: str, name: str, meta: list[str], tag: str = "", title: str = "") -> str:
    ic, label, cls = STATES[state]
    t = f' title="{esc(title)}"' if title else ""
    m = "".join(f'<div class="meta">{esc(x)}</div>' for x in meta if x)
    tg = f'<span class="tag">{esc(tag)}</span>' if tag else ""
    return (f'<div class="card {cls}"{t}><div class="row"><span class="ic" aria-label="{label}">{ic}</span>'
            f'<span class="name">{esc(name)}</span>{tg}</div>{m}</div>')


def refs_title(refs: list[tuple[str, int]]) -> str:
    return "、".join(f"{Path(f).stem} s{n}" for f, n in refs)


def counts_html(states: list[str], order) -> str:
    parts = []
    for k in order:
        n = states.count(k)
        if n:
            ic, label, _ = STATES[k]
            parts.append(f'<span><span class="ic c-{k}">{ic}</span>{label} {n}</span>')
    return f'<div class="counts">{"".join(parts)}</div>'


def node_state(n: Node, results: dict | None) -> str:
    s = scope_state(n)
    return s if results is None else result_state(n.refs, results, s)


def node_meta(n: Node, state: str) -> list[str]:
    if state == "skip":
        return [n.skipped()]
    if state == "ask" and n.seen == "代码" and not n.when:
        return ["代码里有，页面上没看到：出现条件是什么？"]
    return [n.when and f"出现：{n.when}", n.rule, n.note]


def render_node(n: Node, results: dict | None, states: list[str]) -> str:
    st = node_state(n, results)
    tag = "、".join(dict.fromkeys(n.reqs))
    if not n.children:
        states.append(st)
        return card(st, n.name, node_meta(n, st), tag, refs_title(n.refs))
    own = counted(n)  # 父项被直接测到（比如打开、关闭弹窗），或本身要你判断：标题条按卡片画
    if own:
        states.append(st)
    ic, label, cls = STATES[st] if own else ("", "", "")
    group_cls = " skip" if st == "skip" and n.skip else ""
    meta = "".join(f'<div class="meta" style="margin-left:0">{esc(x)}</div>' for x in node_meta(n, st) if x and (own or st == "skip"))
    kids = "".join(render_node(c, results, states) for c in n.children)
    tg = f'<span class="tag">{esc(tag)}</span>' if tag else ""
    return (f'<div class="group{group_cls}" title="{esc(refs_title(n.refs))}"><div class="gh {cls}">'
            f'<span class="ic" aria-label="{label}">{ic}</span><span>{esc(n.name)}</span><span class="k">{esc(n.kind)}</span>{tg}</div>'
            f'{meta}<div class="kids">{kids}</div></div>')


def legend(present: set[str], order) -> str:
    keys = [k for k in order if k in present] or list(order)
    return '<div class="legend">' + "".join(
        f'<span>{card(k, STATES[k][1], [])}</span>' for k in keys) + "</div>"


def cell_shown(c: Cell, results: dict | None) -> str:
    """这一格在图上的状态（没有这种组合的格子是 na，不画成卡片、不算数）。"""
    st = cell_state(c)
    if st in ("na", "ask", "skip") or results is None:
        return st
    return result_state(c.refs, results, st)


def state_matrix(sm: StateMap, results: dict | None, states: list[str]) -> str:
    """状态 × 动作：每格写可以（去到哪）/ 不可以 / 没写清（要你判断）。空着没定的格子就是漏掉的路。"""
    head = "<tr><th></th>" + "".join(
        f'<th>{esc(a["name"])}' + (f'<div class="k">{esc(a["who"])}</div>' if a.get("who") else "") + "</th>" for a in sm.actions.values()) + "</tr>"
    rows = []
    for s, sv in sm.states.items():
        tds = []
        for a in sm.actions:
            c = sm.cells[f"{s}.{a}"]
            st = cell_shown(c, results)
            if st == "na":
                tds.append(f'<td class="na" title="{esc(c.na)}">—</td>')
                continue
            states.append(st)
            main = ("→ 状态不变" if c.to == c.state else f"→ {sm.states[c.to]['name']}") if c.to else "不可以" if c.deny else "没写清"
            meta = [c.skip] if st == "skip" else [c.deny, c.ask, "这个状态下做这个动作会怎样？状态图里没写" if c.missing else "",
                                                 c.basis and f"依据：{c.basis}", c.note]
            tds.append(f"<td>{card(st, main, meta, '', refs_title(c.refs))}</td>")
        tag = "（起点）" if s == sm.initial else "（终态）" if sv.get("final") else ""
        rows.append(f'<tr><th>{esc(sv["name"])}<span class="k">{tag}</span></th>{"".join(tds)}</tr>')
    return f'<table class="mx">{head}{"".join(rows)}</table>'


def state_svg(sm: StateMap, results: dict | None) -> str:
    """状态图：状态是框，「可以」的流转是带动作名的箭头，颜色和线型同卡片（实线已有用例、蓝虚线要补、绿通过、红失败、点线不测）。
    从起点一层层往右排；往回走的箭头从下面绕，跨层的从上面绕。状态不变的动作、不可以的动作只在下面的矩阵里。"""
    if not sm.states:
        return ""
    edges = [c for c in sm.cells.values() if c.to and c.to != c.state]
    layer: dict[str, int] = {sm.initial: 0} if sm.initial in sm.states else {}
    todo = list(layer)
    while todo:
        s = todo.pop(0)
        for c in edges:
            if c.state == s and c.to not in layer:
                layer[c.to] = layer[s] + 1
                todo.append(c.to)
    last = max(layer.values(), default=-1) + 1
    cols: dict[int, list[str]] = {}
    for s in sm.states:
        cols.setdefault(layer.setdefault(s, last), []).append(s)
    W, H, GX, GY, PAD = 136, 46, 120, 44, 28
    over = [c for c in edges if layer[c.to] - layer[c.state] > 1]     # 跨层：从上面绕
    back = [c for c in edges if layer[c.to] - layer[c.state] < -1]    # 往回跨层：从下面绕
    top = PAD + (22 + 16 * len(over) if over else 0)
    tall = max(len(v) for v in cols.values())
    inner = tall * H + (tall - 1) * GY
    pos: dict[str, tuple[float, float]] = {}
    for L, members in cols.items():
        h = len(members) * H + (len(members) - 1) * GY
        for i, s in enumerate(members):
            pos[s] = (PAD + L * (W + GX), top + (inner - h) / 2 + i * (H + GY))
    bottom = top + inner
    width = PAD * 2 + len(cols) * W + (len(cols) - 1) * GX
    height = bottom + (30 + 18 * len(back) if back else 0) + PAD
    used = sorted({STATES[cell_shown(c, results)][2] for c in edges})
    out = [f'<svg viewBox="0 0 {width:.0f} {height:.0f}" width="{width:.0f}" height="{height:.0f}" role="img" aria-label="{esc(sm.title)} 的状态图">',
           "<defs>" + "".join(f'<marker id="ar-{k}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                              f'<path d="M0,0.5 L8,4 L0,7.5 z" class="m-{k}"/></marker>' for k in used) + "</defs>"]
    pairs: dict[tuple[str, str], list[Cell]] = {}
    for c in edges:
        pairs.setdefault((c.state, c.to), []).append(c)
    labels = []
    for (a, b), group in pairs.items():
        (ax, ay), (bx, by) = pos[a], pos[b]
        for k, c in enumerate(group):
            cls = STATES[cell_shown(c, results)][2]
            off = (k - (len(group) - 1) / 2) * 14
            d = layer[b] - layer[a]
            if abs(d) == 1:  # 相邻两层：朝对方的那一边出、进；来回都有时，去的走上面、回的走下面
                fwd = d == 1
                shift = (-9 if fwd else 9) if (b, a) in pairs else 0
                x1, x2 = (ax + W, bx) if fwd else (ax, bx + W)
                y1, y2 = ay + H / 2 + shift + off, by + H / 2 + shift + off
                bend = GX / 2 if fwd else -GX / 2
                path = f"M{x1:.0f},{y1:.0f} C{x1 + bend:.0f},{y1:.0f} {x2 - bend:.0f},{y2:.0f} {x2:.0f},{y2:.0f}"
                lx, ly, anchor = (x1 + x2) / 2, (y1 + y2) / 2 + (-5 if fwd or not shift else 14), "middle"
            elif d > 1:     # 跨层：从上面绕
                yt = top - 22 - 16 * over.index(c)
                x1, y1, x2, y2 = ax + W / 2 + 18, ay, bx + W / 2 - 18, by
                path = f"M{x1:.0f},{y1:.0f} C{x1:.0f},{yt:.0f} {x2:.0f},{yt:.0f} {x2:.0f},{y2:.0f}"
                lx, ly, anchor = (x1 + x2) / 2, (y1 + 6 * yt + y2) / 8 - 5, "middle"
            elif d < -1:    # 往回跨层：从下面绕
                yb = bottom + 30 + 18 * back.index(c)
                x1, y1, x2, y2 = ax + W / 2 - 18, ay + H, bx + W / 2 + 18, by + H
                path = f"M{x1:.0f},{y1:.0f} C{x1:.0f},{yb:.0f} {x2:.0f},{yb:.0f} {x2:.0f},{y2:.0f}"
                lx, ly, anchor = (x1 + x2) / 2, (y1 + 6 * yb + y2) / 8 - 5, "middle"
            else:           # 同一层上下两个状态：竖着连，往下的靠右、往上的靠左
                down = by > ay
                x = ax + W / 2 + (16 if down else -16) + off
                y1, y2 = (ay + H, by) if down else (ay, by + H)
                path = f"M{x:.0f},{y1:.0f} L{x:.0f},{y2:.0f}"
                lx, ly, anchor = x + (6 if down else -6), (y1 + y2) / 2 + 4, "start" if down else "end"
            name = sm.actions[c.action]["name"]
            out.append(f'<path class="e e-{cls}" d="{path}" marker-end="url(#ar-{cls})"><title>{esc(c.id)}：{esc(refs_title(c.refs) or STATES[cell_shown(c, results)][1])}</title></path>')
            labels.append(f'<text class="el el-{cls}" x="{lx:.0f}" y="{ly:.0f}" text-anchor="{anchor}">{esc(name)}</text>')
    for s, (x, y) in pos.items():
        sv = sm.states[s]
        name = sv["name"] if len(sv["name"]) <= 18 else sv["name"][:17] + "…"
        tag = "起点" if s == sm.initial else "终态" if sv.get("final") else ""
        out.append(f'<rect class="sn{" sn-init" if s == sm.initial else ""}" x="{x:.0f}" y="{y:.0f}" width="{W}" height="{H}" rx="8"><title>{esc(sv["name"])}</title></rect>')
        if sv.get("final"):
            out.append(f'<rect class="sn-in" x="{x + 3:.0f}" y="{y + 3:.0f}" width="{W - 6}" height="{H - 6}" rx="6"/>')
        out.append(f'<text class="st" x="{x + W / 2:.0f}" y="{y + (H / 2 + (0 if tag else 5)):.0f}" text-anchor="middle">{esc(name)}</text>')
        if tag:
            out.append(f'<text class="sk" x="{x + W / 2:.0f}" y="{y + H / 2 + 14:.0f}" text-anchor="middle">{tag}</text>')
    return "".join(out + labels) + "</svg>"


def render(maps: dict[str, FieldMap], reqs: list[Requirement], run_id: str, results: dict | None,
           smaps: dict[str, StateMap] | None = None) -> str:
    smaps = smaps or {}
    kind = "结果图" if results is not None else "范围图"
    order = RESULT_ORDER if results is not None else SCOPE_ORDER
    titles = [r.title for r in reqs] or [fm.title for fm in maps.values()] or [sm.title for sm in smaps.values()]
    body: list[str] = []
    present: set[str] = set()
    for r in reqs:
        states: list[str] = []
        cards = []
        items = [it for it in r.items if isinstance(it, dict)]
        rank = {k: i for i, k in enumerate(order)}
        rows = []
        for it in items:
            refs = r.refs.get(str(it.get("id")), [])
            st = req_scope_state(it, refs)
            if results is not None:
                st = result_state(refs, results, st) if st != "ask" else "decide"
            states.append(st)
            present.add(st)
            meta = [it.get("ask") or it.get("conflict") if st in ("ask", "decide") and it.get("status") != "要测" else "",
                    f"{it.get('status')}" if it.get("status") != "要测" else "",
                    f"出处：{it.get('from')}", it.get("was") and f"原来：{it.get('was')}"]
            rows.append((rank.get(st, 99), card(st, f"{it.get('id')} {it.get('text', '')}", meta, "", refs_title(refs))))
        cards = [c for _, c in sorted(rows, key=lambda x: x[0])]
        body += [f"<h2>需求：{esc(r.title)}</h2>", counts_html(states, order), f'<div class="grid">{"".join(cards)}</div>']
        um = [u for u in r.unmatched if isinstance(u, dict)]
        if um or r.unjudged:
            uc = [card("ask" if u.get("status") == "待拍板" else "skip", str(u.get("code")), [u.get("note", "")]) for u in um]
            present |= {"ask" if u.get("status") == "待拍板" else "skip" for u in um} | ({"ask"} if r.unjudged else set())
            uc += [card("ask", x, ["还没判断：对上某条需求，或写进 unmatched"]) for x in r.unjudged]
            body += ["<h3>代码改了，需求没提</h3>", f'<div class="grid">{"".join(uc)}</div>']
    for fm in maps.values():
        states = []
        tree = "".join(render_node(n, results, states) for n in fm.roots)
        present |= set(states)
        body += [f"<h2>{esc(fm.title)}</h2>", counts_html(states, order), f'<div class="tree">{tree}</div>']
    for sm in smaps.values():
        states = []
        matrix = state_matrix(sm, results, states)
        present |= set(states)
        body += [f"<h2>{esc(sm.title)} · 状态图</h2>", counts_html(states, order), f'<div class="svgwrap">{state_svg(sm, results)}</div>',
                 "<h3>每个状态下，每个动作能不能做</h3>", f'<div class="mxwrap">{matrix}</div>']
    head =[f"<h1>{esc('、'.join(titles))} · {kind}</h1>",
            f'<div class="sub">run {esc(run_id)} · {dt.datetime.now():%Y-%m-%d %H:%M}</div>', legend(present, order)]
    body = head + body
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{kind} · {esc(run_id)}</title>'
            f"<style>{CSS}</style></head><body>{''.join(body)}</body></html>")


# ---------- 命令 ----------

def load_all(args, probs: Problems) -> tuple[dict[str, FieldMap], list[Requirement], dict[str, StateMap]]:
    req_paths = [Path(x) if Path(x).is_absolute() else (Path.cwd() / x if (Path.cwd() / x).exists() else QA / x)
                 for x in args.req or []]
    targets = list(args.targets)
    pre = [load_yaml(p) for p in req_paths if p.exists()]
    if not targets:
        targets = [str(t) for d in pre if isinstance(d, dict) for t in as_list(d.get("targets"))]
    if not targets and not req_paths:
        targets = sorted({p.parent.name for p in TESTS.glob(f"*/*/{FIELD_MAP}")} | {p.parent.name for p in TESTS.glob(f"*/*/{STATE_MAP}")})
    maps: dict[str, FieldMap] = {}
    smaps: dict[str, StateMap] = {}
    for t in dict.fromkeys(targets):
        fm = load_field_map(t, probs)
        if fm:
            maps[t] = fm
        elif platform_of(t) and not (TESTS / platform_of(t) / t / FIELD_MAP).exists():
            probs.add(t, "提醒", f"{t} 还没有字段地图（tests/{platform_of(t)}/{t}/{FIELD_MAP}）：按 docs/scope.md 列一份")
        sm = load_state_map(t, probs)
        if sm:
            smaps[t] = sm
    reqs = [r for p in req_paths if (r := load_requirement(p.resolve(), maps, probs))]
    link_cases(maps, reqs, probs, targets)
    link_cells(smaps, probs)
    return maps, reqs, smaps


def cmd_check(args) -> int:
    probs = Problems()
    maps, reqs, smaps = load_all(args, probs)
    if not maps and not reqs and not smaps and not probs.items:
        print("没有字段地图也没有需求清单：按 docs/scope.md 先列")
    for r in reqs:
        print(f"需求 {r.key}：{r.title}（{rel(r.path)}）")
        for lv, msg in probs.of(rel(r.path)):
            print(f"  {lv}：{msg}")
        by: dict[str, list[str]] = {}
        for it in r.items:
            if not isinstance(it, dict):
                continue
            st = it.get("status")
            refs = r.refs.get(str(it.get("id")), [])
            if st == "要测":
                by.setdefault("要测，已有用例" if refs else "要测，还没写用例", []).append(str(it.get("id")))
            else:
                by.setdefault(str(st), []).append(f"{it.get('id')} {it.get('ask') or it.get('conflict') or ''}".strip())
        for k in ("问开发", "待拍板", "不可测"):
            for x in by.get(k, []):
                print(f"  要你判断（{k}）：{x}")
        for u in r.unmatched:
            if isinstance(u, dict) and u.get("status") == "待拍板":
                print(f"  要你判断（代码改了、需求没提）：{u.get('code')} {u.get('note', '')}")
        for x in r.unjudged[:20]:
            print(f"  还没判断的改动：{x}")
        if len(r.unjudged) > 20:
            print(f"  …另外 {len(r.unjudged) - 20} 个")
        for k in ("要测，还没写用例", "要测，已有用例"):
            if by.get(k):
                print(f"  {k}：{'、'.join(by[k])}")
        print()
    for t, fm in maps.items():
        print(f"{fm.title}（{rel(fm.path)}）")
        for lv, msg in probs.of(rel(fm.path)):
            print(f"  {lv}：{msg}")
        states: dict[str, list[str]] = {}
        for n in fm.nodes.values():
            if counted(n):  # 只是装子项的父项不单独算，算它下面的
                states.setdefault(scope_state(n), []).append(n.id)
        for nid in states.get("ask", []):
            n = fm.nodes[nid]
            print(f"  要你判断（代码里有、页面上没看到）：{nid} {n.name}")
        if states.get("todo"):
            print(f"  要补用例 {len(states['todo'])} 项：{'、'.join(states['todo'])}")
        total = sum(len(v) for v in states.values())
        print(f"  共 {total} 项（叶子项和自己被测到的父项）：" + "，".join(f"{STATES[k][1]} {len(states.get(k, []))}" for k in SCOPE_ORDER) + "\n")
    for t, sm in smaps.items():
        print(f"{sm.title} · 状态图（{rel(sm.path)}）")
        for lv, msg in probs.of(rel(sm.path)):
            print(f"  {lv}：{msg}")
        by: dict[str, list[Cell]] = {}
        for c in sm.cells.values():
            by.setdefault(cell_state(c), []).append(c)
        for c in by.get("ask", []):
            what = c.ask or "这个状态下做这个动作会怎样？状态图里没写"
            print(f"  要你判断：{c.id}（{sm.states[c.state]['name']} 时 {sm.actions[c.action]['name']}）{what}")
        if by.get("todo"):
            print(f"  要补用例 {len(by['todo'])} 格：{'、'.join(c.id for c in by['todo'])}")
        total = sum(len(v) for k, v in by.items() if k != "na")
        print(f"  共 {total} 格（另有 {len(by.get('na', []))} 格没有这种组合，不算）：" + "，".join(f"{STATES[k][1]} {len(by.get(k, []))}" for k in SCOPE_ORDER) + "\n")
    for where in sorted(set(probs.items) - {rel(r.path) for r in reqs} - {rel(fm.path) for fm in maps.values()} - {rel(sm.path) for sm in smaps.values()}):
        print(where)
        for lv, msg in probs.of(where):
            print(f"  {lv}：{msg}")
    n = probs.errors()
    print(f"错误 {n}" + ("：改完再画范围图" if n else ""))
    return 1 if n else 0


def cmd_draw(args) -> int:
    probs = Problems()
    maps, reqs, smaps = load_all(args, probs)
    if probs.errors():
        print(f"有 {probs.errors()} 个错误，先跑 scope.py check 改完再画")
        return 1
    if not maps and not reqs and not smaps:
        print("没有字段地图也没有需求清单：按 docs/scope.md 先列")
        return 1
    runs = QA / str(CFG.get("runs_dir") or "runs")
    run_dir = runs / args.run
    if not run_dir.exists():
        if args.result:
            print(f"{run_dir} 不存在")
            return 1
        run_dir.mkdir(parents=True)
    results = step_results(run_dir) if args.result else None
    out = run_dir / ("结果图.html" if args.result else "范围图.html")
    out.write_text(render(maps, reqs, args.run, results, smaps), encoding="utf-8")
    print(out)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="检查字段地图和需求清单，列出要人判断的、还没有用例的")
    p.add_argument("targets", nargs="*", help="功能（config.yaml 的 target）")
    p.add_argument("--req", action="append", help="需求清单 tests/需求/<名字>.yaml，可写多次")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("draw", help="画范围图；--result 画结果图")
    p.add_argument("targets", nargs="*")
    p.add_argument("--req", action="append")
    p.add_argument("--run", required=True, help="运行编号，图放在 runs/<id>/ 下")
    p.add_argument("--result", action="store_true", help="按这次 run.json 的结果画结果图")
    p.set_defaults(func=cmd_draw)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
