#!/usr/bin/env python3
"""QA 知识库的沉淀工具。规则见引擎的 docs/knowledge.md；记录在项目的 .qa-agent/knowledge/memory/。

  python3 ~/.claude/skills/qa-agent/scripts/knowledge.py <命令>    # 在项目目录里跑

  select   运行前：按平台和页面列出要带上的规则和记录，标出候选、冲突、可能过期的
  apply    运行后：按 run.json 给记录追加验证记录、新建候选、替换旧记录，再重算状态
  approve  人工确认一条记录
  reject   人工否决一条记录
  recheck  标「待复核」的记录重新读过代码，仍然成立：更新过期检测的基准版本，不算验证
  refresh  按验证记录重算全部记录的计数和状态
  lint     检查格式，以及计数、状态和验证记录是否一致
  status   列出全部记录

状态只由「验证记录」一节推出来，frontmatter 里的计数和状态只是缓存，每次写入都会重算。
"""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

QA = qa_common.project()
PLATFORMS = ("web", "app", "api")
KINDS = ("fact", "procedure", "caution", "unknown")
STATUSES = ("candidate", "active", "superseded", "deprecated")
RESULTS = ("proposed", "confirmed", "contradicted", "approved", "rejected", "rechecked", "superseded")
META_ORDER = ("kind", "status", "anchors", "confirmed", "contradicted", "source", "updated", "superseded_by")
LOG_HEADER = "## 验证记录"
TOKEN = re.compile(r"^[\w.-]+$")  # run id、仓库名：不含空白和分隔符
LOG_RE = re.compile(
    r"^- (?P<date>\d{4}-\d{2}-\d{2}) · (?P<result>[a-z]+) · run=(?P<run>[\w.-]+)"
    r"(?: · code=(?P<code>[\w.-]+@[0-9a-f]+(?:,[\w.-]+@[0-9a-f]+)*))?"
    r"(?: · (?P<note>.+))?$"
)
PROMOTE_AFTER = 2   # 验证满几次自动生效
RETIRE_AFTER = 2    # 最后一次验证之后被推翻几次就作废


def fail(msg: str) -> None:
    raise SystemExit(msg)


def clean(text: str | None) -> str:
    """折叠所有空白（含换行），保证一条日志只占一行。"""
    return " ".join(str(text or "").split())


# ---------- 记录 ----------

@dataclass
class Entry:
    date: str
    result: str
    run: str
    code: dict[str, str] = field(default_factory=dict)  # repo -> sha
    note: str = ""

    def line(self) -> str:
        parts = [f"- {self.date}", self.result, f"run={self.run}"]
        if self.code:
            parts.append("code=" + ",".join(f"{r}@{s}" for r, s in self.code.items()))
        note = clean(self.note)
        if note:
            parts.append(note)
        return " · ".join(parts)


