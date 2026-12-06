#!/usr/bin/env python3
"""qa-agent：iOS 等设备上的 App 用例，用 agent-device 执行时的取证。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/device.py check                     agent-device、设备、被测 App 是否就绪（doctor.py 也会调）
  python3 ~/.claude/skills/qa-agent/scripts/device.py open <用例> --run <id> --test t1 [--keep-state]
        为这条用例开一个会话：配了 agent_device.proxy 的先起代理（用例的 mock 在这里生效，见 scripts/proxy.py），
        再启动 App（默认先结束旧进程，--keep-state 保留）、有 link 就打开、开始收 App 日志、录下操作（.ad）
  python3 ~/.claude/skills/qa-agent/scripts/device.py begin s3 --run <id> --test t1   每一步操作前
  python3 ~/.claude/skills/qa-agent/scripts/device.py end s3 --run <id> --test t1     每一步操作后：等界面停下来，再取证
  python3 ~/.claude/skills/qa-agent/scripts/device.py close --run <id> --test t1      用例结束（失败了也要跑）：关会话、停代理，写出这次录的 .ad
  python3 ~/.claude/skills/qa-agent/scripts/device.py login --role <角色> [--device ios]
        用测试账号登录 App（按 config.yaml 的 agent_device.login 填账号密码；密码从 accounts.local.md 读，不打印、不进录制）。
        在 open 之前跑：登录态留在设备上，之后的用例会话直接用；已登录着别人时先按 logout 退出
  python3 ~/.claude/skills/qa-agent/scripts/device.py promote --run <id> --test t1 --to replays/app/<功能>/<用例文件名>
        核对通过后存成录制（JSON + .ad），每一步开头标好 # qa-step

open 打印这条用例的命令前缀（带 --session），中间的操作由 AI 直接用 agent-device 做，比如
  agent-device press @e3 --settle --session qa-20261130-01-xt-t1

end 留下的文件（runs/<id>/ 下，和 Web 的取证同名同义）：
  t1-s3.png            截图
  t1-s3.ui.txt         界面的无障碍树（WebView 里的网页内容也在里面）
  t1-s3.state.json     等待结果（settle）、前台 App、系统弹窗、看得见的文字、输入框和它的值、按钮
  t1-s3.network.json   这一步的请求，一个请求一条，source 说明来源：
                       proxy —— 走代理的（WebView 里网页的请求在这里）：url、method、status、postData、body，假数据的带 mocked；
                       app-log —— App 日志里解析出的：url、method、status、log（对应的原始日志行）。
                       没配代理时只有 app-log，WebView 的请求不在（见 executors/agent-device/README.md）
  t1-s3.log            这一步的 App 日志（begin 到 end 之间；太长时只留头尾和带网址的行，完整日志的路径在 state.json 的 log_file）
open 另外留下第一屏 t1-s0.png、t1-s0.ui.txt（核对账号、当第一步的操作前），走代理时还有 t1-s0.network.json（启动时的请求）。
走代理时 runs/<id>/ 下还有 t1-proxy.ndjson（整条用例经过代理的请求）、t1-proxy-rules.json（假数据规则）、t1-proxy.log（mitmdump 的输出）。
t1.device.json 记会话信息和每一步的 begin / end；recorded_before 是这一步开始前这次会话已经录进 .ad 的命令条数（open 算第 1 条），
promote 靠它标 # qa-step。同名会话的事件文件会接着上次写，所以 open 时记下 recorded_at_open，按它扣掉以前的。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import proxy  # noqa: E402
import qa_common  # noqa: E402

try:
    import yaml
except ImportError:
    sys.exit("需要 PyYAML：python3 -m pip install pyyaml")

DEFAULT_CMD = ["agent-device"]
LOG_LINES = 400          # 一步最多留多少行 App 日志
URL_RE = re.compile(r"https?://")
TEXT_ITEMS = 200         # state.json 里最多留多少段文字


# ---------- 配置 ----------

def ad_conf(cfg: dict) -> dict:
    """config.yaml 的 agent_device：
      agent_device:
        command: [agent-device]            # 可选：封装了 agent-device 的入口
        ios: { device: "iPhone 15", app: com.example.app }   # 模拟器名或 UDID；被测 App 的 bundle id
        login:                             # 可选：App 登录页的选择器，device.py login 按它登录测试账号
          email: 'label="Email" editable=true'
          password: 'label="Password" editable=true'
          submit: 'label="Log In"'
          logged_in: 'label="Projects"'    # 可选：登录成功后出现的元素
          to_login: ['label="Log In"']     # 可选：启动后先到欢迎页的，依次点这些进登录页
          after_submit: ['label="Test"']             # 可选：点登录后可能弹出的选择（比如测试包选服务器），出现才点
          logout: ['label="Settings"', 'label="Log Out"']   # 可选：已登录着别人时，依次点这些退出
    """
    return cfg.get("agent_device") or {}


UDID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{12,}$")


def device_args(value: str) -> list[str]:
    """agent-device 的 --device 只认设备名，UDID 要用 --udid。"""
    return ["--udid", value] if UDID_RE.match(value) else ["--device", value]


def ad_cmd(cfg: dict) -> list[str]:
    c = ad_conf(cfg).get("command") or DEFAULT_CMD
    return [str(x) for x in (c if isinstance(c, list) else str(c).split())]


def platforms(cfg: dict) -> dict[str, dict]:
    return {k: v for k, v in ad_conf(cfg).items() if k not in ("command", "proxy", "login") and isinstance(v, dict)}


def call(cfg: dict, args: list[str], session: str | None = None, timeout: int = 120) -> tuple[bool, dict, str]:
    """跑一条 agent-device 命令（--json）。返回 (成功, data 或 error, 原始输出)。"""
    full = ad_cmd(cfg) + args + ["--json"] + (["--session", session] if session else [])
    try:
        p = subprocess.run(full, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return False, {"message": f"找不到命令 {full[0]}"}, ""
    except subprocess.TimeoutExpired:
        return False, {"message": f"超时（{timeout}s）：{' '.join(args)}"}, ""
    raw = p.stdout.strip() or p.stderr.strip()
    try:
        out = json.loads(p.stdout)
    except json.JSONDecodeError:
        return p.returncode == 0, {"message": raw[-500:]}, raw
    if out.get("success"):
        return True, out.get("data") or {}, raw
    return False, out.get("error") or {"message": raw[-500:]}, raw


# ---------- 用例和会话 ----------

class DeviceError(Exception):
    pass


def load_case(qa: Path, cfg: dict, path: str) -> dict:
    """用例 → 平台、设备、App、deep link。配置不全时抛 DeviceError。"""
    p = Path(path)
    p = p if p.is_absolute() else (p.resolve() if p.exists() else qa / path)
    if not p.exists():
        raise DeviceError(f"找不到用例 {path}")
    case = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    target = (cfg.get("targets") or {}).get(case.get("target")) or {}
    dev = case.get("device") or target.get("device")
    if case.get("platform") != "app" or not dev:
        raise DeviceError(f"{path} 不是 App 用例（要 platform: app 和 device）")
    conf = platforms(cfg).get(dev)
    if not conf:
        raise DeviceError(f"config.yaml 的 agent_device 里没有 {dev}：写上 device（模拟器名或 UDID）和 app（bundle id）")
    app = target.get("app") or conf.get("app")
    if not app or not conf.get("device"):
        raise DeviceError(f"config.yaml 的 agent_device.{dev} 要有 device 和 app")
    return {"file": str(p.relative_to(qa)) if p.is_relative_to(qa) else str(p), "path": str(p), "platform": dev,
            "device": str(conf["device"]), "app": str(app), "link": target.get("link"), "mock": bool(case.get("mock"))}


# ---------- 代理（WebView 请求的证据和 mock，见 scripts/proxy.py） ----------

def proxy_plan(cfg: dict, info: dict) -> tuple[bool, str | None]:
    """这条用例要不要走代理。返回 (走不走, 不走的原因)；有 mock 却走不了时抛 DeviceError。"""
    if not proxy.conf(cfg):
        if info["mock"]:
            raise DeviceError("用例写了 mock，但 config.yaml 的 agent_device.proxy 没写 hosts（被测接口和网页的域名）")
        return False, None
    if not proxy.simulator(info["device"]):
        if info["mock"]:
            raise DeviceError(f"用例写了 mock，但 {info['device']} 不是模拟器：真机的代理和证书还不支持")
        return False, f"{info['device']} 是真机，不走代理：WebView 的请求没有证据"
    return True, None


def case_rules(info: dict) -> list[dict]:
    if not info["mock"]:
        return []
    import mock  # 读用例的 mock（假数据文件、patch），生成规则
    return mock.rules_of(Path(info["path"]))


def proxy_start(qa: Path, cfg: dict, rd: Path, test: str, info: dict) -> dict:
    """起代理，返回记进会话状态的那部分；起不来抛 DeviceError。"""
    try:
        rules = case_rules(info)
    except SystemExit as e:  # mock.py 读假数据文件出错时是 sys.exit
        raise DeviceError(f"用例的 mock 读不了：{e}") from e
    try:
        st = proxy.start(qa, cfg, rd, test, info["device"], rules)
    except proxy.ProxyError as e:
        raise DeviceError(f"代理没起来：{e}") from e
    return {"log": Path(st["log"]).name, "rules": rules, "started_ts": st["started_ts"]}


def proxy_stop(qa: Path, rd: Path, test: str, px: dict) -> dict:
    """停代理（只停这条用例起的），返回整条用例的汇总：命中的假数据规则、没用到的、请求没发出去的域名。
    Mac 的代理设置还原不了时抛 DeviceError（状态留着，proxy.py stop 可以再试）。"""
    cur = proxy.read_state() or {}
    if (cur.get("project"), cur.get("run"), cur.get("test")) == (str(qa), rd.name, test):
        try:
            proxy.stop()
        except proxy.ProxyError as e:
            raise DeviceError(str(e)) from e
    return proxy.summary(rd / px["log"], px.get("rules") or [])


def run_dir(qa: Path, cfg: dict, rid: str) -> Path:
    d = qa / (cfg.get("runs_dir") or "runs") / rid
    if not d.exists():
        sys.exit(f"没有 {d}：运行编号用 qa.py run-id 领")
    return d


def session_name(rid: str, test: str) -> str:
    return f"qa-{rid}-{test}"


def state_path(rd: Path, test: str) -> Path:
    return rd / f"{test}.device.json"


def load_state(rd: Path, test: str) -> dict:
    p = state_path(rd, test)
    if not p.exists():
        sys.exit(f"{test} 还没开会话：先跑 device.py open")
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(rd: Path, test: str, st: dict) -> None:
    state_path(rd, test).write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="milliseconds")


# ---------- 读无障碍树 ----------

FIELD_TYPES = ("textfield", "securetextfield", "textview", "searchfield", "edittext", "textarea", "combobox")
BUTTON_TYPES = ("button", "link", "switch", "checkbox", "toggle", "menuitem", "tab", "cell")


def nodes_of(data: dict) -> list[dict]:
    for k in ("nodes", "elements", "tree"):
        if isinstance(data.get(k), list):
            return data[k]
    snap = data.get("snapshot")
    if isinstance(snap, dict):
        return nodes_of(snap)
    return []


def kind(n: dict) -> str:
    return str(n.get("type") or n.get("role") or "").lower().replace("xcuielementtype", "")


NOISE_RE = re.compile(r"(vertical|horizontal) scroll bar|^\d{1,3}%$", re.I)


def invisible(n: dict) -> bool:
    r = n.get("rect") or {}
    return isinstance(r, dict) and ("width" in r or "height" in r) and (not r.get("width") or not r.get("height"))


def summarize(nodes: list[dict]) -> dict:
    """看得见的文字、输入框（值为空写 ""）、按钮。滚动条、面积为 0 的节点（如网页里 role=status 的区域名）不算。"""
    texts, fields, buttons, seen = [], [], [], set()
    web = False
    for n in nodes:
        k = kind(n)
        label = str(n.get("label") or "").strip()
        value = n.get("value")
        if "webview" in k or "webarea" in k:
            web = True
        if k == "other" and (NOISE_RE.search(label) or NOISE_RE.search(str(value or "")) or invisible(n)):
            continue
        if any(t in k for t in FIELD_TYPES):
            fields.append({"label": label or n.get("identifier") or "", "kind": k, "value": "" if value is None else value,
                           "placeholder": n.get("placeholder") or n.get("hint")})
        elif any(t == k or k.endswith(t) for t in BUTTON_TYPES):
            buttons.append({"label": label or n.get("identifier") or "", "kind": k,
                            "enabled": n.get("enabled", True)})
        # 别的节点的 value 多是元信息（标题层级、滚动位置），只有文字节点没有 label 时才取 value
        shown = value if isinstance(value, str) and not label and k in ("statictext", "text") else None
        for t in (label, shown):
            if t and t not in seen and len(texts) < TEXT_ITEMS:
                seen.add(t)
                texts.append(t)
    return {"texts": texts, "fields": fields, "buttons": buttons, "webview": web}


# ---------- 命令 ----------

def proxy_checks(cfg: dict) -> list[tuple[str, str, str]]:
    """代理：没配就不查；配了查 mitmproxy、上次有没有没停干净、Mac 的网络和现有的代理设置。"""
    c = proxy.conf(cfg)
    lines = []
    st = proxy.read_state()
    if st and not proxy.is_ours(st.get("pid")):
        lines.append(("fail", f"上次的代理没停干净（{st.get('run')}/{st.get('test')}），「{st.get('service')}」的 PAC 可能还开着，"
                              f"{', '.join(st.get('hosts') or [])} 在这台 Mac 上会连不上", f"{qa_common.cmd('proxy.py')} stop"))
    elif st:
        lines.append(("warn", f"代理正在给 {st.get('run')}/{st.get('test')} 用", "等它的用例 close；没人在用了就 proxy.py stop"))
    if not c:
        return lines
    lines.append(("ok", f"mitmproxy {shutil.which('mitmdump')}", "") if shutil.which("mitmdump") else
                 ("fail", "没装 mitmproxy（agent_device.proxy 要用）", "brew install mitmproxy"))
    try:
        svc = proxy.network_service(c)
    except proxy.ProxyError as e:
        return lines + [("fail", str(e), "")]
    cur = proxy.sys_proxy(svc)
    mine = proxy.ours(cur["pac_url"], c["pac_port"])
    if (cur["pac_on"] and not mine) or cur["web_on"] or cur["secure_on"]:
        lines.append(("warn", f"「{svc}」已经设了别的代理，App 用例开代理时会停下", "测之前关掉，或给 agent_device.proxy 写 network_service"))
    else:
        lines.append(("ok", f"代理：{', '.join(c['hosts'])} 走 127.0.0.1:{c['port']}（网络「{svc}」，用例 open 时才开）", ""))
    return lines


def cmd_check(qa: Path, cfg: dict) -> int:
    """给 doctor.py 用：每行「ok|warn|fail<TAB>说明<TAB>下一步」。"""
    lines = []
    exe = shutil.which(ad_cmd(cfg)[0])
    if not exe:
        print("fail\t没有 agent-device\t装：npm install -g agent-device（要 Node 22+；iOS 还要 Xcode）")
        return 1
    ok, data, raw = call(cfg, ["--version"], timeout=30)
    ver = (raw or "").strip().splitlines()[-1] if raw else "?"
    lines.append(("ok", f"agent-device {ver}", ""))
    if not platforms(cfg):
        lines.append(("warn", "config.yaml 没有 agent_device 的设备配置", "要测 iOS App 时写 agent_device.ios: { device, app }"))
    ok, data, _ = call(cfg, ["devices"], timeout=60)
    devs = data.get("devices") or [] if ok else []
    used = {(t or {}).get("device") for t in (cfg.get("targets") or {}).values() if (t or {}).get("platform") == "app"}
    for plat, conf in platforms(cfg).items():
        # 还没有这个设备的被测功能时，缺设备、缺 App 只提醒，不挡住别的平台的测试
        bad = "fail" if plat in used else "warn"
        want = str(conf.get("device") or "")
        hit = [d for d in devs if d.get("platform") == plat and want in (d.get("name"), d.get("id"))]
        if not want:
            lines.append((bad, f"agent_device.{plat} 没写 device", "写模拟器名或 UDID"))
            continue
        if not hit:
            lines.append((bad, f"找不到设备「{want}」（{plat}）", f"{' '.join(ad_cmd(cfg))} devices --platform {plat} 看有哪些"))
            continue
        d = hit[0]
        note = f"{d.get('name')} {d.get('osVersion', '')} {d.get('kind', '')}".strip()
        if d.get("claimedBy"):
            lines.append(("warn", f"{note} 正被会话 {d['claimedBy'].get('session')} 占用", "用完的会话 close 掉"))
        else:
            lines.append(("ok", f"设备 {note}" + ("" if d.get("booted") else "（没开机，open 时会开）"), ""))
        app = conf.get("app")
        if not app:
            lines.append((bad, f"agent_device.{plat} 没写 app", "写被测 App 的 bundle id"))
        elif d.get("booted"):
            ok2, doc, _ = call(cfg, ["doctor", "--platform", plat, "--app", str(app), *device_args(str(d.get("id") or want))], timeout=120)
            # doctor 整体 success 为 true 时，App 那一项仍可能是 fail，要看 target-app 这一项
            chk = next((c for c in doc.get("checks") or [] if c.get("id") == "target-app"), None) if ok2 else None
            installed = bool(chk) and chk.get("status") == "pass"
            lines.append(("ok", f"装了 {app}", "") if installed else
                         (bad, f"{note} 上没装 {app}" + (f"（{chk.get('summary')}）" if chk and chk.get("status") != "fail" else ""),
                          "测 App 用例前先装测试包"))
    lines += proxy_checks(cfg)
    for st, msg, nxt in lines:
        print(f"{st}\t{msg}\t{nxt}")
    return 0 if all(s != "fail" for s, _, _ in lines) else 1


def cmd_open(qa: Path, cfg: dict, a) -> int:
    info = load_case(qa, cfg, a.case)
    rd = run_dir(qa, cfg, a.run)
    s = session_name(a.run, a.test)
    script = rd / f"{a.test}.ad"
    use_proxy, why_not = proxy_plan(cfg, info)
    px = None
    if use_proxy:  # 先起代理再开 App：App 一启动就发的请求也要走代理
        px = proxy_start(qa, cfg, rd, a.test, info)
        n = len(px["rules"])
        print(f"代理已起：{', '.join(proxy.conf(cfg)['hosts'])} 走 mitmproxy" + (f"，{n} 条假数据规则" if n else "，没有假数据（只留请求证据）"))
        if n and a.keep_state:
            print("提醒：--keep-state 不重启 App，之前已经连上的请求可能不走代理，假数据不一定生效")
    elif why_not:
        print(why_not)
    args = ["open", info["app"]] + ([info["link"]] if info["link"] else []) + \
           ["--platform", info["platform"], *device_args(info["device"]), "--save-script", str(script), "--force"]
    if not a.keep_state:
        args.append("--relaunch")
    ok, data, raw = call(cfg, args, session=s, timeout=a.timeout)
    if not ok:
        if px:
            proxy_stop(qa, rd, a.test, px)
        print(f"打开失败：{data.get('message') or data}")
        if data.get("hint"):
            print(f"提示：{data['hint']}")
        return 1
    call(cfg, ["logs", "clear", "--restart"], session=s, timeout=60)
    # 同名会话（同一运行里重跑同一个测试编号）的事件文件会接着上次写：记下现在的条数（含刚录的 open），begin 时减掉
    st = {"session": s, "case": info["file"], **info, "opened": now(), "opened_ts": time.time(),
          "script": script.name, "steps": {}, "proxy": px, "recorded_at_open": recorded_count(cfg, s)}
    save_state(rd, a.test, st)
    prefix = " ".join(ad_cmd(cfg))
    print(f"会话 {s} 已打开：{info['app']} @ {info['device']}")
    print(f"之后的操作都带 --session {s}，比如：{prefix} press 'label=\"Save\"' --settle --session {s}")
    call(cfg, ["wait", "stable", "500", "10000", "--no-record"], session=s, timeout=40)
    # 第一屏存成 s0：核对登录的账号、当第一步的「操作前」
    call(cfg, ["screenshot", str(rd / f"{a.test}-s0.png"), "--no-record"], session=s, timeout=60)
    full = subprocess.run(ad_cmd(cfg) + ["snapshot", "--no-record", "--session", s], capture_output=True, text=True, timeout=120)
    (rd / f"{a.test}-s0.ui.txt").write_text(full.stdout, encoding="utf-8")
    s0 = {"end": now(), "end_ts": time.time(), "evidence": [f"{a.test}-s0.png", f"{a.test}-s0.ui.txt"], "note": "open 后的第一屏"}
    if px:  # 启动时就发的请求（deep link 直接打开 WebView 的页面加载）
        reqs, tls = proxy.records(rd / px["log"], px["started_ts"], s0["end_ts"])
        (rd / f"{a.test}-s0.network.json").write_text(json.dumps(reqs, ensure_ascii=False, indent=2), encoding="utf-8")
        s0["evidence"].append(f"{a.test}-s0.network.json")
        blocked = proxy.tls_blocked(reqs, tls)
        if blocked:
            print(f"{'、'.join(blocked)}：{proxy.TLS_HINT}")
    st["steps"]["s0"] = s0
    save_state(rd, a.test, st)
    p = subprocess.run(ad_cmd(cfg) + ["snapshot", "-i", "--no-record", "--session", s], capture_output=True, text=True, timeout=120)
    print(f"第一屏：{a.test}-s0.png、{a.test}-s0.ui.txt（核对账号用）")
    print(p.stdout.strip()[:4000])
    return 0


def cmd_login(qa: Path, cfg: dict, a) -> int:
    """用测试账号登录 App。单独开一个不录制的会话，登录态留在设备上；密码走 stdin，不进命令行、输出和录制。"""
    import accounts
    lc = ad_conf(cfg).get("login") or {}
    if not all(lc.get(k) for k in ("email", "password", "submit")):
        sys.exit("config.yaml 的 agent_device.login 要写 email、password、submit 三个选择器（App 登录页的两个输入框和登录按钮）")
    role = a.role or (cfg.get("defaults") or {}).get("role")
    try:
        acc = accounts.resolve(qa, role)
    except RuntimeError as e:
        sys.exit(str(e))
    if acc["guest"] or not acc["email"] or not acc["password"]:
        sys.exit(f"角色 {role} 在 accounts.local.md 里没有账号或没写密码，不能自动登录")
    plats = platforms(cfg)
    dev = a.device or next(iter(plats), None)
    info = plats.get(dev or "")
    if not info or not info.get("device") or not info.get("app"):
        sys.exit(f"config.yaml 的 agent_device 里没有 {dev}（要 device 和 app）")
    s = f"qa-login-{role}-{int(time.time())}"
    ok, data, _ = call(cfg, ["open", str(info["app"]), "--platform", dev, *device_args(str(info["device"])), "--relaunch"], session=s, timeout=240)
    if not ok:
        sys.exit(f"打开 App 失败：{data.get('message') or data}")
    events = None
    try:
        e_ok, e_data, _ = call(cfg, ["events"], session=s, timeout=30)
        events = e_data.get("path") if e_ok else None
        call(cfg, ["wait", "stable", "500", "15000", "--no-record"], session=s, timeout=40)
        on_login, _, _ = call(cfg, ["wait", lc["email"], "4000", "--no-record"], session=s, timeout=30)
        logged = False
        if not on_login and lc.get("logged_in"):
            logged, _, _ = call(cfg, ["wait", lc["logged_in"], "3000", "--no-record"], session=s, timeout=30)
        if not on_login and not logged and lc.get("to_login"):  # 欢迎页之类：先点进登录页
            for sel in lc["to_login"]:
                call(cfg, ["press", sel, "--settle", "--no-record"], session=s, timeout=60)
            on_login, _, _ = call(cfg, ["wait", lc["email"], "10000", "--no-record"], session=s, timeout=30)
        if not on_login:
            if not lc.get("logout"):
                print("App 没在登录页（可能登录着别人），config.yaml 的 agent_device.login 没写 logout：先手动退出，或补上 logout")
                return 1
            for sel in lc["logout"]:
                ok, data, _ = call(cfg, ["press", sel, "--settle", "--no-record"], session=s, timeout=60)
                if not ok:
                    print(f"退出登录时点不到 {sel}：{data.get('message') or data}")
                    return 1
            on_login, data, _ = call(cfg, ["wait", lc["email"], "15000", "--no-record"], session=s, timeout=40)
            if not on_login:
                print(f"按 logout 点完了，还是没看到登录页（{lc['email']}）")
                return 1
        ok, data, _ = call(cfg, ["fill", lc["email"], acc["email"], "--no-record"], session=s, timeout=60)
        if ok:
            p = subprocess.run(ad_cmd(cfg) + ["fill", lc["password"], "--text-stdin", "--no-record", "--json", "--session", s],
                               input=acc["password"], capture_output=True, text=True, timeout=60)
            try:
                ok = bool(json.loads(p.stdout).get("success"))
            except json.JSONDecodeError:
                ok = p.returncode == 0
            data = {"message": "填不进密码：" + (p.stdout.strip() or p.stderr.strip())[-300:]} if not ok else data
        if ok:
            ok, data, _ = call(cfg, ["press", lc["submit"], "--settle", "--no-record"], session=s, timeout=90)
        if not ok:
            print(f"登录没做完：{data.get('message') or data}")
            return 1
        for sel in lc.get("after_submit") or []:  # 点了登录后可能弹出的选择（如测试包让选服务器）：出现才点
            shown, _, _ = call(cfg, ["wait", sel, "5000", "--no-record"], session=s, timeout=30)
            if shown:
                call(cfg, ["press", sel, "--settle", "--no-record"], session=s, timeout=60)
        if lc.get("logged_in"):
            ok, data, _ = call(cfg, ["wait", lc["logged_in"], "30000", "--no-record"], session=s, timeout=60)
        else:
            call(cfg, ["wait", "stable", "800", "20000", "--no-record"], session=s, timeout=40)
            still, _, _ = call(cfg, ["wait", lc["email"], "2000", "--no-record"], session=s, timeout=20)
            ok, data = not still, {"message": "点了登录还停在登录页"}
        shot = qa / (cfg.get("runs_dir") or "runs") / "_login" / f"{s}.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        call(cfg, ["screenshot", str(shot), "--no-record"], session=s, timeout=60)
        if not ok:
            print(f"登录 {acc['email']} 没成功：{data.get('message') or data}（截图 {shot}）。登录有频率限制，先别反复重试")
            return 1
        print(f"App 已登录 {acc['email']}（角色 {role}），截图 {shot}；登录态留在设备上，之后 open 用例会话直接用")
        return 0
    finally:
        call(cfg, ["close"], session=s, timeout=60)
        if events and Path(events).exists():  # 这个会话的事件记录里可能有输入过的文字：删掉
            Path(events).unlink()


def recorded_count(cfg: dict, s: str) -> int | None:
    """这个会话到现在录进 .ad 的命令条数（agent-device 的 action.recorded 事件）。"""
    ok, data, _ = call(cfg, ["events"], session=s, timeout=30)
    path = data.get("path") if ok else None
    if not path or not Path(path).exists():
        return None
    return sum(1 for l in Path(path).read_text(encoding="utf-8", errors="replace").splitlines() if '"action.recorded"' in l)


def cmd_begin(qa: Path, cfg: dict, a) -> int:
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    mark = f"qa:{a.test}:{a.step}"
    call(cfg, ["logs", "mark", mark], session=st["session"], timeout=30)
    count, base = recorded_count(cfg, st["session"]), st.get("recorded_at_open")
    # 这次会话录进 .ad 的条数：open 那条算第 1 条
    before = count - base + 1 if count is not None and base else count
    st["steps"][a.step] = {"begin": now(), "begin_ts": time.time(), "mark": mark, "recorded_before": before}
    save_state(rd, a.test, st)
    print(f"{a.step} 开始")
    return 0


def log_file(cfg: dict, s: str) -> str | None:
    ok, data, _ = call(cfg, ["logs", "path"], session=s, timeout=30)
    path = data.get("path") if ok else None
    return path if path and Path(path).exists() else None


def merge_requests(entries: list[dict]) -> list[dict]:
    """agent-device 按日志行给出的条目合并成「一个请求一条」：方法、地址、状态码，原始日志行放 log。
    同一个地址先出现的带方法、没状态的行是请求，带状态的是返回，只有地址的是系统的连接日志。"""
    out: list[dict] = []
    for e in sorted(entries, key=lambda x: x.get("line") or 0):
        url, raw = e.get("url"), {"line": e.get("line"), "text": e.get("raw")}
        if not url:
            continue
        open_ = next((r for r in reversed(out) if r["url"] == url and r["status"] is None), None)
        if e.get("status") is not None:
            r = open_ or {"url": url, "method": e.get("method"), "status": None, "log": []}
            if not open_:
                out.append(r)
            r["status"] = e["status"]
            r["method"] = r["method"] or e.get("method")
        elif e.get("method"):
            r = {"url": url, "method": e["method"], "status": None, "log": []}
            out.append(r)
        else:
            r = open_ or next((x for x in reversed(out) if x["url"] == url), None)
            if r is None:
                r = {"url": url, "method": None, "status": None, "log": []}
                out.append(r)
        r["log"].append(raw)
    return out


def log_window(cfg: dict, s: str, mark: str) -> tuple[list[str], int | None]:
    """这一步的 App 日志（从 begin 打的标记到现在）和标记所在的行号（从 1 起）。太长时留头尾各一半。"""
    path = log_file(cfg, s)
    if not path:
        return [], None
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    start = max((i for i, l in enumerate(lines) if mark in l), default=None)
    if start is None:
        return [], None
    win = lines[start:]
    if len(win) > LOG_LINES:
        # 头尾各留一段，中间只留带网址的行（请求、返回），省略处注明原始行号
        head, tail = LOG_LINES // 4, LOG_LINES // 4
        mid = [(start + head + i + 1, l) for i, l in enumerate(win[head:-tail]) if URL_RE.search(l)][:LOG_LINES // 2]
        out = win[:head]
        last = start + head
        for ln, l in mid:
            if ln > last + 1:
                out.append(f"…（省略第 {last + 1}–{ln - 1} 行，完整日志见 state.json 的 log_file）…")
            out.append(l)
            last = ln
        out.append(f"…（省略到第 {start + len(win) - tail} 行）…")
        win = out + win[-tail:]
    return win, start + 1


def cmd_end(qa: Path, cfg: dict, a) -> int:
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    s = st["session"]
    step = st["steps"].get(a.step) or {}
    base = f"{a.test}-{a.step}"
    t0 = time.time()
    # 取证用的命令都带 --no-record，免得录进 .ad
    ok, data, _ = call(cfg, ["wait", "stable", "500", str(a.settle_ms), "--no-record"], session=s, timeout=a.settle_ms // 1000 + 30)
    settle = {"settled": ok, "ms": int((time.time() - t0) * 1000)}
    if not ok:
        settle["reason"] = (data.get("details") or {}).get("reason") or data.get("message")
    evidence = []
    ok, data, _ = call(cfg, ["screenshot", str(rd / f"{base}.png"), "--no-record"], session=s, timeout=60)
    if ok:
        evidence.append(f"{base}.png")
    p = subprocess.run(ad_cmd(cfg) + ["snapshot", "--no-record", "--session", s], capture_output=True, text=True, timeout=120)
    (rd / f"{base}.ui.txt").write_text(p.stdout, encoding="utf-8")
    evidence.append(f"{base}.ui.txt")
    ok, data, _ = call(cfg, ["snapshot", "--no-record"], session=s, timeout=120)
    summary = summarize(nodes_of(data)) if ok else {"error": data.get("message")}
    ok_app, app, _ = call(cfg, ["appstate", "--no-record"], session=s, timeout=30)
    ok_alert, alert, _ = call(cfg, ["alert", "get", "--no-record"], session=s, timeout=30)
    lines, mark_line = log_window(cfg, s, step.get("mark", f"qa:{a.test}:{a.step}"))
    ok_net, net, _ = call(cfg, ["network", "dump", "200", "--include", "all"], session=s, timeout=60)
    entries = (net.get("entries") or []) if ok_net else []
    # 只留 begin 的标记之后的；行号对不上（日志被轮转）时整份留下并注明
    entries = [e for e in entries if not mark_line or not isinstance(e.get("line"), int) or e["line"] > mark_line]
    entries = [{**e, "source": "app-log"} for e in merge_requests(entries)]
    end_ts = time.time()
    px, tls, via_proxy = st.get("proxy"), [], []
    if px:  # 代理记下的请求（WebView 的也在）：这一步 begin 到现在
        t_begin = step.get("begin_ts") or max([x.get("end_ts") or 0 for x in st["steps"].values()] + [st.get("opened_ts") or 0])
        via_proxy, tls = proxy.records(rd / px["log"], t_begin, end_ts)
    network = entries + via_proxy
    (rd / f"{base}.network.json").write_text(json.dumps(network, ensure_ascii=False, indent=2), encoding="utf-8")
    evidence.append(f"{base}.network.json")
    (rd / f"{base}.log").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    evidence.append(f"{base}.log")
    net_state = {"requests": len(network), "app_log": len(entries), "since_mark": bool(mark_line)}
    if px:
        net_state.update({"proxy": len(via_proxy), "mocked": sum(1 for r in via_proxy if r.get("mocked")),
                          "source": "App 日志（source: app-log）+ 代理（source: proxy，WebView 的请求在这里）"})
        blocked = proxy.tls_blocked(via_proxy, tls)
        if blocked:
            net_state["tls_failed"] = blocked
    else:
        net_state["source"] = "App 日志（没走代理：WebView 里网页的请求不在里面）"
    state = {"settle": settle, "begin": step.get("begin"), "end": now(),
             "app": {k: app.get(k) for k in ("appBundleId", "state")} if ok_app else None,
             "alert": {k: alert.get(k) for k in ("status", "message", "alert")} if ok_alert else None,
             **summary,
             "network": net_state,
             "log_file": log_file(cfg, s), "log_from_line": mark_line}
    (rd / f"{base}.state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    evidence.insert(2, f"{base}.state.json")
    step.update({"end": state["end"], "end_ts": end_ts, "evidence": evidence, "settled": settle["settled"]})
    st["steps"][a.step] = step
    save_state(rd, a.test, st)
    print(json.dumps({"step": a.step, "settled": settle["settled"], "evidence": evidence,
                      "fields": summary.get("fields"), "webview": summary.get("webview"),
                      "network": {k: v for k, v in net_state.items() if k in ("requests", "proxy", "mocked", "tls_failed")},
                      "alert": state["alert"]}, ensure_ascii=False))
    if not settle["settled"]:
        print(f"界面没停下来（{settle.get('reason')}）：证据可能不全，加大 --settle-ms 重取这一步，不拿它判对错")
    if net_state.get("tls_failed"):
        print(f"{'、'.join(net_state['tls_failed'])}：{proxy.TLS_HINT}")
    return 0


def cmd_close(qa: Path, cfg: dict, a) -> int:
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    s = st["session"]
    call(cfg, ["logs", "stop"], session=s, timeout=30)
    ok, data, _ = call(cfg, ["close"], session=s, timeout=120)
    st["closed"] = now()
    if st.get("proxy"):
        st["proxy"]["summary"] = proxy_stop(qa, rd, a.test, st["proxy"])
    save_state(rd, a.test, st)
    script = rd / st["script"]
    print(f"会话 {s} 已关闭" + ("" if ok else f"（{data.get('message')}）"))
    if st.get("proxy"):
        print("代理已停，Mac 的代理设置已还原。" + " ".join(proxy.explain(st["proxy"]["summary"])))
    if script.exists():
        print(f"这次的操作录在 {script.relative_to(qa)}。核对通过后存成录制：")
        print(f"  python3 {qa_common.SKILL_HOME}/scripts/device.py promote --run {a.run} --test {a.test} --to replays/app/<功能>/<用例文件名>")
    return 0 if ok else 1


def cmd_promote(qa: Path, cfg: dict, a) -> int:
    """把 AI 执行时录的 runs/<id>/<test>.ad 存成录制：每一步开头加 # qa-step，App 换成 ${APP}，运行编号换成 ${RUN}。"""
    rd = run_dir(qa, cfg, a.run)
    st = load_state(rd, a.test)
    src = rd / st["script"]
    if not st.get("closed") or not src.exists():
        sys.exit(f"{src.name} 还没写出：先跑 device.py close")
    out = Path(a.to)
    out = (out if out.is_absolute() else qa / out).with_suffix("")
    ad_path, json_path = out.with_suffix(".ad"), out.with_suffix(".json")
    if (ad_path.exists() or json_path.exists()) and not a.force:
        sys.exit(f"{json_path.relative_to(qa)} 已经有了：确认要覆盖再加 --force")
    steps = [(k, v) for k, v in st["steps"].items() if k != "s0"]
    starts: dict[int, list[str]] = {}
    for i, (sid, info) in enumerate(steps):
        n = 0 if i == 0 else info.get("recorded_before")
        if n is None:
            sys.exit(f"{sid} 没记下开始前录了几条命令（agent-device 没有 events）：手工在 .ad 里加 # qa-step")
        starts.setdefault(n, []).append(sid)
    body, pending, k, softened = [f"context platform={st['platform']}"], [], 0, 0
    for line in src.read_text(encoding="utf-8").splitlines():
        t = line.strip()
        if not t or t.startswith("context "):
            continue
        if t.startswith("#"):
            pending.append(line)
            continue
        m = WAIT_LABEL_RE.match(t)
        if m:
            # 只按名字等的检查改成按文字等：录下的选择器带着元素身份（上面的注释行），换个页面再回来常对不上
            line, pending = f'wait "text" "{m.group(1)}"' + (m.group(2) or ""), []
            softened += 1
        elif t.split()[0] == "open":
            line = re.sub(r'^(\s*open\s+)("?)' + re.escape(st["app"]) + r'\2', r"\1${APP}", line)
        body += [f"# qa-step {sid}" for sid in starts.pop(k, [])] + pending
        body.append(line.replace(a.run, "${RUN}"))
        pending = []
        k += 1
    for sids in starts.values():
        body += [f"# qa-step {sid}" for sid in sids]
    body += pending
    import replay
    case = yaml.safe_load((qa / st["case"]).read_text(encoding="utf-8")) or {}
    dos = [x.get("do") for x in case.get("steps") or [] if isinstance(x, dict)]
    rec = {"case": st["case"], "case_hash": replay.case_hash(qa / st["case"]),
           "recorded_from": f"run {a.run}（AI 执行，核对通过）", "role": case.get("role"),
           "driver": "agent-device", "script": ad_path.name,
           "steps": [{"id": sid, **({"do": dos[i]} if i < len(dos) else {})} for i, (sid, _) in enumerate(steps)]}
    ad_path.parent.mkdir(parents=True, exist_ok=True)
    ad_path.write_text("\n".join(body) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"写好了 {json_path.relative_to(qa)} 和 {ad_path.name}。" + (f"{softened} 处按名字等的检查改成了 wait text。" if softened else "") + "每一步的预期和录到的检查：")
    by_step = ad_step_checks("\n".join(body))
    for i, (sid, _) in enumerate(steps):
        exp = (case.get("steps") or [{}])[i].get("expect") if i < len(case.get("steps") or []) else None
        print(f"\n[{sid}] 预期：{exp or '（没写）'}")
        for c in by_step.get(sid, []):
            print(f"      检查：{c}")
        if not by_step.get(sid):
            print("      检查：（没有）")
        for w in expect_gaps(exp, by_step.get(sid, [])):
            print(f"      ⚠️ {w}")
    print("\n预期里看得见的结果，没进检查的就在 .ad 这一步里补 wait / is / get；再跑：")
    print(f"  python3 {qa_common.SKILL_HOME}/scripts/cases.py lint {json_path.relative_to(qa)}")
    print(f"  python3 {qa_common.SKILL_HOME}/scripts/replay.py {json_path.relative_to(qa)} --verify")
    return 0


