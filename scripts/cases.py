#!/usr/bin/env python3
"""用例检查：写入前的质量门、功能地图覆盖、按代码改动挑用例。不调模型，只看文件。

  python3 ~/.claude/skills/qa-agent/scripts/cases.py lint [用例或目录 ...] [--from 需求文件 ...] [--run runs/<id>] [--base HEAD]
  python3 ~/.claude/skills/qa-agent/scripts/cases.py coverage [功能 ...]
  python3 ~/.claude/skills/qa-agent/scripts/cases.py scope --diff <仓库>=origin/main..origin/develop [--changed 仓库:路径 ...]

在项目目录里跑（往上找 .qa-agent/）。lint 有错误时退出码为 1。规则说明见引擎的 docs/tests.md「写入前检查」。
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

QA = qa_common.project()
TESTS = QA / "tests"
CHECKLISTS = TESTS / "checklists"
REPLAYS = QA / "replays"
MEMORY = QA / "knowledge" / "memory"
PROPOSED: set[str] = set()  # lint --run 给的那次运行里提了、还没建的知识记录（bug 记录可以先用）
MAP_NAME = "功能地图.md"
FIELD_MAP = "字段地图.yaml"   # 页面上有什么，见 docs/scope.md；不是用例
STATE_MAP = "状态图.yaml"     # 有状态的对象：每个状态下每个动作能不能做，见 docs/scope.md；不是用例
REQ_DIR = TESTS / "需求"       # 需求清单，见 docs/scope.md；不是用例

BASIS = ("需求", "通用", "代码", "现状")
STRONG_BASIS = {"需求", "通用"}  # 和代码、现状冲突时，预期按这两种写

# 两条用例太像就拒，只在同一个功能里比。2026-11-30 按现有 15 条校准：不同用例之间文字相似度最高 0.37
# （只有 tax-rates 01 和 07 到 0.52，07 用 distinct_from 说明了区别），录制检查重合最高 0.11。
DUP_TEXT = 0.5    # 步骤文字（字的二元组）相似度
DUP_REC = 0.5     # 录制里的检查项重合度

# ---------- 预期写得能不能判对错 ----------

QUOTE_RE = re.compile(r"「[^」]+」|“[^”]+”|\"[^\"]+\"")
STATE_RE = re.compile(
    r"不变|一致|相同|回到|没有发|不发|没发|不关|没有关闭|关闭|消失|不残留|回填|不可编辑|可编辑|不可点|可点|禁用"
    r"|勾选|为空|没有新增|看不到|仍是|仍然是|只有|被拦下|被拒|第\s*\d+\s*步|开始时|请求体|接口返回|里没有|不再显示|没有出现|不出现")
# 字段名、接口路径才算具体；随便几个英文单词（「弹出成功 toast」）不算
IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|/[A-Za-z_]+(?:/[A-Za-z_]+)+")
VACUOUS = {"正常", "成功", "没有报错", "无报错", "不报错", "没报错", "没问题", "显示正确", "显示正常", "符合预期",
           "和预期一致", "与预期一致", "按预期", "生效", "页面加载", "加载完成", "页面打开", "打开成功", "一切正常",
           "能用", "可以用", "正确", "没有异常", "无异常"}
VACUOUS_SUBJECT = re.compile(r"^(页面|功能|弹窗|操作|保存|数据|界面|结果|列表|系统|提交)?(都|均|也|已|会|应该|应|能)?")
# 动词后面直接跟界面目标（「…」或数字）才算操作：「点「Update」被拦下」「填 150」；
# 「填的内容还在」「按名称排序」「选择框显示…」「刷新页面后仍是…」这类描述不算
ACTION_START = re.compile(
    r"^(然后|再|并且|并|且|接着)?\s*(?:(点击?|再点|双击|按下?|填入?|填成|输入|选择?|勾选|取消勾选|切换到?|打开|关闭"
    r"|上传|拖动?|删掉|删除)\s*(「|“|\"|-?\d)|刷新(页面)?$)")
TYPED_CLAUSE_RE = re.compile(r"填|输入|改成|改为|设为|设成|写成|命名为")
CONDITIONAL_START = re.compile(r"^(如果|若|要是|假如|万一)")
# 「提示…」要写出具体文字；不知道文字时至少写出出现在哪个字段旁
PROMPT_RE = re.compile(r"(?<![不没无])提示")
PROMPT_PLACE_RE = re.compile(r"旁|下面|下方|上方|顶部|底部|处|行")
# 「没有发…请求」要说清楚是哪个请求
NO_REQUEST_RE = re.compile(r"(没有?|不)发")
# 必测清单里标了「证据：接口」的项，expect 要写出请求或接口返回
API_EVIDENCE_RE = re.compile(r"请求|接口|返回")
VOLATILE = [
    ("时间戳", re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")),
    ("UUID", re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")),
    # 至少带一个字母：纯数字的长 id（如 18 位的模板 id）是固定数据，不算
    ("长串十六进制 id", re.compile(r"(?<![0-9a-fA-F])(?=[0-9]*[a-fA-F])[0-9a-fA-F]{16,}(?![0-9a-fA-F])")),
]
BOUNDARY_RE = re.compile(r"点|刷新|保存|提交|重新打开|再次打开|回车|Enter|Update|Add|Save")
STEP_REF_RE = re.compile(r"第\s*\d+\s*步")
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?%?")

# ---------- 需求里的值 ----------

STATED_PATTERNS = [
    re.compile(r"[$€£¥]\s?\d[\d,]*(?:\.\d+)?"),
    re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s?%"),
    re.compile(r"(?<![\d.,$€£¥])\d+\.\d+(?![\d.%])"),
    re.compile(r"(?<![\d/])\d+/\d+(?![\d/])"),
    re.compile(r"\d{4}-\d{1,2}-\d{1,2}"),
    re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December"
               r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\b\.? \d{1,2}\b(?:, \d{4})?"),
]
# 需求文件里的标题编号、列表编号不是需求的值
NUMBERING_RE = re.compile(r"^\s*(?:#+\s*)?(?:\d+(?:\.\d+)*[.)、]?\s+)", re.M)


@dataclass
class Finding:
    level: str  # 错误 / 提醒
    where: str
    msg: str


@dataclass
class Report:
    items: dict[str, list[Finding]] = field(default_factory=dict)

    def add(self, file: str, level: str, where: str, msg: str) -> None:
        self.items.setdefault(file, []).append(Finding(level, where, msg))

    def errors(self) -> int:
        return sum(1 for fs in self.items.values() for f in fs if f.level == "错误")

    def warnings(self) -> int:
        return sum(1 for fs in self.items.values() for f in fs if f.level == "提醒")

    def print(self) -> None:
        for file in sorted(self.items):
            print(file)
            for f in sorted(self.items[file], key=lambda f: (f.level != "错误", f.where)):
                where = f" {f.where}" if f.where else ""
                print(f"  {f.level}{where}：{f.msg}")


def show(p: Path) -> str:
    try:
        return str(p.relative_to(QA))
    except ValueError:
        return str(p)


# ---------- 读文件 ----------

@functools.lru_cache(maxsize=None)
def config() -> dict:
    return qa_common.config(QA)


@functools.lru_cache(maxsize=None)
def code_repos() -> dict:
    return qa_common.code_repos(config(), QA)


@functools.lru_cache(maxsize=None)
def checklists() -> tuple[dict[str, str], dict[str, list[str]]]:
    """返回 (编号 → 标题, 清单名 → 编号列表)。"""
    items: dict[str, str] = {}
    groups: dict[str, list[str]] = {}
    for f in sorted(CHECKLISTS.glob("*.md")):
        ids = []
        for m in re.finditer(r"^###\s+(\S+-\d+)\s+(.+)$", f.read_text(encoding="utf-8"), re.M):
            items[m.group(1)] = m.group(2).strip()
            ids.append(m.group(1))
        groups[f.stem] = ids
    return items, groups


@functools.lru_cache(maxsize=None)
def api_items() -> frozenset[str]:
    """必测清单里写了「- 证据：接口」的项。"""
    out = set()
    for f in CHECKLISTS.glob("*.md"):
        cur = None
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^###\s+(\S+-\d+)\s", line)
            if m:
                cur = m.group(1)
            elif cur and re.match(r"^-\s*证据[:：]\s*.*接口", line):
                out.add(cur)
    return frozenset(out)


def bug_key(b) -> str:
    b = str(b).strip()
    return b[:-3] if b.endswith(".md") else b


@dataclass
class Flow:
    id: str
    title: str
    code: list[tuple[str, str]] = field(default_factory=list)
    required: list[str] = field(default_factory=list)
    skip: dict[str, str] = field(default_factory=dict)


@dataclass
class FeatureMap:
    path: Path
    flows: dict[str, Flow]
    problems: list[str]


def split_outside_parens(text: str) -> list[str]:
    """按 ；; 分条，括号里的不分（原因里可以有分号）。"""
    out, buf, depth = [], [], 0
    for ch in text:
        depth += ch in "（("
        depth -= ch in "）)" and depth > 0
        if depth == 0 and ch in "；;":
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf).strip())
    return [x for x in out if x]


def split_list(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"[,，、]", text) if x.strip()]


@functools.lru_cache(maxsize=None)
def feature_map(platform: str, target: str) -> FeatureMap | None:
    path = TESTS / platform / target / MAP_NAME
    if not path.exists():
        return None
    items, groups = checklists()
    flows: dict[str, Flow] = {}
    problems: list[str] = []
    cur: Flow | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^###\s+([A-Z]+-\d+)\s+(.+)$", line)
        if m:
            cur = Flow(m.group(1), m.group(2).strip())
            if cur.id in flows:
                problems.append(f"流程编号 {cur.id} 重复")
            flows[cur.id] = cur
            continue
        if line.startswith("## "):
            cur = None
            continue
        m = re.match(r"^-\s*(代码|必测清单|不测)[:：]\s*(.*)$", line)
        if not (m and cur):
            continue
        key, val = m.group(1), m.group(2)
        if key == "代码":
            if val.strip().strip("`（）()") in ("", "无", "—", "-", "none"):
                continue  # 没有源码的项目写「代码：无」也行
            repos = set((config().get("code") or {}).keys())
            for entry in split_list(val.replace("`", "")):
                repo, _, p = entry.partition(":")
                repo, p = repo.strip(), p.strip().lstrip("/")
                if not p:
                    problems.append(f"{cur.id} 的代码「{entry}」要写成 仓库:路径")
                    continue
                if repos and repo not in repos:
                    problems.append(f"{cur.id} 的代码仓库「{repo}」不在 config.yaml 的 code 里")
                cur.code.append((repo, p))
        elif key == "必测清单":
            for name in split_list(val):
                if name in groups:
                    cur.required.extend(groups[name])
                elif name in items:
                    cur.required.append(name)
                else:
                    problems.append(f"{cur.id} 的必测清单「{name}」在 tests/checklists/ 里找不到")
        else:
            for entry in split_outside_parens(val):
                m2 = re.match(r"^(.*?)[（(](.+)[）)]\s*$", entry)
                ids = re.findall(r"[^\s,，、（）()]+-\d+", m2.group(1) if m2 else entry)
                if not ids:
                    problems.append(f"{cur.id} 的不测「{entry}」里没有必测项编号")
                elif not m2 or not m2.group(2).strip():
                    problems.append(f"{cur.id} 不测的 {'、'.join(ids)} 没写原因，格式是 编号（原因）")
                for item in ids:
                    cur.skip[item] = m2.group(2).strip() if m2 else ""
    for f in flows.values():
        if not f.code and (config().get("code") or {}):  # 项目没配代码仓库（比如测外部网站、手里没源码）时不要求
            problems.append(f"{f.id} 没写代码路径，按改动挑用例时会漏掉它")
        for item in f.skip:
            if item not in f.required:
                problems.append(f"{f.id} 不测的 {item} 不在它的必测清单里")
    return FeatureMap(path, flows, problems)


@dataclass
class Case:
    path: Path
    data: dict

    @property
    def key(self) -> str:
        return f"{self.path.parent.name}/{self.path.stem}"

    @property
    def target(self) -> str:
        return str(self.data.get("target") or "")

    @property
    def platform(self) -> str:
        return str(self.data.get("platform") or "")

    @property
    def steps(self) -> list[dict]:
        s = self.data.get("steps")
        return s if isinstance(s, list) else []

    @property
    def covers(self) -> list[str]:
        return as_list(self.data.get("covers"))

    @property
    def tags(self) -> list[str]:
        return as_list(self.data.get("tags"))


@functools.lru_cache(maxsize=None)
def field_ids(platform: str, target: str) -> frozenset[str] | None:
    """字段地图里所有项的 id；没有字段地图时是 None。"""
    path = TESTS / platform / target / FIELD_MAP
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return frozenset()
    out: set[str] = set()

    def walk(items):
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict):
                if it.get("id"):
                    out.add(str(it["id"]))
                walk(it.get("items"))
    walk(data.get("items") if isinstance(data, dict) else None)
    return frozenset(out)


@functools.lru_cache(maxsize=None)
def cell_kinds(platform: str, target: str) -> dict[str, str] | None:
    """状态图里写了的格子 <状态>.<动作> → to / deny / na / ask；没有状态图时是 None。写法细查在 scope.py check。"""
    path = TESTS / platform / target / STATE_MAP
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}
    if not isinstance(data, dict):
        return {}
    ids = {k: [str(x["id"]) for x in data.get(k) or [] if isinstance(x, dict) and x.get("id")] for k in ("states", "actions")}
    out: dict[str, str] = {}
    for it in data.get("cells") or []:
        if not isinstance(it, dict):
            continue
        kind = next((k for k in ("to", "deny", "na", "ask") if it.get(k) not in (None, "")), None)
        for s in (ids["states"] if it.get("state") == "*" else as_list(it.get("state"))):
            for a in (ids["actions"] if it.get("action") == "*" else as_list(it.get("action"))):
                if kind:
                    out.setdefault(f"{s}.{a}", kind)
    return out


@functools.lru_cache(maxsize=None)
def req_status() -> dict[str, str]:
    """需求清单（tests/需求/）里每条的编号 → status。"""
    out: dict[str, str] = {}
    for p in sorted(REQ_DIR.glob("*.y*ml")) if REQ_DIR.exists() else []:
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        for it in (data.get("items") or []) if isinstance(data, dict) else []:
            if isinstance(it, dict) and it.get("id"):
                out[str(it["id"])] = str(it.get("status") or "")
    return out


# scripts/data.py 能造和删的数据类型，以及造每类要的参数：项目 config.yaml 的 data.kinds（和 data.adapter 对得上）
def data_kinds() -> dict:
    return qa_common.data_conf(config())["kinds"]


DATA_REF = re.compile(r"\{\{\s*([A-Za-z_]\w*)\.(id|name)\s*\}\}")


def lint_data(rep, file: str, d: dict, steps: list) -> None:
    """setup 造的、teardown 清的：类型要是 data.py 能处理的，引用要对得上。删不掉的类型在这里就报出来。"""
    all_kinds = data_kinds()
    kinds = "、".join(all_kinds) or "（项目没配 data.kinds）"
    names: set[str] = set()
    setup = d.get("setup")
    if setup is not None and not isinstance(setup, list):
        rep.add(file, "错误", "", "setup 要写成列表：每条「- make: <类型>」")
        setup = []
    for j, s in enumerate(setup or [], 1):
        where = f"setup 第 {j} 条"
        if not isinstance(s, dict) or s.get("make") not in all_kinds:
            rep.add(file, "错误", "", f"{where}：make 要是 data.py 能造的类型（{kinds}）；别的类型先在项目的造数接口（config.yaml 的 data.adapter）补上，并加进 data.kinds")
            continue
        w = s.get("with") or {}
        if not isinstance(w, dict):
            rep.add(file, "错误", "", f"{where}：with 要写成 {{参数: 值}}")
            w = {}
        need = [k for k in (all_kinds[s["make"]] or []) if k not in w and not (k.endswith("s") and k[:-1] in w)]  # 复数参数也认单数写法
        if need:
            rep.add(file, "错误", "", f"{where}：造 {s['make']} 要在 with 里写 {'、'.join(need)}")
        alias = s.get("as")
        if alias is not None:
            if not re.fullmatch(r"[A-Za-z_]\w*", str(alias)):
                rep.add(file, "错误", "", f"{where}：as 只能用字母、数字、下划线（步骤里写 {{{{{alias}.name}}}} 引用）")
            elif alias in names:
                rep.add(file, "错误", "", f"{where}：as「{alias}」重复了")
            names.add(str(alias))
    teardown = d.get("teardown")
    if teardown is not None:
        if not isinstance(teardown, list):
            rep.add(file, "错误", "", f"teardown 要写成类型列表，如 [order, customer]（能清理的：{kinds}）")
        else:
            for k in teardown:
                if k not in all_kinds:
                    rep.add(file, "错误", "", f"teardown 里的 {k}：data.py 删不掉这类数据。先在项目的造数接口（data.adapter）补上删除办法（网页删不掉的先查 App 有没有接口），或者改用例不造它")
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            continue
        missing = {m.group(1) for m in DATA_REF.finditer(f"{text_of(step.get('do'))} {text_of(step.get('expect'))}")} - names
        for name in sorted(missing):
            rep.add(file, "错误", f"s{i}", f"引用了 {{{{{name}.…}}}}，但 setup 里没有 as: {name}")


def lint_mock(rep, file: str, d: dict, case_dir: Path) -> None:
    """mock：只测前端时换成假数据的接口。规则都由 scripts/mock.py rules_of 生成，执行路线按平台分开：
    Web 用例 → executors/web/mock.mjs（浏览器里拦截）；App 用例 → scripts/proxy.py（mitmproxy 代理，AI 执行和回放都生效）。"""
    mocks = d.get("mock")
    if mocks is None:
        return
    if not isinstance(mocks, list) or not mocks:
        rep.add(file, "错误", "", "mock 要写成列表：每条「- url: <接口地址片段>」加 file 或 body")
        return
    names: set[str] = set()
    for j, m in enumerate(mocks, 1):
        where = f"mock 第 {j} 条"
        if not isinstance(m, dict):
            rep.add(file, "错误", "", f"{where} 要写成 {{url, file 或 body, patch}}")
            continue
        fixture = {}
        if m.get("file"):
            f = case_dir / m["file"] if not Path(m["file"]).is_absolute() else Path(m["file"])
            if not f.exists():
                rep.add(file, "错误", "", f"{where}：假数据文件 {m['file']} 不存在（用 scripts/mock.py save 从真实运行的证据里存）")
                continue
            try:
                fixture = json.loads(f.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                rep.add(file, "错误", "", f"{where}：{m['file']} 不是 JSON")
                continue
        elif "body" not in m:
            rep.add(file, "错误", "", f"{where}：要写 file（假数据文件）或 body")
        url = m.get("url") or fixture.get("url")
        if not url:
            rep.add(file, "错误", "", f"{where}：没写 url（接口地址里包含的一段）")
        elif fixture.get("url") and m.get("url") and m["url"] not in fixture["url"]:
            rep.add(file, "提醒", "", f"{where}：url {m['url']} 和假数据录的接口 {fixture['url']} 对不上")
        if m.get("patch") is not None and not isinstance(m.get("patch"), dict):
            rep.add(file, "错误", "", f"{where}：patch 要写成 {{字段路径: 值}}，如 {{data.count: 0}}")
        if not fixture and "body" in m:
            rep.add(file, "提醒", "", f"{where}：假数据是手写的 body，和真实接口对不对得上 mock.py check 查不了；能录就用 mock.py save 录")
        name = str(m.get("name") or f"mock{j}")
        if name in names:
            rep.add(file, "错误", "", f"{where}：name「{name}」重复了")
        names.add(name)


def as_list(v) -> list:
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def text_of(v) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        return "；".join(str(x) for x in v)
    return str(v)


def not_a_case(p: Path) -> bool:
    p = p.resolve()
    return CHECKLISTS in p.parents or REQ_DIR in p.parents or p.name in (FIELD_MAP, STATE_MAP)


def all_case_files() -> list[Path]:
    return sorted(p for p in TESTS.rglob("*.yaml") if not not_a_case(p))


def yaml_hint(e: yaml.YAMLError) -> str:
    """YAML 解析错误换成人话；最常见的是值里有「: 」（如 Unit: Each）没加引号。"""
    mark = getattr(e, "problem_mark", None)
    where = f"第 {mark.line + 1} 行" if mark else ""
    problem = str(getattr(e, "problem", "") or "")
    if "mapping values are not allowed" in problem:
        return f"YAML 解析失败（{where}）：这一行的值里有「: 」（冒号加空格，如 Unit: Each），整个值用单引号括起来：expect: '…'（值里本来有单引号的写成两个 ''）"
    return f"YAML 解析失败（{where}）：{problem or e}"


def load_case(path: Path) -> tuple[Case | None, str | None]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        return None, yaml_hint(e)
    if not isinstance(data, dict):
        return None, "文件内容不是一条用例"
    return Case(path, data), None


@functools.lru_cache(maxsize=None)
def recordings() -> dict[str, Path]:
    """用例相对路径（tests/...）→ 录制文件。"""
    out = {}
    for p in sorted(REPLAYS.rglob("*.json")):
        if qa_common.is_sidecar(p):
            continue
        try:
            case = json.loads(p.read_text(encoding="utf-8")).get("case")
        except (json.JSONDecodeError, AttributeError):
            continue
        if case:
            out[case] = p
    return out


def case_rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(QA))
    except ValueError:
        return str(path)


# ---------- git ----------

@functools.lru_cache(maxsize=None)
def repo_top() -> Path | None:
    r = subprocess.run(["git", "-C", str(QA), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def base_text(path: Path, base: str) -> str | None:
    """文件在 base 版本里的内容；不在 git 仓库里、或 base 里没有这个文件时返回 None。"""
    top = repo_top()
    if top is None:
        return None
    try:
        rel = path.resolve().relative_to(top)
    except ValueError:
        return None
    r = subprocess.run(["git", "-C", str(top), "show", f"{base}:{rel}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def base_renamed_from(path: Path, base: str, similar) -> tuple[str, str] | None:
    """新文件在 base 里不存在时，找同目录下 base 里有、现在已删掉、内容又很像的文件，当作改名。
    similar(old_text) 返回 0–1 的相似度。返回 (旧文件名, 旧内容)。"""
    top = repo_top()
    if top is None:
        return None
    try:
        rel_dir = path.resolve().parent.relative_to(top)
    except ValueError:
        return None
    r = subprocess.run(["git", "-C", str(top), "ls-tree", "--name-only", f"{base}:{rel_dir}"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None
    best = None
    for name in r.stdout.split("\n"):
        if not name or Path(name).suffix != path.suffix or (path.parent / name).exists():
            continue
        old = base_text(path.parent / name, base)
        if old is None:
            continue
        s = similar(old)
        if s >= DUP_TEXT and (best is None or s > best[0]):
            best = (s, name, old)
    return (best[1], best[2]) if best else None


def base_ok(base: str) -> bool:
    top = repo_top()
    if top is None:
        return False
    r = subprocess.run(["git", "-C", str(top), "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"],
                       capture_output=True, text=True)
    return r.returncode == 0




# ---------- 单条用例的检查 ----------

def split_clauses(text: str) -> list[str]:
    """按 ；;。，, 切句，引号里的不切。"""
    out, buf, depth, ascii_q = [], [], 0, False
    for ch in text:
        if ch in "「“":
            depth += 1
        elif ch in "」”" and depth:
            depth -= 1
        elif ch == '"' and depth == 0:
            ascii_q = not ascii_q  # 「」里的半角引号（如 12" pipe 的英寸）不算引号
        if depth == 0 and not ascii_q and ch in "；;。，,":
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf).strip())
    return [c for c in out if c]


def literals(text: str) -> set[str]:
    text = STEP_REF_RE.sub("", text)
    found = {m.group(0)[1:-1].strip() for m in QUOTE_RE.finditer(text)}
    bare = QUOTE_RE.sub(" ", text)
    found |= {m.group(0) for m in NUMBER_RE.finditer(bare)}
    return {x for x in found if x}


def typed_literals(do: str) -> set[str]:
    """do 里填进去的值：只看含「填、输入、改成」的分句，打开、点击的目标不算。"""
    out: set[str] = set()
    for c in split_clauses(do):
        if TYPED_CLAUSE_RE.search(c):
            out |= literals(c)
    return out


def is_concrete(expect: str) -> bool:
    return bool(QUOTE_RE.search(expect) or re.search(r"\d", expect) or STATE_RE.search(expect)
                or IDENT_RE.search(expect))


def vacuous(clause: str) -> str | None:
    c = re.sub(r"[。！!？?…\s了]+$", "", clause.strip())
    c = VACUOUS_SUBJECT.sub("", c, count=1)
    return c if c in VACUOUS else None


DEVICES = ("ios", "android", "macos", "windows")


def check_case(case: Case, rep: Report, base: str | None, untracked: list[str]) -> None:
    file = show(case.path)
    d = case.data
    items, _ = checklists()
    targets = config().get("targets") or {}

    for k in ("name", "platform", "target", "role", "steps"):
        if not d.get(k):
            rep.add(file, "错误", "", f"缺少 {k}")
    if d.get("steps") and not isinstance(d.get("steps"), list):
        rep.add(file, "错误", "", "steps 要写成列表：每一步以「- do:」开头")
    if case.target and case.target not in targets:
        rep.add(file, "错误", "", f"target「{case.target}」不在 config.yaml 的 targets 里")
    elif case.target and (targets[case.target] or {}).get("platform") not in (None, case.platform):
        rep.add(file, "提醒", "", f"platform 和 config.yaml 里 {case.target} 的不一致")
    if case.path.parent.name != case.target:
        rep.add(file, "提醒", "", f"文件放在 {case.path.parent.name}/ 下，但 target 是 {case.target}")
    if case.platform == "app":
        dev = d.get("device") or (targets.get(case.target) or {}).get("device")
        execs = config().get("executors") or {}
        if dev not in DEVICES:
            rep.add(file, "错误", "", f"App 用例要写 device（{' | '.join(DEVICES)}）")
        elif not (execs.get(f"app_{dev}") or execs.get("app")):
            rep.add(file, "错误", "", f"config.yaml 的 executors 里没有 app_{dev} 或 app：不知道用哪个执行工具")
        elif (execs.get(f"app_{dev}") or execs.get("app")) == "agent-device" and dev not in (config().get("agent_device") or {}):
            rep.add(file, "错误", "", f"用 agent-device，但 config.yaml 的 agent_device 里没有 {dev}（device、app）")
        elif (execs.get(f"app_{dev}") or execs.get("app")) != "agent-device":   # 项目自己的执行工具
            name = execs.get(f"app_{dev}") or execs.get("app")
            ex = qa_common.project_executor(QA, name)
            if ex is None:
                rep.add(file, "错误", "", f"executors 里写的 {name} 找不到：引擎没有这个执行工具，项目里也没有 executors/{name}/executor.py")
            elif hasattr(ex, "lint_case"):
                for lv, sid, msg in ex.lint_case(d, config()) or []:
                    rep.add(file, lv, sid or "", msg)
        if d.get("mock") is not None:
            if (execs.get(f"app_{dev}") or execs.get("app")) != "agent-device":
                rep.add(file, "错误", "", "App 用例的 mock 只有 agent-device 这条执行路线支持（走 mitmproxy 代理）")
            elif not (((config().get("agent_device") or {}).get("proxy") or {}).get("hosts")):
                rep.add(file, "错误", "", "App 用例的 mock 走 mitmproxy 代理：config.yaml 的 agent_device.proxy.hosts 写上被测接口和网页的域名")

    if case.platform == "api":
        execs = config().get("executors") or {}
        if execs.get("api") != "http":
            rep.add(file, "错误", "", "接口用例要在 config.yaml 的 executors 里写 api: http（执行器见引擎 executors/http/README.md）")
        if d.get("mock") is not None:
            rep.add(file, "错误", "", "接口用例不用 mock：假数据只用来测前端，接口用例测的就是真接口")
        if d.get("setup"):
            rep.add(file, "提醒", "", "接口用例的前置数据直接在 .hurl 里用接口建、用 [Captures] 取 id；setup 只给 Web / App 用例用")

    fmap = feature_map(case.platform, case.target) if case.target else None
    covered_required: set[str] = set()
    if not case.covers:
        rep.add(file, "错误", "", "没写 covers：这条用例测的是功能地图里的哪个流程")
    elif fmap is None:
        rep.add(file, "错误", "", f"没有功能地图 tests/{case.platform}/{case.target}/{MAP_NAME}")
    else:
        for fid in case.covers:
            if fid not in fmap.flows:
                rep.add(file, "错误", "", f"covers 里的 {fid} 不在功能地图里")
            else:
                covered_required |= set(fmap.flows[fid].required)

    bugs = as_list(d.get("bug"))
    if "known-bug" in case.tags and not bugs:
        rep.add(file, "错误", "", "带 known-bug 标签要写 bug：指向 knowledge/memory 下的 bug 记录")
    if bugs and "known-bug" not in case.tags:
        rep.add(file, "错误", "", "写了 bug 但没带 known-bug 标签")
    for b in bugs:
        if (MEMORY / f"{bug_key(b)}.md").exists():
            continue
        if bug_key(b) in PROPOSED:  # 这次运行刚发现的：记录在 run.json 的 knowledge.proposals 里，收尾 knowledge.py apply 才建
            rep.add(file, "提醒", "", f"bug 记录 {b} 还没建：本次运行的 run.json 里提了，收尾跑 knowledge.py apply 时会建")
        else:
            rep.add(file, "错误", "", f"bug 记录 {b} 不存在（这次运行刚发现的：先记进 run.json 的 knowledge.proposals，lint 加 --run <运行编号>）")
    case_bugs = {bug_key(b) for b in bugs}
    step_bugs: set[str] = set()
    for i, step in enumerate(case.steps, 1):
        if isinstance(step, dict) and step.get("bug"):
            if not step.get("expect"):
                rep.add(file, "错误", f"s{i}", "没有 expect 的步骤不会失败，bug 要写在核对已知问题的那一步")
            for b in as_list(step.get("bug")):
                step_bugs.add(bug_key(b))
                if bug_key(b) not in case_bugs:
                    rep.add(file, "错误", f"s{i}", f"这一步的 bug {b} 不在用例顶层的 bug 列表里")
    for b in sorted(case_bugs - step_bugs):
        rep.add(file, "错误", "", f"bug 记录 {b} 没对应到步骤：在会因为它失败的那一步写 bug: {b}.md")

    distinct = d.get("distinct_from") or {}
    if not isinstance(distinct, dict) or any(not str(v).strip() for v in distinct.values()):
        rep.add(file, "错误", "", "distinct_from 要写成 {用例文件名: 和它的区别}")
    else:
        dirs = {case.path.parent, TESTS / case.platform / case.target}
        for k in distinct:
            if not any((d_ / f"{distinct_key(k)}{ext}").exists() for d_ in dirs for ext in (".yaml", ".yml")):
                rep.add(file, "错误", "", f"distinct_from 里的 {k} 在 tests/{case.platform}/{case.target}/ 下找不到")

    lint_data(rep, file, d, case.steps)
    lint_mock(rep, file, d, case.path.parent)

    typed: set[str] = set()  # 上一次保存、刷新之后填进去的值
    n_expect = 0
    for i, step in enumerate(case.steps, 1):
        sid = f"s{i}"
        if not isinstance(step, dict) or not step.get("do"):
            rep.add(file, "错误", sid, "每一步都要有 do")
            continue
        do = text_of(step.get("do"))
        expect = text_of(step.get("expect"))
        basis = [str(b) for b in as_list(step.get("basis"))]
        for c in as_list(step.get("checklist")):
            if c in api_items() and step.get("expect") and not (
                    API_EVIDENCE_RE.search(text_of(step.get("expect"))) or IDENT_RE.search(text_of(step.get("expect")))):
                rep.add(file, "错误", sid, f"{c} 要看接口：expect 里写出请求体或接口返回的哪个字段")
            if c not in items:
                rep.add(file, "错误", sid, f"checklist 里的 {c} 在 tests/checklists/ 里找不到")
            elif covered_required and c not in covered_required:
                rep.add(file, "提醒", sid, f"{c} 不在 covers 那几个流程的必测清单里")
        refs = as_list(step.get("items"))
        if refs:
            ids = field_ids(case.platform, case.target)
            if ids is None:
                rep.add(file, "错误", sid, f"写了 items，但没有字段地图 tests/{case.platform}/{case.target}/{FIELD_MAP}")
            else:
                for fid in refs:
                    if str(fid) not in ids:
                        rep.add(file, "错误", sid, f"items 里的 {fid} 不在字段地图里")
        cells = as_list(step.get("cells"))
        if cells:
            kinds = cell_kinds(case.platform, case.target)
            if kinds is None:
                rep.add(file, "错误", sid, f"写了 cells，但没有状态图 tests/{case.platform}/{case.target}/{STATE_MAP}")
            else:
                for cid in cells:
                    k = kinds.get(str(cid))
                    if k is None:
                        rep.add(file, "错误", sid, f"cells 里的 {cid} 状态图里没写这一格（写成 <状态 id>.<动作 id>；先在状态图里定下是 to 还是 deny）")
                    elif k in ("na", "ask"):
                        rep.add(file, "错误", sid, f"cells 里的 {cid} 在状态图里是 {k}（{'没有这种组合' if k == 'na' else '还没定'}）：先把那一格改成 to 或 deny，再按它写预期")
        for rid in as_list(step.get("req")):
            st = req_status().get(str(rid))
            if st is None:
                rep.add(file, "错误", sid, f"req 里的 {rid} 不在任何需求清单（tests/需求/）里")
            elif st != "要测":
                rep.add(file, "提醒", sid, f"{rid} 的状态是「{st}」，还不能按它写预期")
        if step.get("req") and "需求" not in basis:
            rep.add(file, "错误", sid, "写了 req（验证哪条需求），basis 要有 需求")
        if (refs or step.get("req") or cells) and not expect:
            rep.add(file, "错误", sid, "写了 items / req / cells 却没有 expect：测到某项要有能核对的结果")
        boundary = bool(BOUNDARY_RE.search(do))
        if not expect:
            if step.get("basis") or step.get("conflict"):
                rep.add(file, "错误", sid, "没有 expect 却写了 basis / conflict")
            typed = set() if boundary else typed | typed_literals(do)
            continue
        n_expect += 1
        if not basis:
            rep.add(file, "错误", sid, "expect 没写依据 basis（需求 / 通用 / 代码 / 现状）")
        bad = [b for b in basis if b not in BASIS]
        if bad:
            rep.add(file, "错误", sid, f"basis 只能是 需求 / 通用 / 代码 / 现状，不认识：{'、'.join(bad)}")
        if step.get("conflict") and not STRONG_BASIS & set(basis):
            rep.add(file, "错误", sid, "写了 conflict（代码或现状和预期不一致），basis 要有 需求 或 通用")

        clauses = split_clauses(expect)
        for c in clauses:
            if CONDITIONAL_START.match(c):
                rep.add(file, "错误", sid, f"expect 里有条件分支「{c}」：一步只能有一个结论，拆开或删掉分支")
            elif ACTION_START.match(c):
                rep.add(file, "错误", sid, f"expect 里又做了操作「{c}」：把操作挪到下一步的 do")
            if PROMPT_RE.search(c) and not QUOTE_RE.search(c) and not PROMPT_PLACE_RE.search(c):
                rep.add(file, "错误", sid, f"「{c}」没写提示的具体文字：写出「…」，不知道文字时写出出现在哪个字段旁")
            if NO_REQUEST_RE.search(c) and not (IDENT_RE.search(c) or QUOTE_RE.search(c)):
                rep.add(file, "错误", sid, f"「{c}」没说是哪个请求：写出接口名，如 add_update")
            elif (v := vacuous(c)) is not None:
                rep.add(file, "提醒", sid, f"「{c}」判不了对错，写清楚看到什么")
        if not is_concrete(expect):
            rep.add(file, "错误", sid, "expect 判不了对错：写出要看到的文字、数字、请求，或某个元素的状态")
        for label, rx in VOLATILE:
            m = rx.search(expect)
            if m:
                rep.add(file, "错误", sid, f"expect 写死了每次都会变的{label}「{m.group(0)}」：改成引用前面记下的值或快照")
        lits = literals(expect)
        if lits and lits <= (typed | typed_literals(do)) and not boundary:
            rep.add(file, "提醒", sid, "expect 只是复述刚输入的值，中间没有保存、刷新或重新打开，证明不了什么")
        typed = set() if boundary else typed | typed_literals(do)

    if case.steps and n_expect == 0:
        rep.add(file, "错误", "", "整条用例没有一个 expect：只记录了做什么，没说什么算对")

    if base:
        old = base_text(case.path, base)
        renamed = None
        if old is None:
            mine = bigrams(case_text(case))
            def sim(text: str) -> float:
                try:
                    data = yaml.safe_load(text)
                except yaml.YAMLError:
                    return 0.0
                return jaccard(mine, bigrams(case_text(Case(case.path, data)))) if isinstance(data, dict) else 0.0
            found = base_renamed_from(case.path, base, sim)
            if found:
                renamed, old = found
        if old is None:
            untracked.append(file)
        else:
            check_case_weakening(case, old, rep, file, renamed)


def distinct_key(k) -> str:
    k = str(k).strip()
    for ext in (".yaml", ".yml"):
        if k.endswith(ext):
            return k[: -len(ext)]
    return k


def step_expects(steps: list) -> dict[str, set[str]]:
    """expect 原文 → 依据。"""
    out: dict[str, set[str]] = {}
    for s in steps:
        if isinstance(s, dict) and s.get("expect"):
            out.setdefault(text_of(s.get("expect")), set()).update(str(b) for b in as_list(s.get("basis")))
    return out


def check_case_weakening(case: Case, old_text: str, rep: Report, file: str, renamed: str | None = None) -> None:
    try:
        old = yaml.safe_load(old_text) or {}
    except yaml.YAMLError:
        return
    if not isinstance(old, dict):
        return
    old_steps = old.get("steps") if isinstance(old.get("steps"), list) else []
    old_exp, new_exp = step_expects(old_steps), step_expects(case.steps)
    n_old = sum(1 for s in old_steps if isinstance(s, dict) and s.get("expect"))
    n_new = sum(1 for s in case.steps if isinstance(s, dict) and s.get("expect"))
    weak = []
    gone = [e for e in old_exp if e not in new_exp]
    if n_new < n_old:
        weak.append(f"少了 {n_old - n_new} 条预期" + (f"（原来的：{'｜'.join(gone)}）" if gone else ""))
    elif gone:
        rep.add(file, "提醒", "", f"改了 {len(gone)} 条预期，确认没有放宽：原来的是「{'｜'.join(gone)}」")
    if "known-bug" in case.tags and "known-bug" not in as_list(old.get("tags")):
        weak.append("加了 known-bug 标签（失败不再算新问题）")
    lowered = [e for e, b in old_exp.items() if e in new_exp and (b - {"现状"}) and not (new_exp[e] - {"现状"})]
    if lowered:
        weak.append("这些预期的依据降成了「现状」：" + "｜".join(lowered))
    if weak and renamed:
        weak[0] = f"（和 {renamed} 比，看起来是改名）" + weak[0]
    report_weakening(rep, file, weak, case.data.get("weaken_note"), old.get("weaken_note"))


def report_weakening(rep: Report, file: str, weak: list[str], note, old_note) -> None:
    if not weak:
        return
    if not note or note == old_note:
        rep.add(file, "错误", "", "比上次提交改弱了：" + "；".join(weak)
                + "。先把这些改动和原因给用户看，用户同意后在 weaken_note 里写明原因和谁同意的")
    else:
        rep.add(file, "提醒", "", "改弱了（已写原因：" + str(note) + "）：" + "；".join(weak))


# ---------- 录制 ----------

def rec_checks(rec: dict) -> list[dict]:
    return [c for s in rec.get("steps") or [] if isinstance(s, dict)
            for c in (s.get("checks") or []) if isinstance(c, dict)]


def rec_signature(rec: dict) -> set[str]:
    sig = set()
    for c in rec_checks(rec):
        for k, v in c.items():
            if not isinstance(v, (dict, str)):
                continue
            if isinstance(v, str) and k not in ("visible", "gone"):
                continue
            if k in ("visible", "gone"):
                sig.add(f"{k}:{v if isinstance(v, str) else v.get('text')}")
            elif k == "row":
                sig.add(f"row:{v.get('label')}={v.get('value') or v.get('value_snapshot')}")
            elif k in ("request", "no_request", "api"):
                sig.add(f"{k}:{v.get('url') or v.get('snapshot')}:{v.get('path')}:"
                        + json.dumps(v.get("equals", v.get("equals_snapshot")), sort_keys=True, ensure_ascii=False))
            elif k in ("value", "checked"):
                sig.add(f"{k}:{json.dumps(v.get('target'), sort_keys=True, ensure_ascii=False)}")
    return sig


def is_recording(data) -> bool:
    return isinstance(data, dict) and isinstance(data.get("steps"), list) and "case" in data


def check_kinds(rec: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in rec_checks(rec):
        if isinstance(c, dict):
            for k in c:
                out[k] = out.get(k, 0) + 1
    return out


def check_recording(path: Path, rep: Report, base: str | None, untracked: list[str]) -> None:
    file = show(path)
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        rep.add(file, "错误", "", f"JSON 解析失败：{e}")
        return
    if not is_recording(rec):
        rep.add(file, "错误", "", "不是录制：录制是带 case 和 steps 的 JSON 对象，格式见引擎的 docs/replays.md")
        return
    case = rec.get("case")
    if not case or not (QA / case).exists():
        rep.add(file, "错误", "", f"对应的用例 {case} 不存在")
    if rec.get("pending") and rec.get("driver") != "playwright":
        rep.add(file, "错误", "", "pending（待拍板的步骤）目前只有网页的 Playwright 录制（.spec.mjs）支持")
    if rec.get("driver") and rec["driver"] not in qa_common.BUILTIN_DRIVERS:
        check_project_recording(path, rec, rep, base, untracked)
        return
    if rec.get("driver") == "agent-device":
        check_device_recording(path, rec, rep, base, untracked)
        return
    if rec.get("driver") == "hurl":
        check_hurl_recording(path, rec, rep, base, untracked)
        return
    if rec.get("driver") == "playwright":
        check_playwright_recording(path, rec, rep, base, untracked)
        return
    for s in rec["steps"]:
        for a in (s.get("actions") or []) if isinstance(s, dict) else []:
            if isinstance(a, dict) and "sleep" in a:
                rep.add(file, "错误", s.get("id", ""), "录制里用了 sleep：改成 wait 等一个看得到的条件")
    if not base:
        return
    old_text = base_text(path, base)
    renamed = None
    if old_text is None:
        mine = rec_signature(rec)
        def sim(text: str) -> float:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                return 0.0
            return jaccard(mine, rec_signature(data)) if is_recording(data) else 0.0
        found = base_renamed_from(path, base, sim)
        if found:
            renamed, old_text = found
    if old_text is None:
        untracked.append(file)
        return
    try:
        old = json.loads(old_text)
    except json.JSONDecodeError:
        return
    if not is_recording(old):
        return
    weak = []
    n_old, n_new = len(rec_checks(old)), len(rec_checks(rec))
    if n_new < n_old:
        weak.append(f"少了 {n_old - n_new} 个检查")
    ko, kn = check_kinds(old), check_kinds(rec)
    fewer = [f"{k} {ko[k]}→{kn.get(k, 0)}" for k in ko if kn.get(k, 0) < ko[k]]
    if fewer and n_new >= n_old:
        weak.append("换掉了检查（" + "、".join(fewer) + "）")
    elif not fewer and rec_signature(old) - rec_signature(rec):
        rep.add(file, "提醒", "", f"改了 {len(rec_signature(old) - rec_signature(rec))} 个检查的内容，确认没有放宽")
    for label, needle in (("改成了包含匹配", '"exact": false'), ("改成了包含匹配", '"contains": true'),
                          ("不再要求接口成功", '"any_status": true')):
        o = json.dumps(old, ensure_ascii=False).count(needle)
        n = json.dumps(rec, ensure_ascii=False).count(needle)
        if n > o:
            weak.append(f"{label}（{needle} 多了 {n - o} 处）")
    if rec.get("known_bug") and not old.get("known_bug"):
        weak.append("加了 known_bug（失败不再算新问题）")
    if weak and renamed:
        weak[0] = f"（和 {renamed} 比，看起来是改名）" + weak[0]
    report_weakening(rep, file, weak, rec.get("weaken_note"), old.get("weaken_note"))


def check_project_recording(path: Path, rec: dict, rep: Report, base: str | None, untracked: list[str]) -> None:
    """项目自己的执行工具的录制：通用的（已知 bug 那一步在不在、有没有改弱）这里查，格式细节转交给它的 lint_recording。"""
    file = show(path)
    ex = qa_common.project_executor(QA, rec["driver"])
    if ex is None:
        rep.add(file, "错误", "", f"driver「{rec['driver']}」找不到执行工具：引擎自带 {'、'.join(qa_common.BUILTIN_DRIVERS)}，"
                                  f"项目自己的放 executors/{rec['driver']}/executor.py")
        return
    ids = [s.get("id") for s in rec["steps"] if isinstance(s, dict)]
    kb = rec.get("known_bug")
    if kb and kb.get("step") not in ids:
        rep.add(file, "错误", "", f"known_bug.step {kb.get('step')} 不在 steps 里")
    old_json = base_text(path, base) if base else None
    out = {}
    if hasattr(ex, "lint_recording"):
        out = ex.lint_recording(path, rec, (lambda p: base_text(p, base)) if base and old_json is not None else None) or {}
        for lv, sid, msg in out.get("problems") or []:
            rep.add(file, lv, sid or "", msg)
    if not base:
        return
    if old_json is None:
        untracked.append(file)
        return
    try:
        old = json.loads(old_json)
    except json.JSONDecodeError:
        old = {}
    weak = list(out.get("weak") or [])
    if rec.get("known_bug") and not old.get("known_bug"):
        weak.append("加了 known_bug（失败不再算新问题）")
    report_weakening(rep, file, weak, rec.get("weaken_note"), old.get("weaken_note"))


def check_device_recording(path: Path, rec: dict, rep: Report, base: str | None, untracked: list[str]) -> None:
    """App 录制：JSON 记用例和步骤，操作和检查在同目录的 .ad 里（# qa-step 标出每一步从哪行开始）。"""
    import device
    file = show(path)
    script = path.parent / str(rec.get("script") or "")
    if not rec.get("script") or not script.exists():
        rep.add(file, "错误", "", f"script 指向的 .ad 不存在：{rec.get('script')}")
        return
    text = script.read_text(encoding="utf-8")
    ids = [s.get("id") for s in rec["steps"] if isinstance(s, dict)]
    marked = [sid for _, sid in device.ad_marks(text)]
    for sid in ids:
        if sid not in marked:
            rep.add(file, "错误", sid, f"{script.name} 里没有 `# qa-step {sid}`：回放失败时对不到这一步")
    for sid in marked:
        if sid not in ids:
            rep.add(file, "错误", sid, f"{script.name} 标了 `# qa-step {sid}`，录制的 steps 里没有")
    for n, line in device.ad_lines(text):
        parts = line.split()
        if parts[0] == "wait" and len(parts) == 2 and parts[1].isdigit():
            rep.add(file, "错误", "", f"{script.name} 第 {n} 行只等时间（{line}）：改成 wait 一个看得到的文字或元素")
    if not device.ad_checks(text):
        rep.add(file, "错误", "", f"{script.name} 里没有检查（wait / is / get / find）：回放只会点，判不了对错")
    kb = rec.get("known_bug")
    if kb and kb.get("step") not in ids:
        rep.add(file, "错误", "", f"known_bug.step {kb.get('step')} 不在 steps 里")
    case_path = QA / str(rec["case"]) if rec.get("case") else None
    if case_path and case_path.is_file():
        csteps = [x for x in (yaml.safe_load(case_path.read_text(encoding="utf-8")) or {}).get("steps") or [] if isinstance(x, dict)]
        by_step = device.ad_step_checks(text)
        for i, sid in enumerate(ids):
            if i < len(csteps):
                for gap in device.expect_gaps(csteps[i].get("expect"), by_step.get(sid, [])):
                    rep.add(file, "提醒", sid, gap)
    if not base:
        return
    old_json, old_ad = base_text(path, base), base_text(script, base)
    if old_json is None:
        untracked.append(file)
        return
    weak = []
    if old_ad is not None:
        no, nn = len(device.ad_checks(old_ad)), len(device.ad_checks(text))
        if nn < no:
            weak.append(f"{script.name} 少了 {no - nn} 个检查")
        elif set(device.ad_checks(old_ad)) - set(device.ad_checks(text)):
            rep.add(file, "提醒", "", f"{script.name} 改了检查的内容，确认没有放宽")
    try:
        old = json.loads(old_json)
    except json.JSONDecodeError:
        old = {}
    if rec.get("known_bug") and not old.get("known_bug"):
        weak.append("加了 known_bug（失败不再算新问题）")
    report_weakening(rep, file, weak, rec.get("weaken_note"), old.get("weaken_note"))


