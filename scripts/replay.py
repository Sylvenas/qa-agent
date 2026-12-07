#!/usr/bin/env python3
"""qa-agent 回放：按录制（replays/**/*.json）不调模型地重跑用例。格式见引擎的 docs/replays.md。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/web/<功能>            # 跑一个目录下全部录制（网页录制：driver: playwright 的
                                                                                    # 用 Playwright Test 跑同名 .spec.mjs；旧的 JSON 动作录制也照样跑）
  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/web/<功能>/03-xxx.json --verify
  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/app/<功能>            # App 录制（driver: agent-device）一样跑；
                                                                                    # 用例有 mock 的，每条回放前起代理、回放完停（scripts/proxy.py）
  python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/api/<功能>            # 接口录制（driver: hurl，JSON + 同名 .hurl）在 ego 里按角色发请求

结果写进 runs/<run-id>/run.json（mode: replay，格式同 AI 执行），每跑完一条就更新一次，并打印汇总。
每条录制的结论：
  pass       通过
  flaky      第一次没过、重跑通过：录制不稳，要修
  fail       检查不过（重跑仍不过）：疑似回归，交给 AI 核实
  miss       某一步的目标找不到或不唯一：多半是页面改了，交给 AI 接手这一步并更新录制
  error      回放器出错、录制写错，或清理失败（环境可能没还原：同一功能、同类数据的录制不再跑，别的照跑）
  env        前置条件不满足（没登录、登错人、快照里没有要还原的数据、前面同类数据清理失败），不是产品问题
  stale      用例文件改过，录制作废，要 AI 重新执行并录制
  known-bug  失败在录制标明的已知 bug 那一步（且失败信息符合预期）：bug 仍在。命中已知 bug 的不重跑
  fixed?     标了已知 bug 却通过了：bug 可能已修，交给 AI 确认
  pending    只在录制标明的待拍板步骤上失败（失败信息符合预期），别的步骤都过：等人拍板，不算回归
  resolved?  标了待拍板的步骤却通过了：可能已经按预期改了，交给 AI 确认
--verify：连跑两遍，每条录制各自判定：两遍都是 pass / known-bug / pending 的定型（录制 JSON 里记 verified），
          别的不定型（去掉 verified）；最后列出哪些能用、哪些要修。平时回放时没定型的录制会标出来。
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
RUNTIME = qa_common.ENGINE / "executors" / "web" / "replay-runtime.mjs"
BAD = ("fail", "miss", "error")
SETTLED = ("pass", "known-bug", "pending")  # --verify 两遍都是这些才算定型


def show(path: Path) -> str:
    return str(path.relative_to(QA)) if path.is_relative_to(QA) else str(path)


def case_hash(path: Path) -> str:
    """用例里影响执行的内容（platform、target、role、每步的 do / expect、mock 和它的假数据文件）的指纹。
    covers、basis、checklist、conflict 这类标注改了不算，录制不作废；setup 改了算。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    core = {k: data.get(k) for k in ("platform", "target", "role")}
    core["steps"] = [{"do": s.get("do"), "expect": s.get("expect")} if isinstance(s, dict) else s
                     for s in data.get("steps") or []]
    if data.get("setup") is not None:  # 回放按它造数，录制里用造出来的数据：改了录制作废；没写的用例指纹不变
        core["setup"] = data["setup"]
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


def role_ids(role: str) -> tuple[str | None, str | None]:
    """作业里的角色：(ego 的 profile id，账号邮箱)。用 Playwright 时没有 profile，登录态按角色存在 .auth/。"""
    if qa_common.web_executor(qa_common.config(QA)) == "ego":
        name, email = account_for(role)
        return profile_id(name), email
    import accounts
    r = accounts.resolve(QA, role)
    return None, r["email"]


def account_for(role: str) -> tuple[str, str | None]:
    """角色的 ego profile 名和账号邮箱（核对身份用），从 knowledge/accounts.local.md 读（scripts/accounts.py）。"""
    import accounts
    r = accounts.resolve(QA, role)
    if not r["profile"]:
        raise RuntimeError(f"角色 {role} 在 accounts.local.md 里没有可用的 ego profile")
    return r["profile"], r["email"]


def login_fields(cfg: dict, role: str | None) -> dict:
    """给 ego 作业的自动登录参数（evidence.mjs 的 ensureLogin）：密码不进作业文件，由 ego 里的脚本自己调 accounts.py 取。"""
    return {"role": role, "project": str(QA), "engine": str(qa_common.ENGINE), "python": sys.executable, "login": cfg.get("login")}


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


