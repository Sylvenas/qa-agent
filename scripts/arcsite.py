#!/usr/bin/env python3
"""qa-agent（ArcSite 分支）：ArcSite 跨平台 App（macOS、Windows、Android）用 ArcSite 的 agent MCP 测。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py check
        MCP 服务、被测 App 在不在（doctor.py 也调）
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py open <用例> --run <id> --test t1
        为这条用例起一个自己的 MCP 服务（常驻），启动 App，第一屏存成 t1-s0
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py tools [--run <id> --test t1]
        列出能用的工具和参数（和会话里的 ArcSite MCP 工具一样）
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py call <工具> '<JSON 参数>' --run <id> --test t1
        调一个工具（appId 自动带上），打印结果
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py begin s1 --run <id> --test t1     每一步操作前
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py end s1 --run <id> --test t1       每一步操作后：取证
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py close --run <id> --test t1
        按 begin 的位置把这次的操作存成 scenario（每一步一段），关 App、停服务；存不下时打印要处理的地方
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py save --run <id> --test t1 [--drop 7,8] [--replace '<JSON>']
        close 存不下时，按 MCP 的提示处理后再存（scenario_save 的 drop / replace）
  python3 ~/.claude/skills/qa-agent/scripts/arcsite.py promote --run <id> --test t1 --to replays/app/<功能>/<用例文件名>
        核对通过后存成录制：JSON + 同名 .scenario.yaml / .expected.json

end 留下的证据（runs/<id>/ 下）：
  t1-s1.png            截图
  t1-s1.ui.txt         界面树（ui_tree_snapshot）
  t1-s1.drawing.txt    在画布上时：图纸数据（drawing_page_state：工具、选中、元素和几何、历史、单位），画布上的内容以它为准
  t1-s1.state.json     路由、元素个数、这一步的 App 报错
回放（replay.py）由脚本另起服务跑 scenario_run，不调模型；MCP 自己核对每一步改了什么（路由、弹窗、图纸元素在容差内）。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

DEVICES = ("macos", "windows", "android")
SERVER_GLOB = "~/Library/Application Support/Claude/local-agent-mode-sessions/*/*/rpm/*/server/arcsite-agent-mcp"
APP_ID_RE = re.compile(r"\[(\w+#\d+) \|")
KEPT_RE = re.compile(r"^(\S+)#(\d+) <- #(\d+) (\w+)", re.M)


class ArcsiteError(Exception):
    pass


# ---------- MCP 客户端 ----------

class MCP:
    """stdio 上的 MCP 客户端：起 arcsite-agent-mcp，按顺序调工具。"""

    def __init__(self, cmd: list[str], stderr=None):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr or subprocess.DEVNULL,
                                  text=True, bufsize=1, start_new_session=True)
        self.n = 0
        self.calls = 0          # tools/call 的次数：和服务端给调用编的号（#n）一致
        self.lock = threading.Lock()
        r = self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "qa-agent", "version": "1"}})
        self.server = r.get("serverInfo") or {}
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def _send(self, msg: dict) -> None:
        self.p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def _request(self, method: str, params: dict) -> dict:
        self.n += 1
        rid = self.n
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise ArcsiteError("MCP 服务退出了")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == rid:
                if "error" in msg:
                    raise ArcsiteError(f"MCP 出错：{msg['error']}")
                return msg.get("result") or {}

    def tools(self) -> list[dict]:
        with self.lock:
            return self._request("tools/list", {}).get("tools") or []

    def call(self, tool: str, args: dict) -> tuple[bool, str, int]:
        """返回 (出错没有, 文字结果, 这次调用的编号)。"""
        with self.lock:
            self.calls += 1
            n = self.calls
            r = self._request("tools/call", {"name": tool, "arguments": args})
        text = "\n".join(c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text")
        return bool(r.get("isError")), text, n

    def close(self) -> None:
        try:
            self.p.stdin.close()
            self.p.wait(timeout=20)
        except Exception:
            try:
                os.killpg(self.p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


# ---------- 配置 ----------

def conf(cfg: dict) -> dict:
    """config.yaml 的 arcsite_mcp：
      arcsite_mcp:
        server: <arcsite-agent-mcp 的路径>   # 可选：默认找 Claude 里装的 ArcSite 插件
        window: background                   # 可选：visible 看得见 App 窗口
        macos: { app: <用 -m 编的 ArcSite.app> }
        windows: { app: <ArcSite.exe> }
        android: { apk: <用 -m 编的 apk>, device: <adb serial> }
    """
    return cfg.get("arcsite_mcp") or {}


def server_path(cfg: dict) -> str:
    s = conf(cfg).get("server")
    if s:
        p = Path(os.path.expanduser(str(s)))
        if not p.exists():
            raise ArcsiteError(f"config.yaml 的 arcsite_mcp.server 不存在：{p}")
        return str(p)
    found = sorted(glob.glob(os.path.expanduser(SERVER_GLOB)), key=os.path.getmtime)
    if not found:
        raise ArcsiteError("找不到 ArcSite 的 agent MCP 服务：在 Claude 里装 ArcSite 插件，或在 config.yaml 写 arcsite_mcp.server")
    return found[-1]


def server_cmd(cfg: dict, device: str, artifacts: Path) -> list[str]:
    c = conf(cfg)
    d = c.get(device) or {}
    cmd = [server_path(cfg), "--platform", device, "--artifacts-dir", str(artifacts), "--window", str(c.get("window") or "background")]
    if device in ("macos", "windows"):
        app = d.get("app")
        if not app or not Path(os.path.expanduser(str(app))).exists():
            raise ArcsiteError(f"config.yaml 的 arcsite_mcp.{device}.app 没写或不存在（要用 -m 编的版本）：{app}")
        cmd += ["--app", os.path.expanduser(str(app))]
    else:
        if d.get("apk"):
            cmd += ["--apk", os.path.expanduser(str(d["apk"]))]
        if d.get("device"):
            cmd += ["--device", str(d["device"])]
    return cmd


def load_case(qa: Path, cfg: dict, path: str) -> dict:
    p = Path(path)
    p = p if p.is_absolute() else (p.resolve() if p.exists() else qa / path)
    if not p.exists():
        raise ArcsiteError(f"找不到用例 {path}")
    case = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    target = (cfg.get("targets") or {}).get(case.get("target")) or {}
    dev = case.get("device") or target.get("device")
    if case.get("platform") != "app" or dev not in DEVICES:
        raise ArcsiteError(f"{path} 不是 ArcSite MCP 能测的用例（要 platform: app，device: {' | '.join(DEVICES)}）")
    return {"file": str(p.relative_to(qa)) if p.is_relative_to(qa) else str(p), "path": str(p), "device": dev,
            "steps": [s for s in case.get("steps") or [] if isinstance(s, dict)]}


# ---------- 常驻服务（一条用例一个） ----------

def sock_path(rd: Path, test: str) -> str:
    # Unix socket 路径有长度限制（macOS 104 字节）：放到 /tmp 下。每次 open 一个新路径，
    # 同一个编号重开时新旧服务不会删掉对方的 socket
    h = hashlib.sha1(f"{rd.resolve()}:{test}".encode()).hexdigest()[:10]
    return f"/tmp/qa-arcsite-{h}-{int(time.time() * 1000) % 10 ** 9}.sock"


def run_daemon(cmd: list[str], sock: str, log: str) -> None:
    """常驻：持有一个 MCP 服务，从 Unix socket 收 {tool, args}，一行一个请求。"""
    with open(log, "a", encoding="utf-8") as err:
        mcp = MCP(cmd, stderr=err)
    state = {"app": None}
    stop = threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            line = self.rfile.readline()
            try:
                req = json.loads(line)
                if req.get("op") == "shutdown":
                    out = {"ok": True}
                    stop.set()
                elif req.get("op") == "tools":
                    out = {"ok": True, "tools": mcp.tools()}
                elif req.get("op") == "count":
                    out = {"ok": True, "calls": mcp.calls, "app": state["app"]}
                else:
                    args = dict(req.get("args") or {})
                    tool = req["tool"]
                    if state["app"] and "appId" not in args and tool not in ("app_launch", "app_status", "scenario_save", "scenario_run"):
                        args["appId"] = state["app"]
                    is_err, text, n = mcp.call(tool, args)
                    m = APP_ID_RE.search(text)
                    if m:
                        state["app"] = m.group(1)
                    out = {"ok": True, "isError": is_err, "text": text, "n": n, "app": state["app"]}
            except Exception as e:  # 一个请求出错不影响服务
                out = {"ok": False, "error": str(e)}
            self.wfile.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))

    srv = socketserver.ThreadingUnixStreamServer(sock, Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    stop.wait()
    srv.shutdown()
    srv.server_close()  # 之后再连的直接被拒，不会挂住
    if state["app"]:  # 停之前关 App：不然它留着，下次启动会被拒
        try:
            mcp.call("app_close", {"appId": state["app"]})
        except Exception:
            pass
    mcp.close()
    try:
        os.unlink(sock)  # 路径是这个服务独有的，删的就是自己的
    except OSError:
        pass


def ask(sock: str, req: dict, timeout: int = 900) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock)
    except OSError as e:
        s.close()
        raise ArcsiteError(f"这条用例的 MCP 服务没在跑（{e}）：先 arcsite.py open") from e
    buf = b""
    try:
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    except OSError as e:  # 超时、连接被断开
        raise ArcsiteError(f"MCP 服务没在 {timeout} 秒内回话，或连接断了（{e}）") from e
    finally:
        s.close()
    try:
        out = json.loads(buf.decode("utf-8") or "{}")
    except json.JSONDecodeError as e:
        raise ArcsiteError(f"MCP 服务的回话不完整：{e}") from e
    if not out.get("ok"):
        raise ArcsiteError(out.get("error") or "MCP 服务没回结果")
    return out


def call(st: dict, tool: str, args: dict | None = None, timeout: int = 900, evidence: bool = False) -> dict:
    """evidence：取证用的调用，close 存录制时剔掉（读的调用 MCP 自己会剔，等待之类的要我们剔）。"""
    r = ask(st["sock"], {"tool": tool, "args": args or {}}, timeout)
    if evidence and r.get("n"):
        st.setdefault("evidence_calls", []).append(r["n"])
    return r


# ---------- 会话状态 ----------

def run_dir(qa: Path, cfg: dict, rid: str) -> Path:
    d = qa / (cfg.get("runs_dir") or "runs") / rid
    if not d.exists():
        sys.exit(f"没有 {d}：运行编号用 qa.py run-id 领")
    return d


def state_path(rd: Path, test: str) -> Path:
    return rd / f"{test}.arcsite.json"


def load_state(rd: Path, test: str) -> dict:
    p = state_path(rd, test)
    if not p.exists():
        sys.exit(f"{test} 还没开：先 arcsite.py open")
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(rd: Path, test: str, st: dict) -> None:
    state_path(rd, test).write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------- 取证 ----------

SAVED_RE = re.compile(r"Saved (/.+?\.png) \(")


def evidence(rd: Path, st: dict, base: str, since_log: int | None) -> dict:
    """截图、界面树、（在画布上时）图纸数据、App 报错。返回 state 摘要。"""
    files, summary = [], {}
    tree = call(st, "ui_tree_snapshot", evidence=True)["text"]
    (rd / f"{base}.ui.txt").write_text(tree, encoding="utf-8")
    files.append(f"{base}.ui.txt")
    m = re.search(r"route: (\S+)", tree)
    summary["route"] = m.group(1) if m else None
    if summary["route"] == "/canvas":
        dp = call(st, "drawing_page_state", {"include": ["tool", "selection", "elements", "history", "units", "layers"]}, evidence=True)["text"]
        (rd / f"{base}.drawing.txt").write_text(dp, encoding="utf-8")
        files.append(f"{base}.drawing.txt")
        m = re.search(r"^elements: (\d+)", dp, re.M)
        summary["elements"] = int(m.group(1)) if m else None
    shot = call(st, "app_screenshot", {"scale": 0.5}, evidence=True)["text"]
    m = SAVED_RE.search(shot)
    if m and Path(m.group(1)).exists():
        shutil.copy(m.group(1), rd / f"{base}.png")
        files.insert(0, f"{base}.png")
    logs = call(st, "app_logs", {"errorsOnly": True, **({"since": since_log} if since_log else {}), "limit": 50}, evidence=True)["text"]
    m = re.search(r"nextSeq[:= ]+(\d+)", logs)
    summary["log_next"] = int(m.group(1)) if m else since_log
    errors = [l for l in logs.splitlines() if l.strip() and not APP_ID_RE.match(l) and "nextSeq" not in l and "no matching log entries" not in l]
    summary["app_errors"] = errors[:20]
    (rd / f"{base}.state.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    files.insert(2, f"{base}.state.json")
    return {"files": files, **summary}


# ---------- 命令 ----------

def live_sessions(except_sock: str | None = None) -> list[str]:
    """还在跑的 arcsite.py 会话（它们开着 App：同一台机器上同时只能跑一个）。"""
    out = []
    for s in glob.glob("/tmp/qa-arcsite-*.sock"):
        if s == except_sock:
            continue
        try:
            ask(s, {"op": "count"}, 5)
            out.append(s)
        except Exception:
            try:
                os.unlink(s)  # 进程已经没了，留下的 socket 文件
            except OSError:
                pass
    return out


def cmd_open(qa: Path, cfg: dict, a) -> int:
    info = load_case(qa, cfg, a.case)
    rd = run_dir(qa, cfg, a.run)
    old = state_path(rd, a.test)
    old_sock = json.loads(old.read_text(encoding="utf-8")).get("sock") if old.exists() else None
    others = live_sessions(old_sock)
    if others:
        sys.exit(f"还有 {len(others)} 个 arcsite.py 会话开着 App（{', '.join(others)}）：先对那条用例跑 close（存不成就 close --no-save）")
    if old_sock and os.path.exists(old_sock):  # 同一个编号再开：先把上次的服务停掉（它会关 App），等它真的退了
        try:
            ask(old_sock, {"op": "shutdown"}, 30)
        except ArcsiteError:
            pass
        for _ in range(300):
            if not os.path.exists(old_sock):
                break
            time.sleep(0.1)
        else:
            sys.exit(f"上次的 MCP 服务 30 秒内没退（{old_sock}）：看看 App 是不是卡住了")
    sock = sock_path(rd, a.test)
    artifacts = rd / f"{a.test}-mcp"
    cmd = server_cmd(cfg, info["device"], artifacts)
    log = str(rd / f"{a.test}-mcp.log")
    subprocess.Popen([sys.executable, __file__, "_daemon", "--sock", sock, "--log", log, "--server-cmd", json.dumps(cmd)],
                     stdout=subprocess.DEVNULL, stderr=open(log, "a"), start_new_session=True, cwd=str(qa))
    for _ in range(150):  # 等它真的能回话，不只看 socket 文件在不在
        try:
            ask(sock, {"op": "count"}, 2)
            break
        except ArcsiteError:
            time.sleep(0.1)
    else:
        sys.exit(f"MCP 服务 15 秒内没起来，看 {log}")
    st = {"sock": sock, "case": info["file"], "device": info["device"], "steps": {}, "opened": time.time()}
    save_state(rd, a.test, st)
    r = call(st, "app_launch", {})
    print(r["text"].splitlines()[0] if r["text"] else "")
    if r["isError"]:
        print(r["text"])
        return 1
    call(st, "ui_wait", {"idle": True, "timeoutMs": 30000}, evidence=True)
    ev = evidence(rd, st, f"{a.test}-s0", None)
    st["steps"]["s0"] = {"end": time.time(), "evidence": ev["files"], "note": "open 后的第一屏"}
    st["log_next"] = ev.get("log_next")
    save_state(rd, a.test, st)
    print(f"{info['device']} 上的 ArcSite 已启动（{r.get('app')}），第一屏：{a.test}-s0.png、{a.test}-s0.ui.txt，路由 {ev.get('route')}")
    print(f"之后：{qa_common.cmd('arcsite.py')} call <工具> '<JSON>' --run {a.run} --test {a.test}；工具和参数见 tools")
    return 0


def cmd_tools(qa: Path, cfg: dict, a) -> int:
    if a.run and a.test:
        tools = ask(load_state(run_dir(qa, cfg, a.run), a.test)["sock"], {"op": "tools"})["tools"]
    else:
        m = MCP([server_path(cfg)])
        tools = m.tools()
        m.close()
    for t in tools:
        props = (t.get("inputSchema") or {}).get("properties") or {}
        req = set((t.get("inputSchema") or {}).get("required") or [])
        args = ", ".join(f"{k}{'' if k in req else '?'}" for k in props if k != "appId")
        print(f"{t['name']}({args})：{(t.get('description') or '').splitlines()[0][:160]}")
    return 0


def cmd_call(qa: Path, cfg: dict, a) -> int:
    st = load_state(run_dir(qa, cfg, a.run), a.test)
    try:
        args = json.loads(a.args or "{}")
    except json.JSONDecodeError as e:
        sys.exit(f"参数不是 JSON：{e}")
    r = call(st, a.tool, args)
    print(r["text"])
    return 1 if r["isError"] else 0


def cmd_begin(qa: Path, cfg: dict, a) -> int:
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    old = st["steps"].get(a.step) or {}
    if "calls_before" in old:  # 再 begin 一次：从第一次的位置算，这一步重做的操作也都在这一段里
        print(f"{a.step} 已经开始过，接着用第一次 begin 的位置（这一步之前的操作都算它的）")
        return 0
    st["steps"][a.step] = {"begin": time.time(), "calls_before": ask(st["sock"], {"op": "count"})["calls"]}
    save_state(rd, a.test, st)
    print(f"{a.step} 开始")
    return 0


def cmd_end(qa: Path, cfg: dict, a) -> int:
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    step = st["steps"].get(a.step) or {}
    call(st, "ui_wait", {"idle": True, "timeoutMs": a.settle_ms}, evidence=True)
    ev = evidence(rd, st, f"{a.test}-{a.step}", st.get("log_next"))
    st["log_next"] = ev.get("log_next")
    step.update({"end": time.time(), "evidence": ev["files"]})
    st["steps"][a.step] = step
    save_state(rd, a.test, st)
    print(json.dumps({"step": a.step, "evidence": ev["files"], "route": ev.get("route"), "elements": ev.get("elements"),
                      "app_errors": len(ev.get("app_errors") or [])}, ensure_ascii=False))
    return 0


def plan_segments(preview: str, st: dict) -> tuple[dict, list[str], list[int]]:
    """按每一步 begin 时的调用编号，找它之后第一条存进录制的操作，作为这一段的开头。
    取证用的调用不算操作；只读的步骤没有段。第一步 begin 之前就做了的操作并进第一段（返回它们的编号）。"""
    ev = set(st.get("evidence_calls") or [])
    kept = sorted(k for k in (int(m.group(3)) for m in KEPT_RE.finditer(preview)) if k not in ev)
    steps = sorted(((sid, s["calls_before"]) for sid, s in st["steps"].items() if "calls_before" in s), key=lambda x: x[1])
    segs, empty = {}, []
    for i, (sid, before) in enumerate(steps):
        nxt = steps[i + 1][1] if i + 1 < len(steps) else 10 ** 9
        first = next((k for k in kept if before < k <= nxt), None)
        if first is None:
            empty.append(sid)
        else:
            segs[sid] = first
    early = [k for k in kept if steps and k <= steps[0][1]]
    if early and segs:
        first_sid = min(segs, key=segs.get)
        segs[first_sid] = min(segs[first_sid], early[0])
    return segs, empty, early


def scenario_file(rd: Path, test: str) -> Path:
    return rd / f"{test}.scenario.yaml"


def cmd_close(qa: Path, cfg: dict, a) -> int:
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    f = scenario_file(rd, a.test)
    if st.get("saved") and f.exists():
        print(f"scenario 已经用 save 存好：{f.name}")
    elif not a.no_save:
        prev = call(st, "scenario_save", {"file": str(f), "preview": True, "platform": st["device"]})["text"]
        segs, empty, early = plan_segments(prev, st)
        if early:
            print(f"调用 {', '.join(f'#{k}' for k in early)} 在第一步 begin 之前就改了 App：并进第一段（下次操作前先 begin）")
        if not segs:
            print("这次没有能存进录制的操作（只读、或全失败了），不存 scenario")
        else:
            st["segments"] = segs
            kept = {int(m.group(3)) for m in KEPT_RE.finditer(prev)}
            # 取证时的等待不进录制；第一段之前的调用本来就不存，不用 drop
            drop = sorted(n for n in kept & set(st.get("evidence_calls") or []) if n >= min(segs.values()))
            st["drop"] = drop
            r = call(st, "scenario_save", {"file": str(f), "platform": st["device"], "segments": segs, **({"drop": drop} if drop else {})})
            if "Saved" not in r["text"].splitlines()[0]:
                print(r["text"])
                print(f"\n没存成。按上面的提示处理（drop 没有效果的调用、replace 写清楚的步骤），再跑：\n"
                      f"  {qa_common.cmd('arcsite.py')} save --run {a.run} --test {a.test} [--drop 7,8] [--replace '{{\"7\": [...]}}']\n"
                      f"存好之后再 close；不要录制就 close --no-save")
                save_state(rd, a.test, st)
                return 1
            st["saved"] = True
            print(f"存成 scenario：{f.name}（段：{', '.join(f'{k} 从调用 #{v}' for k, v in segs.items())}）")
            if empty:
                print(f"这些步骤只读没有操作，不成段：{', '.join(empty)}（回放时由前一段的检查覆盖）")
    try:
        call(st, "app_close", {}, 60)
    except ArcsiteError:
        pass
    try:
        ask(st["sock"], {"op": "shutdown"}, 30)
    except ArcsiteError:
        pass
    st["closed"] = time.time()
    save_state(rd, a.test, st)
    print("App 已关，MCP 服务已停")
    if f.exists():
        print(f"核对通过后：{qa_common.cmd('arcsite.py')} promote --run {a.run} --test {a.test} --to replays/app/<功能>/<用例文件名>")
    return 0


def cmd_save(qa: Path, cfg: dict, a) -> int:
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    args = {"file": str(scenario_file(rd, a.test)), "platform": st["device"], "segments": st.get("segments") or {}}
    first = min((st.get("segments") or {"_": 0}).values())
    drop = {n for n in st.get("drop") or [] if n >= first} | {int(x) for x in (a.drop or "").split(",") if x.strip()}
    if drop:
        args["drop"] = sorted(drop)
    if a.replace:
        args["replace"] = json.loads(a.replace)
    if a.preview:
        args["preview"] = True
    r = call(st, "scenario_save", args)
    print(r["text"])
    if a.preview:
        return 0
    if not r["text"].startswith("Saved"):
        return 1
    st.update({"saved": True, "drop": sorted(drop), **({"replace": args["replace"]} if a.replace else {})})
    save_state(rd, a.test, st)
    print(f"存好了。再跑 close 关 App、停服务（不会再存一遍）")
    return 0


def cmd_promote(qa: Path, cfg: dict, a) -> int:
    from replay import case_hash
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    src = scenario_file(rd, a.test)
    exp = src.with_name(src.name.replace(".scenario.yaml", ".expected.json"))
    if not src.exists() or not exp.exists():
        sys.exit(f"{src.name} 还没存：先 close（存成 scenario）")
    out = Path(a.to)
    out = out if out.is_absolute() else qa / out
    stem = out.name.replace(".json", "")
    out_dir = out.parent
    yaml_p, exp_p, json_p = out_dir / f"{stem}.scenario.yaml", out_dir / f"{stem}.expected.json", out_dir / f"{stem}.json"
    if json_p.exists() and not a.force:
        sys.exit(f"{json_p.relative_to(qa)} 已经有了：确认要覆盖再加 --force")
    out_dir.mkdir(parents=True, exist_ok=True)
    text = src.read_text(encoding="utf-8")
    old_name = (yaml.safe_load(text) or {}).get("name")
    # 两个文件按名字配对：name 跟着文件名改
    text = re.sub(r"^name: .*$", f"name: {stem}", text, count=1, flags=re.M)
    text = text.replace(f"{src.stem.replace('.scenario', '')}.expected.json", f"{stem}.expected.json")
    yaml_p.write_text(text, encoding="utf-8")
    e = json.loads(exp.read_text(encoding="utf-8"))
    if e.get("scenario") == old_name:
        e["scenario"] = stem
    exp_p.write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
    # 只拷这个 scenario 用到的素材（同一次运行的用例共用 runs/<id>/assets）
    for name in sorted(set(re.findall(r"\$\{asset\.([^}]+)\}", text))):
        s_file, d_file = src.parent / "assets" / name, out_dir / "assets" / name
        if not s_file.exists():
            sys.exit(f"scenario 用到的素材 {name} 不在 {s_file.parent}")
        if d_file.exists() and d_file.read_bytes() != s_file.read_bytes() and not a.force:
            sys.exit(f"{d_file.relative_to(qa)} 已经有一个不一样的同名素材（别的录制在用）：改个名字重录，或确认后加 --force")
        d_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(s_file, d_file)
    case_file = qa / st["case"]
    case = yaml.safe_load(case_file.read_text(encoding="utf-8")) or {}
    csteps = [s for s in case.get("steps") or [] if isinstance(s, dict)]
    segs = [s.get("id") for s in (yaml.safe_load(text) or {}).get("segments") or []]
    rec = {"case": st["case"], "case_hash": case_hash(case_file), "recorded_from": f"run {a.run}（AI 执行，核对通过）",
           "role": case.get("role") if isinstance(case.get("role"), str) else (case.get("role") or [None])[0],
           "driver": "arcsite-mcp", "script": yaml_p.name,
           "steps": [{"id": sid, **({"do": csteps[int(sid[1:]) - 1].get("do")} if re.fullmatch(r"s\d+", sid) and int(sid[1:]) <= len(csteps) else {})}
                     for sid in segs]}
    json_p.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"写好了 {json_p.relative_to(qa)}、{yaml_p.name}、{exp_p.name}（段：{', '.join(segs)}）")
    print(f"再跑：{qa_common.cmd('cases.py')} lint {json_p.relative_to(qa)}，然后 {qa_common.cmd('replay.py')} {json_p.relative_to(qa)} --verify")
    return 0


# ---------- 回放 ----------

def replay_case(qa: Path, cfg: dict, rec: dict, rec_path: Path, rd: Path, run_id: str, test_id: str, timeout: int) -> dict:
    """另起一个 MCP 服务跑 scenario_run，返回和别的回放一样的结果：verdict、detail、steps。"""
    script = rec_path.parent / str(rec.get("script") or "")
    ids = [s.get("id") for s in rec.get("steps") or [] if isinstance(s, dict)]
    if not rec.get("script") or not script.exists():
        return {"verdict": "error", "detail": f"录制的 script 不存在：{script.name}", "steps": [], "cleanup": []}
    try:
        info = load_case(qa, cfg, rec["case"])
        cmd = server_cmd(cfg, info["device"], rd / f"{test_id}-mcp")
    except ArcsiteError as e:
        return {"verdict": "env", "detail": str(e), "steps": [], "cleanup": []}
    if live_sessions():
        return {"verdict": "env", "detail": "有 arcsite.py 的会话还开着 App：先 close 它再回放", "steps": [], "cleanup": []}
    with open(rd / f"{test_id}-mcp.log", "a", encoding="utf-8") as err:
        mcp = MCP(cmd, stderr=err)
    killed = threading.Event()

    def kill() -> None:  # 回放超时：停掉 MCP 服务，读结果的那一边就会返回
        killed.set()
        try:
            os.killpg(mcp.p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    timer = threading.Timer(max(timeout, 60) + 60, kill)
    timer.start()
    rep, report, app, text, verdict_word, evidence_files = None, {}, None, "", None, []
    try:
        is_err, text, _ = mcp.call("scenario_run", {"file": str(script)})
        (rd / f"{test_id}.replay.txt").write_text(text, encoding="utf-8")
        m = APP_ID_RE.search(text)
        app = m.group(1) if m else None
        rep = re.search(r"Report: (/.+?report\.md)\s*$", text, re.M)
        if rep and Path(rep.group(1)).with_name("report.json").exists():
            report = json.loads(Path(rep.group(1)).with_name("report.json").read_text(encoding="utf-8"))
        verdict_word = report.get("verdict") or (re.search(r"\b(PASS|FAIL|CANNOT RUN|NOT RUN)\b", text) or [None, None])[1]
        if verdict_word != "PASS" and app:
            try:  # 停下时的样子
                tree = mcp.call("ui_tree_snapshot", {"appId": app})[1]
                (rd / f"{test_id}-end.ui.txt").write_text(tree, encoding="utf-8")
                evidence_files.append(f"{test_id}-end.ui.txt")
                if "route: /canvas" in tree:
                    dp = mcp.call("drawing_page_state", {"appId": app})[1]
                    (rd / f"{test_id}-end.drawing.txt").write_text(dp, encoding="utf-8")
                    evidence_files.append(f"{test_id}-end.drawing.txt")
                shot = mcp.call("app_screenshot", {"appId": app, "scale": 0.5})[1]
                sm = SAVED_RE.search(shot)
                if sm and Path(sm.group(1)).exists():
                    shutil.copy(sm.group(1), rd / f"{test_id}-end.png")
                    evidence_files.insert(0, f"{test_id}-end.png")
            except Exception:
                pass
        if app:
            mcp.call("app_close", {"appId": app})
    except ArcsiteError as e:
        if not verdict_word:
            text = text or str(e)
            verdict_word = "TIMEOUT" if killed.is_set() else "ERROR"
    finally:
        timer.cancel()
        mcp.close()
    if verdict_word in ("TIMEOUT", "ERROR"):
        detail = (f"回放超时（{max(timeout, 60) + 60}s），停掉了 MCP 服务；App 可能还开着，关掉再跑" if verdict_word == "TIMEOUT"
                  else f"回放出错：{text[:300]}")
        return {"verdict": "error", "detail": detail, "cleanup": [],
                "steps": [{"id": ids[0], "verdict": "error", "detail": detail}] + [{"id": i, "verdict": "untested"} for i in ids[1:]] if ids else []}
    if rep:
        evidence_files.append(rep.group(1))
    if verdict_word == "PASS":
        return {"verdict": "pass", "detail": None, "cleanup": [],
                "steps": [{"id": i, "verdict": "pass", **({"evidence": evidence_files} if i == ids[-1] else {})} for i in ids]}
    failed = next((s for s in report.get("steps") or [] if s.get("status") not in ("PASS", None)), {})
    stopped = re.search(r"Stopped at .+? (\S+#\S+) \(", text)
    fstep = failed.get("step") or (stopped.group(1) if stopped else "")
    seg = fstep.split("#")[0] if fstep else None
    head = next((l for l in text.splitlines() if re.match(r"(\[.*\])?\s*(FAIL|CANNOT RUN|NOT RUN)", l)), text.splitlines()[0] if text else "")
    kind = re.search(r"Kind: (.+)", text)
    tool = re.search(r"Stopped at .+? \S+#\S+ \((\w+)\)", text)
    # 报告里 Step: 后面以 "- " 开头的几行是不符合的检查（预期什么、实际什么）
    after = text.split("\nStep: ", 1)[1] if "\nStep: " in text else ""
    diffs = [l[2:].strip() for l in after.splitlines()[1:6] if l.startswith("- ")]
    why = "；".join(diffs[:2]) or (kind.group(1).strip() if kind else head.strip())
    detail = f"{fstep}{f'（{tool.group(1)}）' if tool else ''}：{why[:400]}"
    if fstep.endswith("#start"):  # App 没起来：环境问题，不判产品
        verdict = "env"
        detail += "（App 没起来：同一台机器上是不是还开着一个 ArcSite，比如 arcsite.py 的会话没 close；或者 -m 的包坏了）"
    elif verdict_word == "FAIL":
        verdict = "fail"
    elif verdict_word == "CANNOT RUN" and kind and "could not be set" in kind.group(1):
        verdict = "env"
    else:
        verdict = "error"
    steps, seen = [], False
    for i in ids:
        if i == seg:
            steps.append({"id": i, "verdict": verdict, "detail": detail, "evidence": evidence_files})
            seen = True
        else:
            steps.append({"id": i, "verdict": "untested" if seen else "pass"})
    if not seen and ids:  # 没对上段（比如启动就失败了）：记在第一步
        steps = [{"id": ids[0], "verdict": verdict, "detail": detail, "evidence": evidence_files}] + \
                [{"id": i, "verdict": "untested"} for i in ids[1:]]
    return {"verdict": verdict, "detail": detail, "steps": steps, "cleanup": [],
            "unverified": sum(1 for x in steps if x["verdict"] == "untested")}


def cmd_check(qa: Path, cfg: dict) -> int:
    """给 doctor.py 用：每行「ok|warn|fail<TAB>说明<TAB>下一步」。"""
    lines = []
    try:
        s = server_path(cfg)
        v = subprocess.run([s, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
        lines.append(("ok", f"ArcSite agent MCP {v or s}", ""))
    except ArcsiteError as e:
        lines.append(("fail", str(e), ""))
    used = {(t or {}).get("device") for t in (cfg.get("targets") or {}).values() if (t or {}).get("platform") == "app"}
    for dev in DEVICES:
        d = conf(cfg).get(dev)
        if not d:
            if dev in used:
                lines.append(("fail", f"有 {dev} 的被测功能，但 config.yaml 没有 arcsite_mcp.{dev}", "写 app（macOS/Windows）或 apk、device（Android）"))
            continue
        if dev in ("macos", "windows"):
            app = os.path.expanduser(str(d.get("app") or ""))
            lines.append(("ok", f"{dev} 的 App {app}", "") if app and Path(app).exists() else
                         ("fail" if dev in used else "warn", f"arcsite_mcp.{dev}.app 不存在：{app}", "用 -m 编一个（ar-build.sh -m），路径写进来"))
    for st, msg, nxt in lines:
        print(f"{st}\t{msg}\t{nxt}")
    return 0 if all(s != "fail" for s, _, _ in lines) else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    d = sub.add_parser("_daemon"); d.add_argument("--sock", required=True); d.add_argument("--log", required=True); d.add_argument("--server-cmd", required=True)
    o = sub.add_parser("open"); o.add_argument("case")
    t = sub.add_parser("tools"); t.add_argument("--run"); t.add_argument("--test")
    c = sub.add_parser("call"); c.add_argument("tool"); c.add_argument("args", nargs="?", default="{}")
    for name in ("begin", "end"):
        p = sub.add_parser(name); p.add_argument("step")
        if name == "end":
            p.add_argument("--settle-ms", type=int, default=10000)
    cl = sub.add_parser("close"); cl.add_argument("--no-save", action="store_true")
    sv = sub.add_parser("save"); sv.add_argument("--drop"); sv.add_argument("--replace"); sv.add_argument("--preview", action="store_true")
    pr = sub.add_parser("promote"); pr.add_argument("--to", required=True); pr.add_argument("--force", action="store_true")
    for p in (o, c, sub.choices["begin"], sub.choices["end"], cl, sv, pr):
        p.add_argument("--run", required=True); p.add_argument("--test", required=True)
    a = ap.parse_args()
    if a.cmd == "_daemon":
        run_daemon(json.loads(a.server_cmd), a.sock, a.log)
        return
    qa = qa_common.project()
    cfg = qa_common.config(qa)
    fn = {"check": lambda: cmd_check(qa, cfg), "open": lambda: cmd_open(qa, cfg, a), "tools": lambda: cmd_tools(qa, cfg, a),
          "call": lambda: cmd_call(qa, cfg, a), "begin": lambda: cmd_begin(qa, cfg, a), "end": lambda: cmd_end(qa, cfg, a),
          "close": lambda: cmd_close(qa, cfg, a), "save": lambda: cmd_save(qa, cfg, a), "promote": lambda: cmd_promote(qa, cfg, a)}[a.cmd]
    try:
        sys.exit(fn())
    except ArcsiteError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