def check_playwright_recording(path: Path, rec: dict, rep: Report, base: str | None, untracked: list[str]) -> None:
    """网页录制（Playwright）：JSON 记用例和步骤，操作和检查在同目录的 .spec.mjs 里（每一步一个 step("sN", …)）。"""
    import re as _re
    import web
    file = show(path)
    script = path.parent / str(rec.get("script") or "")
    if not rec.get("script") or not script.exists():
        rep.add(file, "错误", "", f"script 指向的 .spec.mjs 不存在：{rec.get('script')}")
        return
    text = script.read_text(encoding="utf-8")
    if not _re.search(r"export\s+default\s+async", text):
        rep.add(file, "错误", "", f"{script.name} 要 export default async ({{ page, step, expect, … }}) => {{ … }}")
    ids = [s.get("id") for s in rec["steps"] if isinstance(s, dict)]
    blocks = web.spec_steps(text)
    case_path = QA / str(rec["case"]) if rec.get("case") else None
    csteps = [x for x in (yaml.safe_load(case_path.read_text(encoding="utf-8")) or {}).get("steps") or [] if isinstance(x, dict)] \
        if case_path and case_path.is_file() else []
    for i, sid in enumerate(ids):
        has_expect = i >= len(csteps) or bool(csteps[i].get("expect"))  # 用例里这一步没有预期（如「记下…」）的不要求检查
        if sid not in blocks:
            rep.add(file, "错误", sid, f"{script.name} 里没有 step(\"{sid}\", …)：回放跑不到这一步")
        elif has_expect and not web.spec_checks(blocks[sid], text):
            rep.add(file, "错误", sid, f"{script.name} 的 {sid} 没有检查（expect）：回放只会点，判不了对错")
    if not any(web.spec_checks(b) for b in blocks.values()):
        rep.add(file, "错误", "", f"{script.name} 一个检查（expect）都没有")
    for sid in blocks:
        if sid not in ids:
            rep.add(file, "错误", sid, f"{script.name} 有 step(\"{sid}\")，录制的 steps 里没有")
    marks = [n for n, line in enumerate(text.splitlines(), 1) if "候选（自动）" in line]
    if marks:
        rep.add(file, "错误", "", f"{script.name} 还有 {len(marks)} 处「候选（自动）」（第 {'、'.join(map(str, marks[:8]))}{' 等' if len(marks) > 8 else ''} 行）："
                "promote 生成的检查要逐条对照用例的预期核对，对的删掉标记，不对的删掉或改")
    for n, line in enumerate(text.splitlines(), 1):
        if "waitForTimeout(" in line:
            rep.add(file, "错误", "", f"{script.name} 第 {n} 行只等时间（waitForTimeout）：改成等一个看得到的条件（expect(…).toBeVisible()、net.wait）")
        if _re.search(r"force:\s*true", line):
            rep.add(file, "提醒", "", f"{script.name} 第 {n} 行用了 force: true（跳过可点检查）：确认是动画、遮挡这类没法等的情况，最好挪进项目的 helpers")
        if _re.search(r"[\"'`][^\"'`]*\.(ant|el|mui|chakra)-[a-z]", line):
            rep.add(file, "提醒", "", f"{script.name} 第 {n} 行用了 UI 库的类名：尽量按角色、文字、label 找；非用不可的挪进项目的 helpers")
    kb = rec.get("known_bug")
    if kb and kb.get("step") not in ids:
        rep.add(file, "错误", "", f"known_bug.step {kb.get('step')} 不在 steps 里")
    if kb and "TODO" in str(kb.get("detail_contains") or ""):
        rep.add(file, "错误", kb.get("step") or "", "known_bug.detail_contains 还是 TODO：写预期失败信息里的一段，或者删掉（这一步任何检查没过都算命中）")
    # 待拍板的步骤：只能是用例里写了 conflict、没写 bug 的（不能拿它放过别的失败）
    for pd in rec.get("pending") or []:
        sid = pd.get("step") if isinstance(pd, dict) else None
        if sid not in ids:
            rep.add(file, "错误", "", f"pending 里的步骤 {sid} 不在 steps 里")
            continue
        cs = csteps[ids.index(sid)] if ids.index(sid) < len(csteps) else {}
        if not cs.get("conflict") or cs.get("bug"):
            rep.add(file, "错误", sid, "pending 只能标用例里写了 conflict、没写 bug 的步骤（待拍板）；确认是 bug 的用 known_bug，别的失败不能这样放过")
        if not pd.get("decision") or "TODO" in str(pd.get("decision")):
            rep.add(file, "错误", sid, "pending 的 decision 还没写（待拍板的问题一句话）")
        if "TODO" in str(pd.get("detail_contains") or ""):  # 可选：不写时这一步任何检查没过都算待拍板
            rep.add(file, "错误", sid, "pending 的 detail_contains 还是 TODO：写预期失败信息里的一段，或者删掉（这一步任何检查没过都算待拍板）")
    if kb and kb.get("step") in {pd.get("step") for pd in rec.get("pending") or [] if isinstance(pd, dict)}:
        rep.add(file, "错误", kb.get("step"), "同一步不能既是 known_bug 又是 pending")
    for i, sid in enumerate(ids):
        if i < len(csteps) and sid in blocks:
            for gap in web.spec_gaps(csteps[i].get("expect"), blocks[sid], text, qa_common.data_conf(config())["prefix"]):
                rep.add(file, "提醒", sid, gap)
    if not base:
        return
    old_json, old_spec = base_text(path, base), base_text(script, base)
    if old_json is None:
        untracked.append(file)
        return
    weak = []
    if old_spec is not None:
        no, nn = len(web.spec_checks(old_spec, old_spec)), len(web.spec_checks(text, text))
        if nn < no:
            weak.append(f"{script.name} 少了 {no - nn} 个检查")
        elif set(web.spec_checks(old_spec)) - set(web.spec_checks(text)):
            rep.add(file, "提醒", "", f"{script.name} 改了检查的内容，确认没有放宽")
        for label, needle in (("改成了包含匹配", "toContainText("), ("改成了软检查（失败不停）", "expect.soft(")):
            if text.count(needle) > old_spec.count(needle):
                weak.append(f"{label}（{needle} 多了 {text.count(needle) - old_spec.count(needle)} 处）")
    try:
        old = json.loads(old_json)
    except json.JSONDecodeError:
        old = {}
    if rec.get("known_bug") and not old.get("known_bug"):
        weak.append("加了 known_bug（失败不再算新问题）")
    new_pending = {p.get("step") for p in rec.get("pending") or [] if isinstance(p, dict)} - {p.get("step") for p in old.get("pending") or [] if isinstance(p, dict)}
    if new_pending:
        weak.append(f"加了 pending {'、'.join(sorted(map(str, new_pending)))}（待拍板的步骤失败不再算回归）")
    report_weakening(rep, file, weak, rec.get("weaken_note"), old.get("weaken_note"))