def browser_job(run_dir: Path, name: str, call: str, job: dict, timeout: int, runtime: Path = RUNTIME) -> dict | None:
    """把作业交给网页的执行工具：默认 Playwright（scripts/web.py），config.yaml 写 executors.web: ego 时用 ego（旧做法）。"""
    if qa_common.web_executor(qa_common.config(QA)) == "ego":
        return ego(run_dir, name, call, job, timeout, runtime)
    import web
    return web.run_job(run_dir, name, runtime, call, job, timeout)


def run_case(job: dict, run_dir: Path, timeout: int) -> dict:
    res = browser_job(run_dir, job["testId"], "runCase", job, timeout)
    if res is None:
        res = {"verdict": "error", "detail": f"回放进程超时或没返回结果，见 .jobs/{job['testId']}.log", "steps": [], "cleanup": []}
        if job["rec"].get("cleanup"):
            fix = browser_job(run_dir, job["testId"] + "-restore", "restoreOnly", job, timeout)
            res["cleanup"] = (fix or {}).get("cleanup") or [{"what": "restore", "result": "FAILED 补做还原也没有返回结果"}]
    return res


def cleanup_failed(res: dict) -> bool:
    return any(str(c.get("result", "")).startswith("FAILED") for c in res.get("cleanup", []))


def known_hit(rec: dict, res: dict) -> bool:
    """没过的只有录制标明的已知 bug 那一步，且失败信息符合预期（待拍板的步骤不算失败）。
    网页回放在已知 bug 那一步之后接着跑：后面还有别的步骤没过，就是新问题，不算命中。"""
    kb = rec.get("known_bug")
    if not kb or cleanup_failed(res):
        return False
    bad = [s for s in res.get("steps", []) if s.get("verdict") not in ("pass", "pending")]
    text = kb.get("detail_contains")
    return bool(len(bad) == 1 and bad[0]["id"] == kb.get("step") and bad[0]["verdict"] == "fail" and (not text or text in (bad[0].get("detail") or "")))


def retry_ok(rec: dict, res: dict, args) -> bool:
    """要不要重跑一次区分 flaky：没过、清理没出错、也不是命中了已知 bug（命中了重跑只会多触发一次 bug）。"""
    return res["verdict"] in BAD and not args.no_retry and not cleanup_failed(res) and not known_hit(rec, res)


def fingerprint(f: Path, rec: dict) -> str:
    """录制的指纹（JSON 去掉 verified、加上 .spec.mjs 的代码）：定型后改过录制，定型就作废。"""
    core = {k: v for k, v in rec.items() if k != "verified"}
    blob = json.dumps(core, ensure_ascii=False, sort_keys=True)
    script = f.parent / str(rec.get("script") or "")
    if rec.get("script") and script.exists():
        blob += script.read_text(encoding="utf-8")
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def settled(f: Path, rec: dict) -> bool:
    v = rec.get("verified") or {}
    return bool(v.get("sha")) and v["sha"] == fingerprint(f, rec)


def mark_verified(f: Path, run_id: str | None, sha: str | None = None) -> bool:
    """--verify 后给这条录制记上（或去掉）定型。sha 是开跑前的指纹：跑的过程中录制改过的不记，返回 False。"""
    rec = json.loads(f.read_text(encoding="utf-8"))
    if run_id:
        now = fingerprint(f, rec)
        if sha and now != sha:
            return False
        rec["verified"] = {"run": run_id, "at": dt.date.today().isoformat(), "sha": now}
    elif "verified" in rec:
        del rec["verified"]
    else:
        return True
    f.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True