# ---------- 回放（replay.py 调用） ----------

STEP_RE = re.compile(r"^\s*#\s*qa-step\s+(\S+)")
CHECK_CMDS = {"wait", "is", "get", "find", "diff"}
ACT_CMDS = {"press", "click", "fill", "type", "longpress", "scroll", "swipe", "back", "gesture", "focus", "keyboard", "alert"}
MISS_REASONS = ("selector", "AMBIGUOUS_MATCH", "IDENTITY_UNVERIFIABLE", "not_found", "miss")


def ad_lines(text: str) -> list[tuple[int, str]]:
    """.ad 里的命令行（行号从 1 起），跳过空行和注释。"""
    return [(i, l.strip()) for i, l in enumerate(text.splitlines(), 1) if l.strip() and not l.strip().startswith("#")]


def ad_marks(text: str) -> list[tuple[int, str]]:
    """# qa-step <步骤编号> 标记：这一行以下到下一个标记属于这一步。"""
    return [(i, m.group(1)) for i, l in enumerate(text.splitlines(), 1) if (m := STEP_RE.match(l))]


def ad_checks(text: str) -> list[str]:
    """.ad 里的检查行（wait / is / get / find / diff）；不含只等时间的 wait <毫秒>。"""
    out = []
    for _, l in ad_lines(text):
        parts = l.split()
        if parts[0] in CHECK_CMDS and not (parts[0] == "wait" and len(parts) == 2 and parts[1].isdigit()):
            out.append(l)
    return out