def check_hurl_recording(path: Path, rec: dict, rep: Report, base: str | None, untracked: list[str]) -> None:
    """接口录制：JSON 记用例和步骤，请求和断言在同目录的 .hurl 里（# qa-step 标出每一步）。"""
    import api
    file = show(path)
    script = path.parent / str(rec.get("script") or "")
    if not rec.get("script") or not script.exists():
        rep.add(file, "错误", "", f"script 指向的 .hurl 不存在：{rec.get('script')}")
        return
    try:
        entries = api.parse(script)
    except api.HurlError as e:
        rep.add(file, "错误", "", str(e))
        return
    for ln, msg in api.problems(entries):
        rep.add(file, "错误", "", f"{script.name} 第 {ln} 行：{msg}")
    ids = [s.get("id") for s in rec["steps"] if isinstance(s, dict)]
    marked = list(dict.fromkeys(e["step"] for e in entries if not e["cleanup"]))
    if None in marked:
        rep.add(file, "错误", "", f"{script.name} 开头的请求前没有 `# qa-step`：每条请求都要属于某一步")
    for sid in ids:
        if sid not in marked:
            rep.add(file, "错误", sid, f"{script.name} 里没有 `# qa-step {sid}` 的请求")
    for sid in marked:
        if sid and sid not in ids:
            rep.add(file, "错误", sid, f"{script.name} 标了 `# qa-step {sid}`，录制的 steps 里没有")
    kb = rec.get("known_bug")
    if kb and kb.get("step") not in ids:
        rep.add(file, "错误", "", f"known_bug.step {kb.get('step')} 不在 steps 里")
    roles = {e["role"] for e in entries if e["role"] and e["role"] != "none"}
    acc = QA / "knowledge" / "accounts.local.md"
    acc_text = acc.read_text(encoding="utf-8") if acc.exists() else ""
    for r in sorted(roles):
        if f"`{r}`" not in acc_text:
            rep.add(file, "错误", "", f"X-QA-Role: {r} 不在 knowledge/accounts.local.md 的角色里")
    case_path = QA / str(rec["case"]) if rec.get("case") else None
    case = (yaml.safe_load(case_path.read_text(encoding="utf-8")) or {}) if case_path and case_path.is_file() else {}
    if any(e["method"] in api.WRITE_METHODS for e in entries) and case.get("teardown") is None:
        rep.add(file, "提醒", "", "有改数据的请求（POST/PUT/PATCH/DELETE），用例没写 teardown：建的数据要按运行编号删（teardown 写类型），"
                             "或者在 .hurl 里自己删、再加 `# qa-cleanup` 兜底，用例写 teardown: []")
    if any(e["method"] in api.WRITE_METHODS for e in entries) and not any(e["cleanup"] for e in entries) and not case.get("teardown"):
        rep.add(file, "提醒", "", "回放失败会停在那一步，后面删数据的请求跑不到：最后加 `# qa-cleanup`，写失败时要补删的请求")
    csteps = [x for x in case.get("steps") or [] if isinstance(x, dict)]
    by_step = api.step_asserts(entries)
    for i, sid in enumerate(ids):
        if i < len(csteps):
            for gap in api.expect_gaps(csteps[i].get("expect"), by_step.get(sid, [])):
                rep.add(file, "提醒", sid, gap)
    if not base:
        return
    old_json, old_hurl = base_text(path, base), base_text(script, base)
    if old_json is None:
        untracked.append(file)
        return
    weak = []
    if old_hurl is not None:
        no, nn = api.assert_count(old_hurl), api.assert_count(script.read_text(encoding="utf-8"))
        if nn < no:
            weak.append(f"{script.name} 少了 {no - nn} 个断言")
    try:
        old = json.loads(old_json)
    except json.JSONDecodeError:
        old = {}
    if rec.get("known_bug") and not old.get("known_bug"):
        weak.append("加了 known_bug（失败不再算新问题）")
    report_weakening(rep, file, weak, rec.get("weaken_note"), old.get("weaken_note"))