def data_kinds(case: Path, res: dict | None = None) -> set[str]:
    """这条录制会造、会删的数据类型：用例的 teardown、setup，加上清理结果里写到的。"""
    kinds: set[str] = set()
    try:
        data = yaml.safe_load(case.read_text(encoding="utf-8")) or {}
        td = data.get("teardown") or []
        kinds |= {x for x in ([td] if isinstance(td, str) else td if isinstance(td, list) else []) if isinstance(x, str)}
        kinds |= {x["make"] for x in data.get("setup") or [] if isinstance(x, dict) and isinstance(x.get("make"), str)}
    except (OSError, yaml.YAMLError, AttributeError, TypeError):
        pass
    for c in (res or {}).get("cleanup") or []:
        m = re.match(r"teardown (.+)", str(c.get("what", "")))
        if m:
            kinds |= {k.strip() for k in m.group(1).split("、") if k.strip()}
    return kinds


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
        files += sorted(x for x in path.glob("*.json") if not qa_common.is_sidecar(x)) if path.is_dir() else [path]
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
    dirty: list[dict] = []  # 清理失败的：{ test, dir, kinds }，同一功能、同类数据的录制不再跑
    skipped: list[str] = []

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
    sha0 = {f: fingerprint(f, json.loads(f.read_text(encoding="utf-8"))) for f in files} if args.verify else {}
    for rnd in range(1, rounds + 1):
        for f in files:
            rec = json.loads(f.read_text(encoding="utf-8"))
            rec_key = f"{f.parent.name}--{f.stem}"
            test_id = rec_key + (f"-r{rnd}" if rounds > 1 else "")
            entry = {"id": test_id, "file": rec["case"], "replay": show(f), "role": rec["role"], "mode": "replay"}
            case = QA / rec["case"]
            t0 = time.time()
            block = next((d for d in dirty if d["dir"] == f.parent or (d["kinds"] & data_kinds(case))), None)
            try:
                if block:
                    res = {"verdict": "env", "steps": [], "cleanup": [],
                           "detail": f"没跑：前面 {block['test']} 清理失败，同一功能或同类数据（{'、'.join(sorted(block['kinds'])) or '同目录'}）可能是脏的；先人工核对，再单独回放这条"}
                    skipped.append(show(f))
                elif not case.exists() or case_hash(case) != rec.get("case_hash"):
                    res = {"verdict": "stale", "detail": "用例文件改过（或不存在），录制作废，要 AI 重新执行并录制", "steps": [], "cleanup": []}
                elif rec.get("driver") == "hurl":
                    import api
                    res = api.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id, args.timeout)
                    if retry_ok(rec, res, args):
                        first = res
                        res = api.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id + "-retry", args.timeout)
                        res["cleanup"] = (first.get("cleanup") or []) + (res.get("cleanup") or [])  # 第一次的清理也要留下
                        if res["verdict"] == "pass":
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                elif rec.get("driver") == "playwright":
                    import web
                    res = web.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id, args.timeout)
                    if retry_ok(rec, res, args):
                        first = res
                        res = web.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id + "-retry", args.timeout)
                        res["cleanup"] = (first.get("cleanup") or []) + (res.get("cleanup") or [])
                        if res["verdict"] in ("pass", "pending"):
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                elif rec.get("driver") and rec["driver"] not in qa_common.BUILTIN_DRIVERS:
                    # 项目自己的执行工具（.qa-agent/executors/<driver>/executor.py）
                    ex = qa_common.project_executor(QA, rec["driver"])
                    if not ex or not hasattr(ex, "replay_case"):
                        res = {"verdict": "error", "steps": [], "cleanup": [],
                               "detail": f"录制的 driver「{rec['driver']}」没有能回放它的执行工具：引擎自带 {'、'.join(qa_common.BUILTIN_DRIVERS)}，"
                                         f"项目自己的放 executors/{rec['driver']}/executor.py（要有 replay_case）"}
                    else:
                        res = ex.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id, args.timeout)
                        if retry_ok(rec, res, args):
                            first = res
                            res = ex.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id + "-retry", args.timeout)
                            res["cleanup"] = (first.get("cleanup") or []) + (res.get("cleanup") or [])
                            if res["verdict"] == "pass":
                                res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                elif rec.get("driver") == "agent-device":
                    import device
                    res = device.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id, args.timeout)
                    if res["verdict"] in BAD and not args.no_retry and not known_hit(rec, res):
                        first = res
                        res = device.replay_case(QA, cfg, rec, f, run_dir, run_id, test_id + "-retry", args.timeout)
                        if res["verdict"] == "pass":
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                else:
                    role = rec["role"]
                    if role not in accounts:
                        accounts[role] = role_ids(role)
                    pid, email = accounts[role]
                    tc = qa_common.target_conf(cfg, (yaml.safe_load(case.read_text(encoding="utf-8")) or {}).get("target"))
                    job = {"rec": rec, "runDir": str(run_dir), "base": tc["origin"] or base, "device": tc["device"], "profileId": pid,
                           "expectEmail": email, "identity": cfg.get("identity"), "testId": test_id, "recKey": rec_key, **login_fields(cfg, role)}
                    res = run_case(job, run_dir, args.timeout)
                    if retry_ok(rec, res, args):
                        first = res
                        res = run_case({**job, "testId": test_id + "-retry"}, run_dir, args.timeout)
                        if res["verdict"] == "pass":
                            res["verdict"], res["detail"] = "flaky", f"第一次：{first.get('detail')}"
                kb = rec.get("known_bug") if res["verdict"] != "stale" else None
                if kb and not cleanup_failed(res):
                    kb_step = next((s for s in res.get("steps", []) if s.get("id") == kb.get("step")), None)
                    if known_hit(rec, res):
                        failed = next(s for s in res["steps"] if s.get("verdict") not in ("pass", "pending"))
                        res["verdict"] = "known-bug"
                        res["detail"] = f"已知 bug 仍在（{kb.get('record', '')}）：{failed.get('detail')}"
                    elif res["verdict"] in ("pass", "pending", "resolved?") and kb_step and kb_step.get("verdict") == "pass":
                        res["verdict"], res["detail"] = "fixed?", f"标了已知 bug（{kb.get('record', '')}）却通过了，可能已修"
            except Exception as e:  # noqa: BLE001  一条出错不丢掉其余结果
                res = {"verdict": "error", "detail": f"调度出错：{e}", "steps": [], "cleanup": []}
            if cleanup_failed(res):
                was = res.get("detail") or res["verdict"]
                res["verdict"] = "error"
                res["detail"] = f"清理失败，数据可能没还原：{[c for c in res['cleanup'] if str(c.get('result', '')).startswith('FAILED')]}；原结论：{was}"
                dirty.append({"test": test_id, "dir": f.parent, "kinds": data_kinds(case, res)})
                stopped = "；".join(f"{d['test']} 清理失败" for d in dirty) + "，环境可能是脏的：同一功能、同类数据的录制没跑，先人工核对"
            if res.get("unverified") and res["verdict"] not in ("pass",):
                res["detail"] = f"{res.get('detail')}（后面还有 {res['unverified']} 步没跑）"
            secs = round(time.time() - t0, 1)
            entry.update({"verdict": res["verdict"], "detail": res.get("detail"), "seconds": secs,
                          "steps": res.get("steps", []), "cleanup": res.get("cleanup", []), "identity": res.get("identity")})
            if block:
                entry["blocked"] = True  # 被前面的清理失败挡着，没真跑
            loose_rec = not args.verify and not settled(f, rec)
            if loose_rec:
                entry["unsettled"] = True  # 录制没定型（没跑过 --verify，或定型后改过）
            tests.append(entry)
            write_run()
            print(f"{res['verdict']:9} {secs:6.1f}s  {show(f)}" + ("（录制没定型）" if loose_rec else "")
                  + (f"  — {res.get('detail')}" if res.get("detail") else ""), flush=True)

    write_run()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from report import write_report  # noqa: E402
    print(f"报告：{write_report(run_dir)}")
    ok = not stopped and all(t["verdict"] in SETTLED for t in tests)
    total = (dt.datetime.now().astimezone() - started).total_seconds()
    print(f"\n总用时 {total:.1f}s，run 目录 {run_dir}")
    if stopped:
        print(f"要人工核对：{stopped}" + (f"（没跑的：{'、'.join(dict.fromkeys(skipped))}）" if skipped else ""))
    if args.verify:
        # 每条录制各自判定：两遍都是 pass / known-bug / pending 的定型，记进录制 JSON；别的去掉定型
        good, bad, kept = [], [], []
        for f in files:
            mine = [t for t in tests if t["replay"] == show(f)]
            vs = [t["verdict"] for t in mine]
            if mine and all(t.get("blocked") for t in mine):  # 每一遍都被前面的清理失败挡着、一次没真跑：定型保持原样
                kept.append(show(f))
            elif any(t.get("blocked") for t in mine) and all(t["verdict"] in SETTLED for t in mine if not t.get("blocked")):
                kept.append(show(f))  # 真跑的那遍过了、另一遍被挡着：证据不够定型，也不算没过，保持原样
            elif len(vs) == rounds and all(v in SETTLED for v in vs):
                if mark_verified(f, run_id, sha0.get(f)):
                    good.append(show(f))
                else:
                    bad.append(f"{show(f)}（跑的过程中录制改过，重跑 --verify）")
            else:
                mark_verified(f, None)
                bad.append(f"{show(f)}（{' / '.join(vs) or '没跑'}）")
        print(f"定型 {len(good)} 条，可以用来回放" + (f"：{'、'.join(Path(x).stem for x in good)}" if good else ""))
        if bad:
            print(f"没定型 {len(bad)} 条，修好再单独跑 --verify：" + "；".join(bad))
        if kept:
            print(f"被前面的清理失败挡着、定型保持原样 {len(kept)} 条（没跑，或真跑的那遍过了）：" + "、".join(kept))
        ok = not bad and not stopped
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