def ad_step_checks(text: str) -> dict[str, list[str]]:
    """每一步（# qa-step 到下一个标记）里的检查行。"""
    out: dict[str, list[str]] = {}
    cur = None
    for line in text.splitlines():
        m = STEP_RE.match(line)
        if m:
            cur = m.group(1)
            out.setdefault(cur, [])
            continue
        t = line.strip()
        if cur and t and not t.startswith("#") and t.split()[0] in CHECK_CMDS \
                and not (t.split()[0] == "wait" and len(t.split()) == 2 and t.split()[1].isdigit()):
            out[cur].append(t)
    return out


WAIT_LABEL_RE = re.compile(r'^wait\s+"label=\\"(.+?)\\""(\s+\d+)?\s*$')
QUOTE_RE = re.compile(r"「([^」]+)」|“([^”]+)”|\"([^\"]+)\"")
REQUEST_RE = re.compile(r"/api/|/[a-z0-9_-]+/[a-z0-9_-]+|接口|请求|request", re.I)


def expect_gaps(expect, checks: list[str]) -> list[str]:
    """预期里回放核对不了的：引号里的文字没出现在这一步的检查里；预期说到请求。"""
    if not expect:
        return []
    text = expect if isinstance(expect, str) else json.dumps(expect, ensure_ascii=False)
    blob = "\n".join(checks).replace('\\"', '"')
    out = []
    for m in QUOTE_RE.finditer(text):
        q = next(g for g in m.groups() if g).replace("{{run}}", "${RUN}")
        if f'"{q}"' not in blob and not REQUEST_RE.search(q):   # 整段匹配：「Web Page」不算被「Open Web Page」检查到
            out.append(f"预期里的「{q}」回放不检查")
    if REQUEST_RE.search(text):
        out.append("预期说到请求：App 回放核对不了请求，这一条只能 AI 执行时按 network.json 或查询接口核对")
    return out


