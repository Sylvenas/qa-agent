#!/usr/bin/env python3
"""qa-agent 回放：按录制（replays/**/*.json）不调模型地重跑用例。格式见引擎的 docs/replays.md。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/web/<功能>            # 跑一个目录下全部录制
  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/web/<功能>/03-xxx.json --verify
  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/app/<功能>            # App 录制（driver: agent-device）一样跑；
                                                                                    # 用例有 mock 的，每条回放前起代理、回放完停（scripts/proxy.py）
  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/app/<功能>            # ArcSite App 录制（driver: arcsite-mcp）另起 MCP 服务跑 scenario_run
  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/api/<功能>            # 接口录制（driver: hurl，JSON + 同名 .hurl）在 ego 里按角色发请求

结果写进 runs/<run-id>/run.json（mode: replay，格式同 AI 执行），每跑完一条就更新一次，并打印汇总。
每条录制的结论：
  pass       通过
  flaky      第一次没过、重跑通过：录制不稳，要修
  fail       检查不过（重跑仍不过）：疑似回归，交给 AI 核实
  miss       某一步的目标找不到或不唯一：多半是页面改了，交给 AI 接手这一步并更新录制
  error      回放器出错、录制写错，或清理失败（环境可能没还原，后面的录制不再跑）
  env        前置条件不满足（没登录、登错人、快照里没有要还原的数据），不是产品问题
  stale      用例文件改过，录制作废，要 AI 重新执行并录制
  known-bug  失败在录制标明的已知 bug 那一步（且失败信息符合预期）：bug 仍在
  fixed?     标了已知 bug 却通过了：bug 可能已修，交给 AI 确认
--verify：整套连跑两遍都 pass 才算录制定型。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

QA = qa_common.project()
RUNTIME = qa_common.ENGINE / "executors" / "ego" / "replay-runtime.mjs"
BAD = ("fail", "miss", "error")


def show(path: Path) -> str:
    return str(path.relative_to(QA)) if path.is_relative_to(QA) else str(path)


def case_hash(path: Path) -> str:
    """用例里影响执行的内容（platform、target、role、每步的 do / expect、mock 和它的假数据文件）的指纹。
    covers、basis、checklist、conflict 这类标注改了不算，录制不作废。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    core = {k: data.get(k) for k in ("platform", "target", "role")}
    core["steps"] = [{"do": s.get("do"), "expect": s.get("expect")} if isinstance(s, dict) else s
                     for s in data.get("steps") or []]
    if data.get("mock") is not None:  # 假数据变了，页面显示的就变了，录制作废；没有 mock 的用例指纹不变
        mocks = []
        for m in data["mock"] if isinstance(data["mock"], list) else [data["mock"]]:
            if isinstance(m, dict) and m.get("file"):
                f = Path(m["file"]) if Path(m["file"]).is_absolute() else path.parent / m["file"]
                m = {**m, "file_sha": hashlib.sha256(f.read_bytes()).hexdigest()[:16] if f.exists() else None}
            mocks.append(m)
        core["mock"] = mocks
    blob = json.dumps(core, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def account_for(role: str) -> tuple[str, str | None]:
    """从 knowledge/accounts.local.md 取角色的 ego profile 名，以及明细表里这个 profile 的邮箱（用来核对身份）。"""
    text = (QA / "knowledge" / "accounts.local.md").read_text(encoding="utf-8")
    name = None
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and cells[0] == f"`{role}`":
            name = re.split(r"[（(]", cells[2])[0].strip()
            break
    if not name or "缺" in name:
        raise RuntimeError(f"角色 {role} 在 accounts.local.md 里没有可用的 ego profile")
    email = None
    for line in text.splitlines():
        if f"**{name}**" in line:
            m = re.search(r"`([^`@\s]+@[^`\s]+)`", line)
            email = m.group(1) if m else None
            break
    return name, email


def profile_id(name: str) -> str:
    # 不在终端里运行时，ego-browser 把脚本的输出写到 stderr，所以两路都读
    out = subprocess.run(["ego-browser", "nodejs", "-e", "console.log('QA_PROFILES ' + JSON.stringify(await profiles()))"],
                         capture_output=True, text=True, timeout=120)
    line = next((l for l in (out.stdout + out.stderr).splitlines() if l.startswith("QA_PROFILES ")), None)
    if line is None:
        raise RuntimeError(f"读不到 ego 的 profile 列表：{(out.stdout + out.stderr)[-300:]}")
    for p in json.loads(line[len("QA_PROFILES "):]):
        if p.get("name") == name:
            return p.get("id")
    raise RuntimeError(f"ego 里没有名为 {name} 的 profile")


def new_run_id() -> str:
    return qa_common.new_run_id(QA)


def ego(run_dir: Path, name: str, call: str, job: dict, timeout: int, runtime: Path = RUNTIME) -> dict | None:
    """生成作业脚本交给 ego-browser 执行，返回 QA_RESULT；超时或没有结果返回 None。runtime 是被调用的模块（data.py 也用）。"""
    jobs = run_dir / ".jobs"
    jobs.mkdir(exist_ok=True)
    script = jobs / f"{name}.mjs"
    script.write_text(
        f'const rt = await import({json.dumps(runtime.as_uri())});\n'
        f'const res = await rt.{call}({json.dumps(job, ensure_ascii=False)}, {{ taskSpace, profiles, listTaskSpaces }});\n'
        f'console.log("QA_RESULT " + JSON.stringify(res));\n', encoding="utf-8")
    log = jobs / f"{name}.log"
    # 单独的进程组：超时要连同 ego 起的 Node 子进程一起结束，否则它会在后台继续改数据，和补做的还原打架
    with script.open("rb") as fin:
        p = subprocess.Popen(["ego-browser", "nodejs"], stdin=fin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            so, se = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                so, se = p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                so, se = p.communicate()
            log.write_text(f"超时（{timeout}s），已结束进程组\n{so.decode('utf-8', 'replace')}\n{se.decode('utf-8', 'replace')}", encoding="utf-8")
            return None
    out = so.decode("utf-8", "replace") + "\n" + se.decode("utf-8", "replace")
    log.write_text(out, encoding="utf-8")
    for line in reversed(out.splitlines()):
        if line.startswith("QA_RESULT "):
            try:
                return json.loads(line[len("QA_RESULT "):])
            except json.JSONDecodeError:
                return None
    return None


def run_case(job: dict, run_dir: Path, timeout: int) -> dict:
    res = ego(run_dir, job["testId"], "runCase", job, timeout)
    if res is None:
        res = {"verdict": "error", "detail": f"回放进程超时或没返回结果，见 .jobs/{job['testId']}.log", "steps": [], "cleanup": []}
        if job["rec"].get("cleanup"):
            fix = ego(run_dir, job["testId"] + "-restore", "restoreOnly", job, timeout)
            res["cleanup"] = (fix or {}).get("cleanup") or [{"what": "restore", "result": "FAILED 补做还原也没有返回结果"}]
    return res


def cleanup_failed(res: dict) -> bool:
    return any(str(c.get("result", "")).startswith("FAILED") for c in res.get("cleanup", []))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="录制文件或目录（相对 .qa-agent 或绝对路径）")
    ap.add_argument("--hash", metavar="用例", help="只打印这条用例的 case_hash（写录制时用），不回放")
    ap.add_argument("--run-id")
    ap.add_argument("--verify", action="store_true", help="整套连跑两遍，都 pass 才算定型")
    ap.add_argument("--no-retry", action="store_true", help="失败不重跑（默认重跑一次以区分 flaky）")
    ap.add_argument("--timeout", type=int, default=300, help="单条录制的超时秒数")
    args = ap.parse_args()
    if args.hash:
        case = Path(args.hash)
        if not case.is_absolute():
            case = case.resolve() if case.exists() else QA / args.hash
        if not case.exists():
            sys.exit(f"找不到用例 {args.hash}")
        print(case_hash(case))
        return
    if not args.paths:
        ap.error("要给录制文件或目录")

    files: list[Path] = []
    for p in args.paths:
        path = Path(p) if Path(p).is_absolute() else QA / p
        files += sorted(x for x in path.glob("*.json") if not x.name.endswith(".expected.json")) if path.is_dir() else [path]
    if not files:
        sys.exit("没有找到录制文件")
    cfg = qa_common.config(QA)
    base = ((cfg.get("env") or {}).get("web") or "").rstrip("/")
    run_id = args.run_id or new_run_id()
    run_dir = QA / "runs" / run_id
    if (run_dir / "run.json").exists():
        sys.exit(f"run {run_id} 已经有结果了，换一个 --run-id，免得覆盖证据")
    run_dir.mkdir(parents=True, exist_ok=True)
    accounts: dict[str, tuple[str, str | None]] = {}
    started = dt.datetime.now().astimezone()
    tests: list[dict] = []
    stopped = None

    def write_run() -> None:
        finished = dt.datetime.now().astimezone()
        run = {"id": run_id, "mode": "replay", "started": started.isoformat(timespec="seconds"),
               "finished": finished.isoformat(timespec="seconds"), "env": cfg["env"].get("name", "test"),
               "stopped": stopped, "tests": tests, "knowledge": {"observations": [], "proposals": []}}
        (run_dir / "run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = [f"# 回放 · run {run_id}", "", "| 结论 | 用时 | 录制 |", "| --- | --- | --- |"]
        lines += [f"| {t['verdict']} | {t['seconds']}s | {t['replay']} |" for t in tests]
        total = (finished - started).total_seconds()
        lines += ["", f"总用时 {total:.1f}s（{started:%H:%M:%S} → {finished:%H:%M:%S}）"] + ([f"", f"中途停止：{stopped}"] if stopped else [])
        (run_dir / "timing.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    rounds = 2 if args.verify else 1
    for rnd in range(1, rounds + 1):
        if stopped:
            break
        for f in files:
            rec = json.loads(f.read_text(encoding="utf-8"))
            rec_key = f"{f.parent.name}--{f.stem}"
            test_id = rec_key + (f"-r{rnd}" if rounds > 1 else "")
            entry = {"id": test_id, "file": rec["case"], "replay": show(f), "role": rec["role"], "mode": "replay"}
            case = QA / rec["case"]
            t0 = time.time()
            try:
                if not case.exists() or case_hash(case) != rec.get("case_hash"):
                    res = {"verdict": "stale", "detail": "用例文件改过（或不存在），录制作废，要 AI 重新执行并录制", "steps": [], "cleanup": []}
                elif rec.get("driver") == "arcsite-mcp":
                    import arcsite
                    res = arcsite.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id, args.timeout)
                    if res["verdict"] in BAD and not args.no_retry:
                        first = res
                        res = arcsite.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id + "-retry", args.timeout)
                        if res["verdict"] == "pass":
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                elif rec.get("driver") == "hurl":
                    import api
                    res = api.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id, args.timeout)
                    if res["verdict"] in BAD and not args.no_retry and not cleanup_failed(res):
                        first = res
                        res = api.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id + "-retry", args.timeout)
                        res["cleanup"] = (first.get("cleanup") or []) + (res.get("cleanup") or [])  # 第一次的清理也要留下
                        if res["verdict"] == "pass":
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                elif rec.get("driver") == "agent-device":
                    import device
                    res = device.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id, args.timeout)
                    if res["verdict"] in BAD and not args.no_retry:
                        first = res
                        res = device.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id + "-retry", args.timeout)
                        if res["verdict"] == "pass":
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                else:
                    role = rec["role"]
                    if role not in accounts:
                        name, email = account_for(role)
                        accounts[role] = (profile_id(name), email)
                    pid, email = accounts[role]
                    job = {"rec": rec, "runDir": str(run_dir), "base": base, "profileId": pid, "expectEmail": email,
                           "identity": cfg.get("identity"), "testId": test_id, "recKey": rec_key}
                    res = run_case(job, run_dir, args.timeout)
                    if res["verdict"] in BAD and not args.no_retry and not cleanup_failed(res):
                        first = res
                        res = run_case({**job, "testId": test_id + "-retry"}, run_dir, args.timeout)
                        if res["verdict"] == "pass":
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                kb = rec.get("known_bug") if res["verdict"] != "stale" else None
                if kb and not cleanup_failed(res):
                    failed = next((s for s in res.get("steps", []) if s["verdict"] != "pass"), None)
                    expect_text = kb.get("detail_contains")
                    if failed and failed["id"] == kb["step"] and failed["verdict"] == "fail" and (not expect_text or expect_text in (failed.get("detail") or "")):
                        res["verdict"] = "known-bug"
                        res["detail"] = f"已知 bug 仍在（{kb.get('record', '')}）：{failed.get('detail')}"
                    elif res["verdict"] == "pass":
                        res["verdict"], res["detail"] = "fixed?", f"标了已知 bug（{kb.get('record', '')}）却通过了，可能已修"
            except Exception as e:  # noqa: BLE001  一条出错不丢掉其余结果
                res = {"verdict": "error", "detail": f"调度出错：{e}", "steps": [], "cleanup": []}
            if cleanup_failed(res):
                res["verdict"] = "error"
                res["detail"] = f"清理失败，数据可能没还原：{[c for c in res['cleanup'] if str(c.get('result', '')).startswith('FAILED')]}；原结论：{res.get('detail')}"
                stopped = f"{test_id} 清理失败，环境可能是脏的，后面的录制不再跑，先人工核对"
            if res.get("unverified") and res["verdict"] not in ("pass",):
                res["detail"] = f"{res.get('detail')}（后面还有 {res['unverified']} 步没跑）"
            secs = round(time.time() - t0, 1)
            entry.update({"verdict": res["verdict"], "detail": res.get("detail"), "seconds": secs,
                          "steps": res.get("steps", []), "cleanup": res.get("cleanup", []), "identity": res.get("identity")})
            tests.append(entry)
            write_run()
            print(f"{res['verdict']:9} {secs:6.1f}s  {show(f)}" + (f"  — {res.get('detail')}" if res.get("detail") else ""), flush=True)
            if stopped:
                print(f"\n停止：{stopped}")
                break

    write_run()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from report import write_report  # noqa: E402
    print(f"报告：{write_report(run_dir)}")
    ok = not stopped and all(t["verdict"] in ("pass", "known-bug") for t in tests)
    total = (dt.datetime.now().astimezone() - started).total_seconds()
    print(f"\n总用时 {total:.1f}s，run 目录 {run_dir}")
    if args.verify:
        print("录制定型：两遍全过" if ok and all(t["verdict"] == "pass" for t in tests) else "录制没有定型：有不是 pass 的，修好再跑 --verify")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