# ---------- 重复 ----------

def case_text(case: Case) -> str:
    parts = []
    for s in case.steps:
        if isinstance(s, dict):
            parts.append(text_of(s.get("do")))
            parts.append(text_of(s.get("expect")))
    return re.sub(r"\s+", "", "".join(parts))


def bigrams(text: str) -> set[str]:
    return {text[i:i + 2] for i in range(len(text) - 1)}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def similarity(a: Case, b: Case) -> tuple[float, float | None]:
    t = jaccard(bigrams(case_text(a)), bigrams(case_text(b)))
    ra, rb = recordings().get(case_rel(a.path)), recordings().get(case_rel(b.path))
    r = None
    if ra and rb:
        r = jaccard(rec_signature(json.loads(ra.read_text(encoding="utf-8"))),
                    rec_signature(json.loads(rb.read_text(encoding="utf-8"))))
    return t, r


def check_duplicates(cases: list[Case], focus: set[str], rep: Report) -> None:
    by_target: dict[str, list[Case]] = {}
    for c in cases:
        by_target.setdefault(f"{c.platform}/{c.target}", []).append(c)
    for group in by_target.values():
        for a, b in combinations(group, 2):
            if a.path.resolve() not in focus and b.path.resolve() not in focus:
                continue
            t, r = similarity(a, b)
            if t < DUP_TEXT and (r is None or r < DUP_REC):
                continue
            da, db = a.data.get("distinct_from") or {}, b.data.get("distinct_from") or {}
            ka = {distinct_key(k) for k in da} if isinstance(da, dict) else set()
            kb = {distinct_key(k) for k in db} if isinstance(db, dict) else set()
            if b.path.stem in ka or a.path.stem in kb:
                continue
            how = f"步骤文字相似度 {t:.2f}" + (f"，录制检查重合 {r:.2f}" if r is not None else "")
            mine, other = (a, b) if a.path.resolve() in focus else (b, a)
            rep.add(show(mine.path), "错误", "",
                    f"和 {other.path.name} 太像（{how}）：合并成一条，或在 distinct_from 里写清楚两条的区别")