@dataclass
class Record:
    path: Path
    rel: str
    meta: dict
    body: str
    log: list[Entry]
    bad_lines: list[str]

    def kind(self) -> str:
        return str(self.meta.get("kind"))

    def anchors(self) -> list[dict]:
        return self.meta.get("anchors") or []

    def counts(self) -> tuple[int, int]:
        return (sum(e.result == "confirmed" for e in self.log),
                sum(e.result == "contradicted" for e in self.log))

    def contra_since_last_positive(self) -> int:
        """最后一次 confirmed / approved 之后被推翻的次数；从没验证过就从头数。"""
        last = -1
        for i, e in enumerate(self.log):
            if e.result in ("confirmed", "approved"):
                last = i
        return sum(e.result == "contradicted" for e in self.log[last + 1:])

    def derived_status(self) -> str:
        if any(e.result == "superseded" for e in self.log):
            return "superseded"
        human = [e for e in self.log if e.result in ("approved", "rejected")]
        if human and human[-1].result == "rejected":
            return "deprecated"
        if self.contra_since_last_positive() >= RETIRE_AFTER:
            return "deprecated"
        if self.kind() == "unknown":
            return "candidate"  # 待查清的问题不会生效，查清后写成 fact 替换它
        if human and human[-1].result == "approved":
            return "active"
        if self.counts()[0] >= PROMOTE_AFTER:
            return "active"
        return "candidate"

    def last_code(self) -> dict[str, str]:
        """最近一次带版本的记录，用来判断过期。"""
        for e in reversed(self.log):
            if e.code and e.result in ("proposed", "confirmed", "approved", "rechecked"):
                return e.code
        return {}

    def sync(self, date: str | None = None) -> str | None:
        """按验证记录重算计数和状态；有变化时返回描述。"""
        confirmed, contradicted = self.counts()
        old_status = self.meta.get("status")
        new_status = self.derived_status()
        changed = (self.meta.get("confirmed"), self.meta.get("contradicted"), old_status) != (confirmed, contradicted, new_status)
        self.meta["confirmed"], self.meta["contradicted"], self.meta["status"] = confirmed, contradicted, new_status
        if not changed:
            return None
        if date:
            self.meta["updated"] = date
        if old_status != new_status:
            return f"{old_status} → {new_status}"
        return f"验证 {confirmed} / 推翻 {contradicted}"

    def render(self) -> str:
        if self.bad_lines:
            fail(f"{self.rel} 的验证记录有格式不对的行，先手工修好再写入（不然这些行会丢）：\n  " + "\n  ".join(self.bad_lines))
        meta = {k: self.meta.get(k) for k in META_ORDER}
        for k, v in self.meta.items():
            meta.setdefault(k, v)
        meta["anchors"] = meta.get("anchors") or []
        if meta.get("updated"):
            meta["updated"] = dt.date.fromisoformat(str(meta["updated"]))  # 统一写成不带引号的日期
        front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, default_flow_style=False).strip()
        lines = "\n".join(e.line() for e in self.log) if self.log else "（暂无）"
        return f"---\n{front}\n---\n{self.body.strip()}\n\n{LOG_HEADER}\n\n{lines}\n"


def write_all(recs: list[Record]) -> None:
    """先全部渲染（出错就一个都不写），再统一落盘。"""
    texts = [(r.path, r.render()) for r in recs]
    for path, text in texts:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def parse(path: Path, mem: Path) -> Record:
    rel = path.relative_to(mem).as_posix()
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError(f"{rel}：缺 frontmatter")
    meta = yaml.safe_load(m.group(1))
    if not isinstance(meta, dict):
        raise ValueError(f"{rel}：frontmatter 不是键值对")
    anchors = meta.get("anchors") or []
    if not isinstance(anchors, list) or not all(isinstance(a, dict) and a.get("repo") and a.get("path") for a in anchors):
        raise ValueError(f"{rel}：anchors 要是列表，每项写 repo 和 path")
    body, _, log_text = m.group(2).partition(LOG_HEADER)
    log, bad = [], []
    for raw in log_text.split("\n"):
        line = raw.strip()
        if not line or line == "（暂无）":
            continue
        lm = LOG_RE.match(line)
        if not lm or lm.group("result") not in RESULTS:
            bad.append(line)
            continue
        code = dict(part.split("@", 1) for part in lm.group("code").split(",")) if lm.group("code") else {}
        log.append(Entry(lm.group("date"), lm.group("result"), lm.group("run"), code, (lm.group("note") or "").strip()))
    return Record(path, rel, meta, body, log, bad)


def load_record(mem: Path, rel: str) -> Record:
    p = mem / rel
    if not p.is_file():
        fail(f"记录不存在：{rel}")
    try:
        return parse(p, mem)
    except ValueError as e:
        fail(str(e))


def all_records(mem: Path) -> tuple[list[Record], list[str]]:
    recs, errors = [], []
    for p in sorted(mem.rglob("*.md")):
        try:
            recs.append(parse(p, mem))
        except ValueError as e:
            errors.append(str(e))
    return recs, errors


# ---------- 代码版本与过期检测 ----------

@functools.lru_cache(maxsize=None)
def config() -> dict:
    return qa_common.config(QA)


@functools.lru_cache(maxsize=None)
def code_repos() -> dict:
    return qa_common.code_repos(config(), QA)