def fail_line(err) -> int | None:
    """从 agent-device 的错误里找出失败的脚本行号。"""
    if isinstance(err, dict):
        src = err.get("source")
        if isinstance(src, dict) and isinstance(src.get("line"), int):
            return src["line"]
        if isinstance(err.get("line"), int):
            return err["line"]
        for v in err.values():
            n = fail_line(v)
            if n:
                return n
    elif isinstance(err, list):
        for v in err:
            n = fail_line(v)
            if n:
                return n
    return None


def replay_case(qa: Path, cfg: dict, rec: dict, rec_path: Path, rd: Path, run_id: str, test_id: str, timeout: int) -> dict:
    """回放一条 App 录制（rec 的 script 指向同目录的 .ad），返回和 Web 回放一样的结果：verdict、detail、steps。"""
    script = rec_path.parent / str(rec.get("script") or "")
    if not rec.get("script") or not script.exists():
        return {"verdict": "error", "detail": f"录制的 script 不存在：{script.name}", "steps": [], "cleanup": []}
    try:
        info = load_case(qa, cfg, rec["case"])
    except DeviceError as e:
        return {"verdict": "env", "detail": str(e), "steps": [], "cleanup": []}
    text = script.read_text(encoding="utf-8")
    marks = ad_marks(text)
    ids = [s.get("id") for s in rec.get("steps") or [] if isinstance(s, dict)]
    s = session_name(run_id, test_id)
    # 代理在回放进程之外：回放前按用例现在的 mock 起好，回放完停掉
    px = None
    try:
        if proxy_plan(cfg, info)[0]:
            px = proxy_start(qa, cfg, rd, test_id, info)
    except DeviceError as e:
        return {"verdict": "env", "detail": str(e), "steps": [], "cleanup": []}
    args = ["replay", str(script), "--platform", info["platform"], *device_args(info["device"]),
            "--timeout", str(timeout * 1000), "-e", f"RUN={run_id}", "-e", f"APP={info['app']}"]
    try:
        ok, data, raw = call(cfg, args, session=s, timeout=timeout + 60)
    finally:
        px_sum = proxy_stop(qa, rd, test_id, px) if px else None
    # replay 在自己的临时后台进程里跑，结束后会话就没了；另开一个会话（不重启 App）留下结束时的画面
    after = s + "-end"
    shot, ui = f"{test_id}-end.png", f"{test_id}-end.ui.txt"
    if call(cfg, ["open", info["app"], "--platform", info["platform"], *device_args(info["device"]), "--no-record"],
            session=after, timeout=120)[0]:
        call(cfg, ["screenshot", str(rd / shot), "--no-record"], session=after, timeout=60)
        p = subprocess.run(ad_cmd(cfg) + ["snapshot", "--no-record", "--session", after], capture_output=True, text=True, timeout=120)
        if p.returncode == 0 and p.stdout.strip():
            (rd / ui).write_text(p.stdout, encoding="utf-8")
        call(cfg, ["close"], session=after, timeout=120)
    (rd / f"{test_id}.replay.json").write_text(json.dumps({"ok": ok, "result": data, "proxy": px_sum}, ensure_ascii=False, indent=2), encoding="utf-8")
    evidence = [e for e in (shot, ui) + ((px["log"],) if px else ()) if (rd / e).exists()]
    notes = "；".join(proxy.explain(px_sum)) if px_sum else ""
    if ok:
        unused = (px_sum or {}).get("unused")
        return {"verdict": "pass", "cleanup": [],
                "detail": f"没用到的假数据规则：{'、'.join(unused)}（这次可能打的是真接口）" if unused else None,
                "steps": [{"id": i, "verdict": "pass", **({"evidence": evidence} if i == ids[-1] else {})} for i in ids]}
    if px_sum and px_sum.get("tls_failed"):  # 有域名一次成功的请求都没有：请求没发出去，不判产品
        return {"verdict": "env", "detail": notes, "cleanup": [],
                "steps": [{"id": i, "verdict": "untested"} for i in ids], "unverified": len(ids)}
    line = fail_line(data)
    cmd_line = dict(ad_lines(text)).get(line, "") if line else ""
    cmd = cmd_line.split()[0] if cmd_line else ""
    sid = next((sid for ln, sid in reversed(marks) if line and ln < line), ids[0] if ids else None)
    blob = json.dumps(data, ensure_ascii=False)
    if cmd in CHECK_CMDS:
        verdict = "fail"
    elif cmd in ACT_CMDS and any(r in blob for r in MISS_REASONS):
        verdict = "miss"
    else:
        verdict = "error"
    msg = data.get("message") or data.get("code") or "回放失败"
    detail = (f"第 {line} 行 `{cmd_line}`：{msg}" if line else str(msg)) + (f"（{notes}）" if notes else "")
    steps, seen = [], False
    for i in ids:
        if i == sid:
            steps.append({"id": i, "verdict": verdict, "detail": detail, "evidence": evidence})
            seen = True
        else:
            steps.append({"id": i, "verdict": "untested" if seen else "pass"})
    return {"verdict": verdict, "detail": detail, "steps": steps, "cleanup": [],
            "unverified": sum(1 for x in steps if x["verdict"] == "untested")}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    o = sub.add_parser("open"); o.add_argument("case"); o.add_argument("--keep-state", action="store_true")
    o.add_argument("--timeout", type=int, default=240)
    for name in ("begin", "end"):
        p = sub.add_parser(name); p.add_argument("step")
        if name == "end":
            p.add_argument("--settle-ms", type=int, default=10000)
    sub.add_parser("close")
    pr = sub.add_parser("promote"); pr.add_argument("--to", required=True, help="replays/app/<功能>/<用例文件名>")
    pr.add_argument("--force", action="store_true")
    lg = sub.add_parser("login"); lg.add_argument("--role"); lg.add_argument("--device")
    for p in sub.choices.values():
        if p.prog.split()[-1] not in ("check", "login"):
            p.add_argument("--run", required=True); p.add_argument("--test", required=True)
    a = ap.parse_args()
    qa = qa_common.project()
    cfg = qa_common.config(qa)
    if a.cmd == "open":
        try:
            load_case(qa, cfg, a.case)
        except DeviceError as e:
            sys.exit(str(e))
    fn = {"check": lambda: cmd_check(qa, cfg), "open": lambda: cmd_open(qa, cfg, a), "begin": lambda: cmd_begin(qa, cfg, a),
          "end": lambda: cmd_end(qa, cfg, a), "close": lambda: cmd_close(qa, cfg, a),
          "promote": lambda: cmd_promote(qa, cfg, a), "login": lambda: cmd_login(qa, cfg, a)}[a.cmd]
    try:
        sys.exit(fn())
    except DeviceError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