# ---------- 需求里的值 ----------

def stated_values(text: str) -> list[str]:
    text = NUMBERING_RE.sub("", text)
    vals: list[str] = []
    for m in QUOTE_RE.finditer(text):
        v = m.group(0)[1:-1].strip()
        if v:
            vals.append(v)
    bare = QUOTE_RE.sub(" ", text)
    for rx in STATED_PATTERNS:
        vals += [m.group(0).strip() for m in rx.finditer(bare)]
    seen, out = set(), []
    for v in vals:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def norm_num(s: str) -> str:
    """去掉千分位逗号和货币符号后的空格：$1,200 → $1200。"""
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)
    return re.sub(r"([$€£¥])\s+(?=\d)", r"\1", s)


def value_in(v: str, text: str, text_n: str) -> bool:
    """引号文字按原文包含；数字、金额、日期要前后都不挨着别的数字（2.5% 不算在 12.5% 里）。"""
    if not re.match(r"^[$€£¥\d-]", v):
        return v in text
    rx = re.compile(r"(?<![\d.])" + re.escape(norm_num(v)) + r"(?![\d])")
    return bool(rx.search(text_n))


def check_stated(req_files: list[Path], cases: list[Case], run: Path | None, rep: Report) -> None:
    expects = "\n".join(text_of(s.get("expect")) for c in cases for s in c.steps if isinstance(s, dict))
    expects_n = norm_num(expects)
    accounted = ""
    if run:
        rj = run / "run.json" if run.is_dir() else run
        if rj.exists():
            accounted = json.dumps(json.loads(rj.read_text(encoding="utf-8")).get("not_covered") or [],
                                   ensure_ascii=False)
        else:
            rep.add(show(rj), "错误", "", "找不到 run.json")
    for f in req_files:
        if not f.exists():
            rep.add(show(f), "错误", "", "需求文件不存在")
            continue
        text = f.read_text(encoding="utf-8")
        if f.suffix in (".yaml", ".yml"):  # 需求清单：只看要测条目的原话
            try:
                data = yaml.safe_load(text) or {}
            except yaml.YAMLError as e:
                rep.add(show(f), "错误", "", f"YAML 解析失败：{e}")
                continue
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                text = "\n".join(text_of(it.get("quote")) for it in data["items"]
                                 if isinstance(it, dict) and it.get("status") == "要测")
        missing = [v for v in stated_values(text)
                   if not value_in(v, expects, expects_n) and not value_in(v, accounted, norm_num(accounted))]
        if missing:
            rep.add(show(f), "错误", "", f"需求里的 {len(missing)} 个值没进任何 expect：「" + "」「".join(missing)
                    + "」。写进用例，或写进 run.json 的 not_covered 并说明原因（用 --run 指过去）")