def git(repo: str, *args: str) -> str | None:
    info = code_repos().get(repo)
    if not info:
        return None
    r = subprocess.run(["git", "-C", str(info["path"]), *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def branch_of(repo: str) -> str:
    return (code_repos().get(repo) or {}).get("branch", "main")


def current_sha(repo: str, deployed: dict | None = None) -> str | None:
    if deployed and deployed.get(repo):
        return deployed[repo]
    return git(repo, "rev-parse", "--short=10", f"origin/{branch_of(repo)}")


def path_exists(repo: str, path: str) -> bool:
    return git(repo, "cat-file", "-e", f"origin/{branch_of(repo)}:{path.strip('/')}") is not None


def staleness(rec: Record) -> list[str]:
    base = rec.last_code()
    notes = []
    for a in rec.anchors():
        repo, path = a["repo"], a["path"].lstrip("/")
        if not path_exists(repo, path):
            notes.append(f"{repo}:{path} 在 origin/{branch_of(repo)} 上不存在（或仓库不在本地）")
            continue
        sha = base.get(repo)
        if not sha:
            notes.append(f"{repo}:{path} 没有记录验证时的版本")
            continue
        n = git(repo, "rev-list", "--count", f"{sha}..origin/{branch_of(repo)}", "--", path)
        if n is None:
            notes.append(f"{repo}:{path} 无法检查（版本 {sha} 不在本地，先 fetch）")
        elif int(n) > 0:
            notes.append(f"{repo}:{path} 在 {sha} 之后改过 {n} 次")
    return notes


# ---------- 命令 ----------

def today() -> str:
    return dt.date.today().isoformat()


def scope_dir(page: str | None) -> str | None:
    return page.strip("/").replace("/", "-") if page else None


def cmd_select(args, mem: Path) -> None:
    if args.fetch:
        for repo in {a["repo"] for r in all_records(mem)[0] for a in r.anchors()}:
            git(repo, "fetch", "-q", "origin", branch_of(repo))
    dirs = [mem / args.platform / "global"]
    if args.page:
        dirs.append(mem / args.platform / scope_dir(args.page))
    recs = [load_record(mem, p.relative_to(mem).as_posix()) for d in dirs if d.exists() for p in sorted(d.glob("*.md"))]
    print(f"# QA 知识（{args.platform}{' · ' + args.page if args.page else ''}）\n")
    print("## 规则（必须遵守，和用例冲突时以规则为准）\n")
    for p in sorted((mem.parent / "policies").glob("*.md")):
        print("\n".join(l for l in p.read_text(encoding="utf-8").splitlines() if l.startswith("- ")))
    groups: dict[str, list[Record]] = {"active": [], "candidate": []}
    skipped = 0
    # 写了 tool 的记录（如 tool: ego）只适用于那个执行工具：网页现在用的不是它，就不带上
    tool = qa_common.web_executor(qa_common.config(QA)) if args.platform == "web" else None
    other_tool = [r for r in recs if tool and r.meta.get("tool") and r.meta.get("tool") != tool]
    recs = [r for r in recs if r not in other_tool]
    for r in recs:
        st = r.derived_status()
        if st in groups:
            groups[st].append(r)
        else:
            skipped += 1
    for st, title in (("active", "已生效（可以当依据）"), ("candidate", "候选（只当线索，用到时要在运行记录里写验证或推翻）")):
        print(f"\n## {title}\n")
        if not groups[st]:
            print("（无）")
        for r in groups[st]:
            confirmed, contradicted = r.counts()
            flags = staleness(r)
            if r.contra_since_last_positive() == 1:
                flags.append("最近一次被推翻")
            print(f"### {r.rel}（{r.kind()}，验证 {confirmed} / 推翻 {contradicted}）")
            if flags:
                print("⚠ 待复核：" + "；".join(flags) + "。只当线索，用到时要在运行记录里写验证或推翻。")
            print(r.body.strip() + "\n")
    if skipped:
        print(f"\n（另有 {skipped} 条已替换或作废的记录，不带上）")
    if other_tool:
        print(f"（另有 {len(other_tool)} 条只适用于别的执行工具（{'、'.join(sorted({str(r.meta.get('tool')) for r in other_tool}))}），现在网页用 {tool}，不带上）")


def check_run(run: dict, mem: Path) -> None:
    """apply 之前把 run.json 整体校验一遍，出错就一个文件都不写。"""
    if not isinstance(run.get("id"), str) or not TOKEN.match(run["id"]):
        fail("run.json 的 id 要是不含空白的字符串（字母、数字、. _ -）")
    started = str(run.get("started") or today())
    try:
        if not re.match(r"^\d{4}-\d{2}-\d{2}", started):
            raise ValueError
        dt.date.fromisoformat(started[:10])
    except ValueError:
        fail(f"run.json 的 started 要以 YYYY-MM-DD 开头：{run.get('started')}")
    deployed = run.get("deployed") or {}
    if not isinstance(deployed, dict) or not all(TOKEN.match(str(k)) and re.fullmatch(r"[0-9a-f]{7,40}", str(v)) for k, v in deployed.items()):
        fail("run.json 的 deployed 要写成 {仓库名: 版本号}")
    know = run.get("knowledge") or {}
    for ob in know.get("observations") or []:
        if not isinstance(ob, dict) or not isinstance(ob.get("record"), str) or ob.get("result") not in ("confirmed", "contradicted"):
            fail(f"observation 要有 record，result 只能是 confirmed / contradicted：{ob}")
    seen = set()
    for pr in know.get("proposals") or []:
        if not isinstance(pr, dict):
            fail(f"proposal 格式不对：{pr}")
        rel = pr.get("path")
        parts = Path(rel).parts if isinstance(rel, str) else ()
        if (len(parts) != 3 or parts[0] not in PLATFORMS or not rel.endswith(".md") or ".." in parts
                or not (mem / rel).resolve().is_relative_to(mem)):
            fail(f"proposal 的 path 要写成 <web|app|api>/<范围>/<名字>.md：{rel}")
        if rel in seen:
            fail(f"同一次运行里两条 proposal 的 path 相同：{rel}")
        seen.add(rel)
        if (mem / rel).exists() and not proposed_by(mem, rel, run.get("id")):
            fail(f"新记录已存在：{rel}（要改已有记录，写一条新记录并在 supersedes 里替换它）")
        if pr.get("kind") not in KINDS:
            fail(f"proposal 的 kind 只能是 {'/'.join(KINDS)}：{rel}")
        if not isinstance(pr.get("body"), str) or not pr["body"].strip():
            fail(f"proposal 的 body 不能为空：{rel}")
        anchors = pr.get("anchors") or []
        if not isinstance(anchors, list) or not all(isinstance(a, dict) and a.get("repo") and a.get("path") for a in anchors):
            fail(f"proposal 的 anchors 要是列表，每项写 repo 和 path：{rel}")
        sup = pr.get("supersedes")
        if sup is not None and (not isinstance(sup, str) or sup == rel):
            fail(f"proposal 的 supersedes 不能指向它自己：{rel}")


def proposed_by(mem: Path, rel: str, run_id: str | None) -> bool:
    """这条记录是不是就是这次运行建的（同一份 run.json 再 apply 一次时跳过，不报错）。"""
    try:
        return any(e.result == "proposed" and e.run == run_id for e in load_record(mem, rel).log)
    except SystemExit:
        return False


def run_json_of(raw: str) -> Path:
    """run 编号、runs/<id>、.qa-agent/runs/<id>、run.json 都认；相对路径先按当前目录找，再按 .qa-agent 找。"""
    p = Path(raw)
    for c in ([p] if p.is_absolute() else [Path.cwd() / p, QA / p, QA / "runs" / p]):
        f = c if c.name == "run.json" else c / "run.json"
        if f.is_file():
            return f
    fail(f"找不到 run.json：{raw}")


def cmd_apply(args, mem: Path) -> None:
    run = json.loads(run_json_of(args.run).read_text(encoding="utf-8"))
    check_run(run, mem)
    run_id = run["id"]
    date = str(run.get("started") or today())[:10]
    deployed = run.get("deployed") or {}
    know = run.get("knowledge") or {}
    touched: dict[str, Record] = {}
    created: set[str] = set()
    changes: list[str] = []

    def load(rel: str) -> Record:
        if rel not in touched:
            touched[rel] = load_record(mem, rel)
        return touched[rel]

    def code_for(rec: Record) -> dict[str, str]:
        out = {}
        for a in rec.anchors():
            sha = current_sha(a["repo"], deployed)
            if sha:
                out[a["repo"]] = sha
        return out

    # 同一次运行里，同一条记录的同一种结果只记一次，几步的说明合并
    merged: dict[tuple[str, str], list[str]] = {}
    for ob in know.get("observations") or []:
        note = " ".join(x for x in (ob.get("step") and f"步骤 {ob['step']}", clean(ob.get("note")),
                                    ob.get("evidence") and f"证据 runs/{run_id}/{ob['evidence']}") if x)
        merged.setdefault((ob["record"], ob["result"]), []).append(note)
    for (rel, result), notes in merged.items():
        rec = load(rel)
        st = rec.derived_status()
        if st in ("superseded", "deprecated"):
            fail(f"{rel} 已经是 {st}，不再验证；要恢复就 approve，界面变了就写新记录替换")
        if any(e.run == run_id and e.result == result for e in rec.log):
            changes.append(f"{rel}：run {run_id} 的 {result} 已经记过，跳过")
            continue
        rec.log.append(Entry(date, result, run_id, code_for(rec), "；".join(n for n in notes if n)))
        changes.append(f"{rel}：+1 {'验证' if result == 'confirmed' else '推翻'}")

    for pr in know.get("proposals") or []:
        rel = pr["path"]
        if (mem / rel).exists():  # check_run 已确认是这次运行建的：再 apply 一次，跳过
            changes.append(f"{rel}：run {run_id} 已经建过，跳过")
            continue
        rec = Record(mem / rel, rel, {"kind": pr["kind"], "status": "candidate", "anchors": pr.get("anchors") or [],
                                      "confirmed": 0, "contradicted": 0,
                                      "source": f"run {run_id}" + (f" 步骤 {pr['step']}" if pr.get("step") else ""),
                                      "updated": date, "superseded_by": None}, pr["body"], [], [])
        rec.log.append(Entry(date, "proposed", run_id, code_for(rec), pr.get("note", "")))
        touched[rel] = rec
        created.add(rel)
        changes.append(f"{rel}：新建候选（{pr['kind']}）")
        if pr.get("supersedes"):
            if pr["supersedes"] in created:
                fail(f"{rel} 要替换的 {pr['supersedes']} 是同一次运行里新建的")
            old = load(pr["supersedes"])
            if old.derived_status() == "superseded":
                fail(f"{pr['supersedes']} 已经被 {old.meta.get('superseded_by')} 替换过")
            old.log.append(Entry(date, "superseded", run_id, {}, f"被 {rel} 替换"))
            old.meta["superseded_by"] = rel

    for rel, rec in touched.items():
        st = rec.sync(date)
        if st and "→" in st:
            changes.append(f"{rel}：{st}")
    if not args.dry_run:
        write_all(list(touched.values()))
    print(("（试运行，没写文件）\n" if args.dry_run else "") + ("\n".join(changes) or "没有知识变化"))


def cmd_human(args, mem: Path, result: str) -> None:
    rec = load_record(mem, args.record)
    if result == "approved" and rec.kind() == "unknown":
        fail("unknown 是待查清的问题，不能直接确认：查清后写成 fact，并用 supersedes 替换它")
    if result in ("rejected", "rechecked") and not clean(args.note):
        fail("要写原因或依据：--note")
    if rec.derived_status() == "superseded":
        fail(f"{rec.rel} 已经被 {rec.meta.get('superseded_by')} 替换，改那条")
    code = {}
    if result in ("approved", "rechecked"):
        for a in rec.anchors():
            sha = current_sha(a["repo"])
            if sha:
                code[a["repo"]] = sha
    rec.log.append(Entry(today(), result, "manual", code, args.note))
    st = rec.sync(today())
    write_all([rec])
    print(f"{rec.rel}：{st or '状态不变'}")


def cmd_refresh(args, mem: Path) -> None:
    recs, errors = all_records(mem)
    if errors:
        fail("先修这些记录：\n" + "\n".join(errors))
    out, changed = [], []
    for r in recs:
        st = r.sync()
        if st:
            out.append(f"{r.rel}：{st}")
            changed.append(r)
    write_all(changed)
    print("\n".join(out) or "全部一致")


def cmd_lint(args, mem: Path) -> None:
    recs, problems = all_records(mem)
    for r in recs:
        if r.meta.get("kind") not in KINDS:
            problems.append(f"{r.rel}：kind 不对（{r.meta.get('kind')}）")
        if r.meta.get("status") not in STATUSES:
            problems.append(f"{r.rel}：status 不对（{r.meta.get('status')}）")
        if r.rel.count("/") != 2 or r.rel.split("/")[0] not in PLATFORMS:
            problems.append(f"{r.rel}：路径要是 <web|app|api>/<范围>/<名字>.md，否则 select 读不到")
        for line in r.bad_lines:
            problems.append(f"{r.rel}：验证记录格式不对：{line}")
        confirmed, contradicted = r.counts()
        if (r.meta.get("confirmed"), r.meta.get("contradicted"), r.meta.get("status")) != (confirmed, contradicted, r.derived_status()):
            problems.append(f"{r.rel}：计数或状态和验证记录不一致，跑 refresh")
        for a in r.anchors():
            if not path_exists(a["repo"], a["path"]):
                problems.append(f"{r.rel}：{a['repo']}:{a['path']} 在 origin/{branch_of(a['repo'])} 上找不到")
        sb = r.meta.get("superseded_by")
        if sb and not (mem / sb).is_file():
            problems.append(f"{r.rel}：superseded_by 指向的 {sb} 不存在")
    print("\n".join(problems) or f"没有问题（{len(recs)} 条记录）")
    if problems:
        sys.exit(1)


def cmd_status(args, mem: Path) -> None:
    recs, errors = all_records(mem)
    for r in recs:
        confirmed, contradicted = r.counts()
        flags = staleness(r) if args.stale else []
        print(f"{r.derived_status():10} {r.kind():9} ✓{confirmed} ✗{contradicted}  {r.rel}" + (f"  ⚠ {'；'.join(flags)}" if flags else ""))
    for e in errors:
        print(f"格式错误  {e}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--memory", default=str(QA / "knowledge" / "memory"), help="记录目录（测试时可指向副本）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select"); s.add_argument("--platform", required=True, choices=PLATFORMS)
    s.add_argument("--page"); s.add_argument("--fetch", action="store_true", help="先 fetch 代码仓库再查过期")
    a = sub.add_parser("apply"); a.add_argument("run", help="run 编号，或 runs/<id> 目录、run.json 的路径（相对当前目录或 .qa-agent）"); a.add_argument("--dry-run", action="store_true")
    for name in ("approve", "reject", "recheck"):
        h = sub.add_parser(name); h.add_argument("record", help="memory 下的相对路径"); h.add_argument("--note", default="")
    sub.add_parser("refresh"); sub.add_parser("lint")
    st = sub.add_parser("status"); st.add_argument("--stale", action="store_true", help="同时查过期")
    args = ap.parse_args()
    mem = Path(args.memory).resolve()
    handlers = {"select": cmd_select, "apply": cmd_apply, "refresh": cmd_refresh, "lint": cmd_lint, "status": cmd_status,
                "approve": lambda a, m: cmd_human(a, m, "approved"), "reject": lambda a, m: cmd_human(a, m, "rejected"),
                "recheck": lambda a, m: cmd_human(a, m, "rechecked")}
    handlers[args.cmd](args, mem)


if __name__ == "__main__":
    main()
