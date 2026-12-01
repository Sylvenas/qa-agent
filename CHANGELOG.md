# 更新记录

每一版写清：改了什么、要不要升级项目格式（要的话在项目里跑 `init.py --upgrade`）。

## arcsite 分支（基于 0.5.0，2026-12-01）

这个分支只给 ArcSite 用，不合回 main。

- ArcSite 跨平台 App（macOS、Windows、Android）用 ArcSite 的 agent MCP 测（`executors/arcsite-mcp/README.md`）：
  - `scripts/arcsite.py`：每条用例起一个自己的 MCP 服务（常驻），`open` / `tools` / `call` / `begin` / `end` / `close` / `save` / `promote` / `check`。
  - 证据：截图、界面树、画布上的图纸数据（`drawing_page_state`）、路由和 App 报错。
  - 录制：ArcSite MCP 的 scenario（`.scenario.yaml` + `.expected.json`），每一步一段；取证用的调用不进录制。
  - 回放：`replay.py` 另起服务跑 `scenario_run`，失败的结论写预期什么、实际什么；App 没起来判 `env`。
  - `cases.py lint`、`doctor.py` 认这条路线；`.expected.json` 不当录制。
- iOS 仍走 agent-device。

## 0.5.0（2026-12-01）

- 接口路线（`executors/http/README.md`）：接口用例 `platform: api`，和 Web、App 是三条独立路线。
  - 请求和断言用 Hurl 的写法写在 `.hurl` 里（`hurlfmt` 解析），在 ego 里按角色的 profile 发（`page.fetch`），登录态不出浏览器；`executors/http/runner.mjs` 实现常用的查询、JSONPath、过滤和断言。
  - 换角色用请求头 `X-QA-Role`，不登录写 `none`；跑之前核对每个角色登录的是谁。
  - `scripts/api.py`：`run`（每步证据 `network.json`，和 Web 的兼容）、`promote`（存成 `replays/api/` 的 JSON + `.hurl`）、`check`、`vars`。
  - 回放：`replay.py` 一起跑，结论 pass / fail / error / env / flaky；失败后 `# qa-cleanup` 的请求补删数据。
  - `cases.py lint`：接口用例和接口录制的检查（写法支持、地址、登录头、角色、步骤标记、断言改弱）。
  - 必测清单 `tests/checklists/接口.md`：不登录、越权、不合法输入、不出 5xx、前后一致、状态变化、重复提交、和前端字段一致。
- 项目格式不变（只加了可选的 `api`、`executors.api`），不用升级。已有项目要用接口必测清单，把引擎 `templates/project/tests/checklists/接口.md` 拷到项目的 `tests/checklists/`。

## 0.4.0（2026-11-30）

- App 里的网页（WebView）的请求证据和 mock：走 mitmproxy 代理，和浏览器里的 Web 测试是两条路线，不混用（`executors/agent-device/README.md`）。
  - 项目配 `agent_device.proxy.hosts`（被测接口和网页的域名），`device.py open` 先起代理再开 App，`close` 停代理、还原 Mac 的代理设置。只代理这些域名（PAC），其余流量直连；mitmproxy 的根证书自动装进模拟器。只支持 iOS 模拟器。
  - 证据：每个请求的方法、地址、状态码、请求体、返回按步骤写进 `network.json`（`source: proxy`；App 日志里的是 `source: app-log`），启动时的请求在 `t1-s0.network.json`。
  - mock：App 用例的 `mock` 写法和 Web 用例一样，由代理直接回假数据，不连真服务器；跨域响应头和 OPTIONS 预检自动补。`close` 打印每条规则命中几次、没用到的规则。
  - 回放：`replay.py` 每条 App 录制前起代理、按用例现在的 `mock` 换假数据，回放完停。`case_hash` 算进 `mock` 和假数据文件（没有 `mock` 的用例指纹不变）。设备不信任代理证书时判 `env`。
  - Mac 上 Chrome 系浏览器（ego）的连接原样放行（按 User-Agent 里的 `Chrome/`），不解密、不换假数据，同时在跑的 Web 测试不受影响。
  - 某个域名 TLS 握手失败、一次成功的请求都没有，才算「请求没发出去」（多半是证书不被信任），回放判 `env`；有过成功请求的偶尔握手中断不算。
  - `scripts/proxy.py`：`status`、`stop`（中途崩了时还原）；`device.py check` / `doctor.py` 查 mitmproxy、上次的代理有没有停干净、Mac 上是不是已经有别的代理。
  - `cases.py lint`：App 用例写了 `mock` 要用 agent-device 执行、配了 `agent_device.proxy.hosts`。