# ---------- 覆盖 ----------

def coverage_rows(platform: str, target: str, cases: list[Case]):
    fmap = feature_map(platform, target)
    if fmap is None:
        return None
    mine = [c for c in cases if c.platform == platform and c.target == target]
    rows = []
    for f in fmap.flows.values():
        fc = [c for c in mine if f.id in c.covers]
        tested: dict[str, list[str]] = {}
        for c in fc:
            for i, s in enumerate(c.steps, 1):
                if isinstance(s, dict):
                    for item in as_list(s.get("checklist")):
                        tested.setdefault(item, []).append(f"{c.path.stem}/s{i}")
        req = list(dict.fromkeys(f.required))
        rows.append((f, fc, req, tested))
    return fmap, rows


def targets_in(cases: list[Case]) -> list[tuple[str, str]]:
    out = {(c.platform, c.target) for c in cases if c.platform and c.target}
    for mp in TESTS.glob(f"*/*/{MAP_NAME}"):
        out.add((mp.parent.parent.name, mp.parent.name))
    return sorted(out)


def coverage_summary(platform: str, target: str, cases: list[Case]) -> str | None:
    res = coverage_rows(platform, target, cases)
    if res is None:
        return None
    _, rows = res
    need = done = skipped = 0
    empty = []
    for f, fc, req, tested in rows:
        if not fc:
            empty.append(f.id)
        for item in req:
            need += 1
            if item in tested:
                done += 1
            elif item in f.skip:
                skipped += 1
    s = f"{target}：{len(rows)} 个流程，必测 {need} 项，已测 {done}，不测 {skipped}，缺 {need - done - skipped}"
    if empty:
        s += f"；没有用例的流程 {'、'.join(empty)}"
    return s


