#!/usr/bin/env python3
"""qa-agent：App 用例的请求代理（mitmproxy）。App 里 WebView 网页的请求，agent-device 拿不到，走这个代理就能：
  1）留证据：每个请求的方法、地址、状态码、请求体、返回，device.py end 按步骤写进 network.json；
  2）mock：用例写了 mock 的，命中的请求直接回假数据，AI 执行和 agent-device 回放都一样生效。

只有 config.yaml 里 agent_device.proxy.hosts 的域名（含子域名）走代理：在 Mac 当前的网络上设一个 PAC，其余流量直连。
iOS 模拟器用 Mac 的网络设置，所以模拟器里的 App 和 WebView 都走它；mitmproxy 的根证书在起代理时装进模拟器。
代理跟着用例走：device.py open 起、close 停；replay.py 回放 App 录制时每条前起、后停。一般不用手动调，除了：

  python3 ~/.claude/skills/qa-agent/scripts/proxy.py status   代理在不在跑、给谁用、Mac 现在的代理设置
  python3 ~/.claude/skills/qa-agent/scripts/proxy.py stop     停掉代理、还原 Mac 的代理设置（会话没 close、中途崩了时用）
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402

HOME = Path.home() / ".qa-agent"
STATE = HOME / "proxy.json"                    # 整台 Mac 只有一份：PAC 是系统设置
CA = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"
ADDON = qa_common.ENGINE / "executors" / "agent-device" / "proxy_addon.py"
DEFAULT_PORT = 8899                            # PAC 用 port + 1


class ProxyError(Exception):
    pass


# ---------- 配置 ----------

def conf(cfg: dict) -> dict | None:
    """config.yaml 的 agent_device.proxy；没写 hosts 就是没开。
      agent_device:
        proxy:
          hosts: [api.example.com]   # 只有这些域名（含子域名）走代理
          port: 8899                 # 可选，PAC 用 port + 1
          network_service: Wi-Fi     # 可选，默认取默认路由所在的网络
          skip_user_agents: ["Chrome/"]   # 可选，User-Agent 带这些片段的连接原样放行（默认：Mac 上的 Chrome 系浏览器，ego 也是）
    """
    c = (cfg.get("agent_device") or {}).get("proxy") or {}
    hosts = [str(h).strip() for h in (c.get("hosts") or []) if str(h).strip()]
    if not hosts:
        return None
    port = int(c.get("port") or DEFAULT_PORT)
    skip = c.get("skip_user_agents")
    return {"hosts": hosts, "port": port, "pac_port": port + 1, "service": c.get("network_service"),
            "skip_ua": ["Chrome/"] if skip is None else [str(x) for x in skip]}


def sh(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


# ---------- Mac 的网络设置 ----------

def network_service(c: dict) -> str:
    if c.get("service"):
        return str(c["service"])
    r = sh(["route", "-n", "get", "default"])
    m = re.search(r"interface:\s*(\S+)", r.stdout)
    if not m:
        raise ProxyError("找不到默认网络：config.yaml 的 agent_device.proxy 写上 network_service（networksetup -listallnetworkservices 里的名字）")
    iface = m.group(1)
    order = sh(["networksetup", "-listnetworkserviceorder"]).stdout.splitlines()
    for i, line in enumerate(order):
        if f"Device: {iface})" in line and i > 0:
            name = re.sub(r"^\(\d+\)\s*", "", order[i - 1]).strip()
            if name:
                return name
    raise ProxyError(f"默认网络走的是 {iface}（VPN 之类），对不上网络服务：config.yaml 的 agent_device.proxy 写上 network_service")


def _kv(text: str) -> dict:
    return {k.strip(): v.strip() for k, _, v in (l.partition(":") for l in text.splitlines()) if k.strip()}


def sys_proxy(service: str) -> dict:
    pac = _kv(sh(["networksetup", "-getautoproxyurl", service]).stdout)
    web = _kv(sh(["networksetup", "-getwebproxy", service]).stdout)
    sec = _kv(sh(["networksetup", "-getsecurewebproxy", service]).stdout)
    url = pac.get("URL")
    return {"pac_url": None if url in (None, "(null)", "") else url, "pac_on": pac.get("Enabled") == "Yes",
            "web_on": web.get("Enabled") == "Yes", "secure_on": sec.get("Enabled") == "Yes"}


def ours(url: str | None, pac_port: int) -> bool:
    return bool(url) and url.startswith(f"http://127.0.0.1:{pac_port}/")


def restore(service: str, prev: dict) -> None:
    """还原成起代理前的样子（原来存着的 PAC 地址也写回去）。还原不了抛 ProxyError，状态文件留着好再试。"""
    if prev.get("pac_url"):
        sh(["networksetup", "-setautoproxyurl", service, prev["pac_url"]])  # 这一步会打开开关，下面按原样关
    if not prev.get("pac_on"):
        sh(["networksetup", "-setautoproxystate", service, "off"])
    now = sys_proxy(service)
    if now["pac_on"] != bool(prev.get("pac_on")) or (prev.get("pac_url") and now["pac_url"] != prev["pac_url"]):
        raise ProxyError(f"「{service}」的代理设置没还原成功（现在 {now}，应该是 {prev}）：到系统设置 → 网络 → {service} → "
                         f"代理里关掉「自动代理配置」，再跑 {qa_common.cmd('proxy.py')} stop")


# ---------- 模拟器和证书 ----------

def simulator(device: str) -> dict | None:
    """device（模拟器名或 UDID）→ 模拟器；不是模拟器（真机）返回 None。同名的优先已启动的。"""
    r = sh(["xcrun", "simctl", "list", "devices", "--json"], timeout=60)
    try:
        groups = json.loads(r.stdout).get("devices") or {}
    except json.JSONDecodeError:
        return None
    found = [d for ds in groups.values() for d in ds if d.get("isAvailable", True) and device in (d.get("udid"), d.get("name"))]
    found.sort(key=lambda d: d.get("state") != "Booted")
    return found[0] if found else None


def ensure_ca(sim: dict) -> None:
    udid = sim["udid"]
    if sim.get("state") != "Booted":
        sh(["xcrun", "simctl", "boot", udid], timeout=120)
        sh(["xcrun", "simctl", "bootstatus", udid], timeout=300)
    r = sh(["xcrun", "simctl", "keychain", udid, "add-root-cert", str(CA)], timeout=60)
    if r.returncode != 0 and "duplicate" not in (r.stderr + r.stdout).lower():
        raise ProxyError(f"根证书装不进模拟器 {sim.get('name')}：{(r.stderr or r.stdout).strip()[-300:]}")


# ---------- 进程和状态 ----------

def alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:  # 本进程起的 mitmdump 退出后是僵尸进程，kill(pid, 0) 仍然成功：先收掉
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def is_ours(pid: int | None) -> bool:
    """pid 还是我们起的 mitmdump（重启后 pid 可能被别的进程用了，不能按 pid 去杀）。"""
    if not alive(pid):
        return False
    cmdline = sh(["ps", "-o", "command=", "-p", str(pid)]).stdout
    return "mitmdump" in cmdline and str(ADDON) in cmdline


def read_state() -> dict | None:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def port_free(port: int) -> bool:
    with socket.socket() as s:
        # 和 mitmdump、PAC 服务一样带 SO_REUSEADDR：上一条用例刚关的连接（TIME_WAIT）不算占用
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def stop() -> dict | None:
    """停掉代理、还原 Mac 的代理设置。返回停掉的那份状态；没在跑返回 None。"""
    st = read_state()
    if not st:
        return None
    pid = st.get("pid")
    if is_ours(pid):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pid, sig)  # 起的时候 start_new_session，进程组号就是 pid
            except (ProcessLookupError, PermissionError):
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            for _ in range(50):
                if not alive(pid):
                    break
                time.sleep(0.1)
            else:
                continue
            break
    restore(st["service"], st.get("prev") or {})
    STATE.unlink(missing_ok=True)
    return st


def start(qa: Path, cfg: dict, rd: Path, test: str, device: str, rules: list[dict]) -> dict:
    """为一条用例起代理：写规则、起 mitmdump、装根证书、设 PAC。返回状态（也写进 ~/.qa-agent/proxy.json）。"""
    c = conf(cfg)
    if not c:
        raise ProxyError("config.yaml 的 agent_device.proxy 没写 hosts（被测接口和网页的域名）")
    if not shutil.which("mitmdump"):
        raise ProxyError("没装 mitmproxy：brew install mitmproxy")
    sim = simulator(device)
    if not sim:
        raise ProxyError(f"{device} 不是模拟器：真机的代理和证书还不支持")
    old = read_state()
    if old:
        if is_ours(old.get("pid")) and (old.get("project"), old.get("run"), old.get("test")) != (str(qa), rd.name, test):
            raise ProxyError(f"代理正在给 {old.get('project')} 的 {old.get('run')}/{old.get('test')} 用（pid {old.get('pid')}）："
                             f"等它结束；确定没人在用了再跑 {qa_common.cmd('proxy.py')} stop")
        stop()  # 自己上次没停的，或进程已经没了：先还原
    service = network_service(c)
    prev = sys_proxy(service)
    if ours(prev["pac_url"], c["pac_port"]):  # 上次崩了留下的，当作没设
        prev = {**prev, "pac_on": False, "pac_url": None}
    if prev["pac_on"] or prev["web_on"] or prev["secure_on"]:
        raise ProxyError(f"这台 Mac 的「{service}」已经设了代理（{prev}）：qa-agent 的代理会顶掉它。先关掉，"
                         "或在 config.yaml 的 agent_device.proxy 写 network_service 换一个网络")
    for p in (c["port"], c["pac_port"]):
        if not port_free(p):
            raise ProxyError(f"端口 {p} 被占了：config.yaml 的 agent_device.proxy 写 port 换一个")
    rules_file, log_file, out_file = rd / f"{test}-proxy-rules.json", rd / f"{test}-proxy.ndjson", rd / f"{test}-proxy.log"
    rules_file.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
    log_file.write_text("", encoding="utf-8")
    args = ["mitmdump", "-s", str(ADDON), "--listen-host", "127.0.0.1", "--listen-port", str(c["port"]),
            "--set", "connection_strategy=lazy", "--set", f"qa_rules={rules_file}", "--set", f"qa_log={log_file}",
            "--set", f"qa_hosts={','.join(c['hosts'])}", "--set", f"qa_pac_port={c['pac_port']}",
            "--set", f"qa_skip_ua={','.join(c['skip_ua'])}"]
    with open(out_file, "w", encoding="utf-8") as out:
        proc = subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                                env={**os.environ, "PYTHONUNBUFFERED": "1"})
    # 起了进程就写状态：之后哪一步出错、被 Ctrl-C，stop() 都找得到它
    st = {"pid": proc.pid, "project": str(qa), "run": rd.name, "test": test, "service": service, "prev": prev,
          "port": c["port"], "pac_port": c["pac_port"], "hosts": c["hosts"], "device": sim["udid"],
          "rules": str(rules_file), "log": str(log_file), "started_ts": time.time()}
    HOME.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    pac = f"http://127.0.0.1:{c['pac_port']}/proxy.pac"
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 不走环境变量里的 http_proxy
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise ProxyError(f"mitmdump 退出了：{out_file.read_text(encoding='utf-8')[-500:]}")
            try:
                if direct.open(pac, timeout=1).status == 200 and not port_free(c["port"]):
                    break
            except Exception:
                pass
            time.sleep(0.1)
        else:
            raise ProxyError(f"mitmdump 10 秒内没起来，看 {out_file}")
        ensure_ca(sim)  # mitmdump 第一次启动才生成根证书，所以放在起进程之后
        # URL 带上时间：hosts 改了也不会用到系统缓存的旧 PAC
        r = sh(["networksetup", "-setautoproxyurl", service, f"{pac}?t={int(time.time())}"])
        if r.returncode != 0:
            raise ProxyError(f"设不了「{service}」的 PAC：{(r.stderr or r.stdout).strip()}")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        try:
            stop()
        except ProxyError as e:
            print(e, file=sys.stderr)
        raise
    return st


# ---------- 读记录 ----------

def records(log: str | Path, t0: float = 0, t1: float | None = None) -> tuple[list[dict], list[dict]]:
    """代理记录里 [t0, t1] 的请求（和 Web 的 network.json 同样的字段，另加 source: proxy）和 TLS 失败。"""
    reqs, tls = [], []
    p = Path(log)
    if not p.exists():
        return reqs, tls
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = e.get("ts") or 0
        if ts < t0 or (t1 is not None and ts > t1):
            continue
        if "tls_failed" in e:
            tls.append({"host": e.get("tls_failed") or "（没有 SNI）", "detail": e.get("failed")})
            continue
        r = {k: e.get(k) for k in ("url", "method", "postData", "status", "body")}
        if e.get("mocked"):
            r["mocked"] = e["mocked"]
        if e.get("failed"):
            r["failed"] = e["failed"]
        reqs.append({**r, "source": "proxy"})
    return reqs, tls


def tls_blocked(reqs: list[dict], tls: list[dict]) -> list[str]:
    """TLS 握手失败、而且同一段时间里一次成功的请求都没有的域名：请求根本没发出去（多半是设备不信任证书）。
    有过成功请求的域名，偶尔的握手中断（App 重启时断开之类）不算。"""
    ok = {urlsplit(r.get("url") or "").hostname for r in reqs if r.get("status") is not None and not r.get("failed")}
    return sorted({t["host"] for t in tls} - ok)


def summary(log: str | Path, rules: list[dict]) -> dict:
    """整条用例：每条假数据规则命中几次、没用到的规则、TLS 失败的域名。"""
    reqs, tls = records(log)
    hits: dict[str, int] = {}
    for r in reqs:
        if r.get("mocked") and not str(r["mocked"]).endswith("（预检）"):
            hits[r["mocked"]] = hits.get(r["mocked"], 0) + 1
    names = [str(r.get("name") or r.get("url")) for r in rules]
    return {"requests": len(reqs), "mocked": hits, "unused": [n for n in names if n not in hits],
            "tls_failed": tls_blocked(reqs, tls)}


TLS_HINT = ("TLS 握手失败、一次成功的请求都没有：多半是设备不信任代理的根证书（也可能是 App 对这个域名做了证书校验），"
            "请求没发出去，是环境问题，不判产品。重跑 open 会重装证书；做了证书校验的域名从 agent_device.proxy.hosts 去掉")


def explain(s: dict) -> list[str]:
    out = []
    if s.get("mocked"):
        out.append("假数据命中：" + "、".join(f"{k} ×{v}" for k, v in s["mocked"].items()))
    if s.get("unused") and not s.get("tls_failed"):  # 证书不被信任时请求本来就没到代理，不算规则没用到
        out.append(f"没用到的假数据规则：{'、'.join(s['unused'])}（接口地址变了，或用例没走到；这条用例可能打的是真接口）")
    if s.get("tls_failed"):
        out.append(f"{'、'.join(s['tls_failed'])}：{TLS_HINT}")
    return out


# ---------- 命令行 ----------

def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["status", "stop"])
    a = ap.parse_args()
    st = read_state()
    if a.cmd == "stop":
        if not st:
            print("代理没在跑")
            return
        try:
            stop()
        except ProxyError as e:
            sys.exit(str(e))
        print(f"已停：{st.get('project')} 的 {st.get('run')}/{st.get('test')}；「{st['service']}」的代理设置已还原")
        return
    if not st:
        print("代理没在跑")
    else:
        state = "在跑" if is_ours(st.get("pid")) else "进程已经没了（PAC 可能还开着：跑 stop 还原）"
        print(f"代理{state}：pid {st.get('pid')}，{st.get('project')} 的 {st.get('run')}/{st.get('test')}，"
              f"域名 {', '.join(st.get('hosts') or [])}，网络「{st.get('service')}」")
    qa = qa_common.find_project()
    try:
        c = conf(qa_common.config(qa)) if qa else None
    except SystemExit:
        c = None
    svc = (st or {}).get("service") or (network_service(c) if c else None)
    if svc:
        print(f"「{svc}」现在的代理设置：{sys_proxy(svc)}")


if __name__ == "__main__":
    main()