- 修：同一运行里重跑同一个测试编号时，agent-device 的事件文件接着上次写，`promote` 标的 `# qa-step` 错位；现在按 `open` 时的条数扣掉。
- 项目格式不变（只加了可选的 `agent_device.proxy`），不用升级。

## 0.3.0（2026-11-30）

- iOS App 和 App 里的网页（WebView）用 [agent-device](https://github.com/callstack/agent-device) 执行（`executors/agent-device/README.md`）：
  - `scripts/device.py`：`check`（doctor.py 也调）、`open`（开会话、收 App 日志、录 `.ad`，取证命令不录）、`begin` / `end`（每步等界面停下再取证：截图、无障碍树、state.json、这一步的请求和日志）、`close`。
  - App 录制：JSON + 同名 `.ad`，`# qa-step` 标出每一步，`device.py promote` 从 AI 执行的记录生成；`replay.py` 一起跑，结论和网页一样（fail / miss / known-bug / fixed? …）；`cases.py lint` 检查 `.ad`、比上次提交少了检查要写 `weaken_note`。
  - App 用例的 `device` 要写，执行工具按 `executors` 的 `app_<device>`，没有再看 `app`；lint 会查。
  - 取证：`open` 存第一屏（`t1-s0`，核对账号用）；`network.json` 一个请求一条（方法、地址、状态码、原始日志行）；日志太长时保留带网址的行；界面文字去掉滚动条等噪声，空输入框记 `""`。
  - `promote` 把每一步的预期和录到的检查并排打出来，只按名字等的 `wait 'label="…"'` 改成 `wait text`（按选择器等会核对录制时的元素身份，换个页面再回来常对不上）。
  - `cases.py lint` 对 App 录制提醒：预期里引号中的文字没进检查、预期说到请求（回放核对不了）。
  - WebView 里网页发的请求拿不到（实测：请求到了服务端，App 日志里没有），改数据的结果用查询接口核对，「没发请求」判不了。
- 项目格式不变（只加了可选的 `agent_device`），不用升级。

## 0.2.0（2026-11-30）

- 定范围（`docs/scope.md`、`scripts/scope.py`）：测什么先客观列出来，画成范围图给人确认，测完画结果图。
  - 回归：字段地图 `tests/<平台>/<功能>/字段地图.yaml`，从页面和代码列出页面上有什么，每项要么有用例、要么写不测的原因。
  - 新需求：需求清单 `tests/需求/<名字>.yaml`，从 PRD、Jira、Slack、对话拆成带原话和出处的条目，分成要测 / 问开发 / 待拍板 / 不可测，和代码改动对账。
  - 用例步骤新增可选的 `items`（测了字段地图哪几项）、`req`（验证了哪条需求）；`cases.py lint` 检查它们，`--from` 认需求清单。
  - 报告开头链到范围图和结果图。
- 项目格式不变（只加了可选的文件和字段），不用升级。

## 0.1.0（2026-11-30）

- 第一版：从一个项目里的 `.qa-agent/` 拆出来的全局引擎。用例检查、知识沉淀、录制回放、测试报告、造数和清理、接口假数据。
- 项目格式第 1 版。拆分前的老目录（没有 `format`）跑 `init.py --upgrade` 升级。
- 给 agent 的安装说明（`AGENTS.md`）、安装（`install.py`）、自检（`doctor.py`）。
- 运行编号带个人标识（`YYYYMMDD-NN-<标识>`），同事共用测试账号时，清理只删自己造的数据。