def cmd_coverage(args) -> int:
    cases = [c for p in all_case_files() if (c := load_case(p)[0])]
    items, _ = checklists()
    wanted = set(args.targets)
    shown = 0
    for platform, target in targets_in(cases):
        if wanted and target not in wanted:
            continue
        res = coverage_rows(platform, target, cases)
        if res is None:
            print(f"{target}：没有功能地图 tests/{platform}/{target}/{MAP_NAME}\n")
            continue
        shown += 1
        fmap, rows = res
        print(f"{target}（{show(fmap.path)}）")
        for p in fmap.problems:
            print(f"  功能地图有问题：{p}")
        for f, fc, req, tested in rows:
            names = "、".join(c.path.stem for c in fc) or "没有用例"
            print(f"  {f.id} {f.title} — {names}")
            missing = [i for i in req if i not in tested and i not in f.skip]
            if tested:
                print("    已测：" + "  ".join(f"{i}（{tested[i][0]}）" for i in req if i in tested))
            if missing:
                print("    缺：" + "  ".join(f"{i} {items.get(i, '')}" for i in missing))
            skipped = [i for i in req if i in f.skip and i not in tested]
            if skipped:
                print("    不测：" + "  ".join(f"{i}（{f.skip[i]}）" for i in skipped))
        print("  " + coverage_summary(platform, target, cases) + "\n")
    if wanted and not shown:
        print(f"没找到 {'、'.join(sorted(wanted))} 的功能地图")
        return 1
    return 0


# ---------- 按代码改动挑用例 ----------

def path_hits(changed: str, entry: str) -> bool:
    """改动的文件在流程的代码路径下，或者传进来的是包含这个代码路径的目录。"""
    entry, changed = entry.rstrip("/"), changed.rstrip("/")
    return changed == entry or changed.startswith(entry + "/") or entry.startswith(changed + "/")


def cmd_scope(args) -> int:
    changed: list[tuple[str, str]] = []
    for spec in args.diff or []:
        repo, _, rng = spec.partition("=")
        if not rng:
            print(f"--diff 要写成 仓库=范围，比如 web=origin/main..origin/develop：{spec}")
            return 2
        if repo not in code_repos():
            print(f"仓库 {repo} 不在 config.yaml 的 code 里")
            return 2
        r = subprocess.run(["git", "-C", str(code_repos()[repo]["path"]), "diff", "--name-only", rng],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print(f"{repo} 的 git diff {rng} 失败（先 fetch？）：{r.stderr.strip()}")
            return 2
        changed += [(repo, p) for p in r.stdout.split() if p]
    for spec in args.changed or []:
        repo, _, p = spec.partition(":")
        if not p:
            print(f"--changed 要写成 仓库:路径：{spec}")
            return 2
        changed.append((repo.strip(), p.strip().lstrip("/").rstrip("/")))
    if not changed:
        print("没有改动的文件：用 --diff 仓库=范围 或 --changed 仓库:路径")
        return 2

    cases = [c for p in all_case_files() if (c := load_case(p)[0])]
    recs = recordings()
    matched: set[tuple[str, str]] = set()
    any_hit = False
    for platform, target in targets_in(cases):
        fmap = feature_map(platform, target)
        if fmap is None:
            continue
        hits = []
        for f in fmap.flows.values():
            files = sorted({p for (repo, p) in changed
                            for (r2, e) in f.code if repo == r2 and path_hits(p, e)})
            if files:
                hits.append((f, files))
                matched |= {(repo, p) for (repo, p) in changed if p in files}
        if not hits:
            continue
        any_hit = True
        print(f"{target}")
        for f, files in hits:
            fc = [c for c in cases if c.target == target and f.id in c.covers]
            print(f"  {f.id} {f.title}（改了 {len(files)} 个文件：{'、'.join(Path(x).name for x in files[:4])}"
                  + ("…" if len(files) > 4 else "") + "）")
            if not fc:
                print("    没有用例：按功能地图和必测清单补写")
            for c in fc:
                rec = recs.get(case_rel(c.path))
                how = f"回放 {show(rec)}" if rec else "没有录制，AI 执行"
                print(f"    {show(c.path)} — {how}")
    rest = [f"{r}:{p}" for (r, p) in changed if (r, p) not in matched]
    if not any_hit:
        print("改动没对上任何功能地图里的流程。")
    if rest:
        print(f"\n没对上任何流程的改动 {len(rest)} 个（用户能感知的，先在功能地图里补流程）：")
        for x in rest[:15]:
            print(f"  {x}")
        if len(rest) > 15:
            print(f"  …另外 {len(rest) - 15} 个")
    return 0


# ---------- lint ----------

def resolve(raw: str) -> Path:
    """命令行里的路径：绝对路径照用；相对路径先按当前目录找，找不到再按 .qa-agent 找。"""
    p = Path(raw)
    if p.is_absolute():
        return p
    if (Path.cwd() / p).exists() or not (QA / p).exists():
        return (Path.cwd() / p).resolve()
    return (QA / p).resolve()


def looks_like_case(p: Path) -> bool:
    if TESTS in p.resolve().parents:
        return not not_a_case(p)
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError):
        return False
    return isinstance(data, dict) and "steps" in data


def looks_like_recording(p: Path) -> bool:
    if QA / "runs" in p.resolve().parents:
        return False
    try:
        return is_recording(json.loads(p.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return REPLAYS in p.resolve().parents  # replays 下解析不了的也要报出来


def collect(paths: list[str]) -> tuple[list[Path], list[Path]]:
    if not paths:
        return all_case_files(), sorted(x for x in REPLAYS.rglob("*.json") if not qa_common.is_sidecar(x))
    case_files, rec_files = [], []
    for raw in paths:
        p = resolve(raw)
        if p.is_dir():
            case_files += sorted(x for x in p.rglob("*.y*ml") if x.suffix in (".yaml", ".yml") and looks_like_case(x))
            rec_files += sorted(x for x in p.rglob("*.json") if looks_like_recording(x))
        elif p.suffix == ".json":
            rec_files.append(p)
        else:
            case_files.append(p)
    return case_files, rec_files


def cmd_lint(args) -> int:
    if args.base and repo_top() is not None and not base_ok(args.base):
        print(f"--base {args.base} 不是这个 git 仓库里的版本（写 none 可以不比较改弱）")
        return 2
    rep = Report()
    untracked: list[str] = []
    if args.run:
        rj = resolve(args.run)
        rj = rj / "run.json" if rj.is_dir() else rj
        if not rj.exists() and (QA / "runs" / args.run / "run.json").exists():
            rj = QA / "runs" / args.run / "run.json"
        try:
            know = json.loads(rj.read_text(encoding="utf-8")).get("knowledge") or {}
            PROPOSED.update(bug_key(x["path"]) for x in know.get("proposals") or [] if isinstance(x, dict) and isinstance(x.get("path"), str))
        except (OSError, json.JSONDecodeError):
            print(f"--run {args.run}：读不到 run.json，不认这次运行提的记录")
    case_files, rec_files = collect(args.paths)
    all_cases: list[Case] = []
    for p in all_case_files():
        c, _ = load_case(p)
        if c:
            all_cases.append(c)
    focus_cases: list[Case] = []
    bad_yaml = 0
    for p in case_files:
        if not p.exists():
            rep.add(show(p), "错误", "", "文件不存在")
            continue
        c, err = load_case(p)
        if err:
            rep.add(show(p), "错误", "", err)
            bad_yaml += 1
            continue
        focus_cases.append(c)
        check_case(c, rep, args.base, untracked)
    for p in rec_files:
        check_recording(p, rep, args.base, untracked)
    for platform, target in {(c.platform, c.target) for c in focus_cases}:
        fmap = feature_map(platform, target)
        if fmap:
            for prob in fmap.problems:
                rep.add(show(fmap.path), "错误", "", prob)
    known = {c.path.resolve() for c in all_cases}
    pool = all_cases + [c for c in focus_cases if c.path.resolve() not in known]
    check_duplicates(pool, {c.path.resolve() for c in focus_cases}, rep)
    if args.req:
        check_stated([resolve(x) for x in args.req], focus_cases, resolve(args.run) if args.run else None, rep)

    rep.print()
    n_e, n_w = rep.errors(), rep.warnings()
    print(f"\n检查了 {len(case_files)} 条用例" + (f"（{bad_yaml} 条读不出来，见上面的错误）" if bad_yaml else "") + f"、{len(rec_files)} 份录制：错误 {n_e}，提醒 {n_w}")
    if untracked:
        print(f"{len(untracked)} 个文件在 {args.base} 里还没有，不比较改弱")
    for platform, target in sorted({(c.platform, c.target) for c in focus_cases}):
        s = coverage_summary(platform, target, all_cases)
        if s:
            print("覆盖 " + s + "（明细：cases.py coverage " + target + "）")
    return 1 if n_e else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("lint", help="写入前检查用例和录制")
    p.add_argument("paths", nargs="*", help="用例、录制或目录；不写就查全部")
    p.add_argument("--from", dest="req", action="append", help="需求文件，检查里面的值有没有进 expect（可写多次）")
    p.add_argument("--run", help="runs/<id>：not_covered 里说明过的需求值不算漏；knowledge.proposals 里提了、还没建的 bug 记录先认")
    p.add_argument("--base", default="HEAD", help="和哪个 git 版本比是否改弱（默认 HEAD；写 none 不比）")
    p.set_defaults(func=cmd_lint)
    p = sub.add_parser("coverage", help="功能地图的覆盖情况")
    p.add_argument("targets", nargs="*", help="功能（config.yaml 的 target）；不写就全部")
    p.set_defaults(func=cmd_coverage)
    p = sub.add_parser("scope", help="按代码改动列出要跑的用例和没有用例的流程")
    p.add_argument("--diff", action="append", help="仓库=git 范围，如 web=origin/main..origin/develop")
    p.add_argument("--changed", action="append", help="仓库:路径，可写多次")
    p.set_defaults(func=cmd_scope)
    args = ap.parse_args()
    if getattr(args, "base", None) == "none":
        args.base = None
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
