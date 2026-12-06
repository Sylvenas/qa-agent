# agent-device（iOS App 和 App 里的网页）

用 [callstack/agent-device](https://github.com/callstack/agent-device)（MIT）在 iOS 模拟器或真机上操作被测 App。App 里用 WebView 打开的网页也在这条路线上测：网页内容在系统的无障碍树里，和原生界面一样按文字、角色找元素；网页的请求走 mitmproxy 代理，留证据、换假数据（mock）；录下来的 `.ad` 用 agent-device 回放。

**App 里的网页和浏览器里的 Web 测试是两条路线，不混用**：App 里的网页不拿 ego 去测，执行、取证、mock、回放都走这里。用例写法（YAML、`mock` 的格式）两边一样，执行工具不同。

## 准备

- 装：`npm install -g agent-device`（Node 22+）。iOS 还要 Xcode 和模拟器，**Xcode 要和 macOS 版本配套**：太旧时 agent-device 的 XCTest runner 起不来（`snapshot` 超时）或能读不能点（`press` 报 lost its transport response），升级 Xcode 才能解决。真机要信任这台电脑、打开开发者模式。
- 第一次在一台设备上用会构建 runner，要几分钟。先跑一次：
  `agent-device prepare ios-runner --platform ios --device "<设备>" --timeout 900000`
- 测 App 里的网页（要请求证据、要 mock）的，再装 mitmproxy：`brew install mitmproxy`。
- 项目 `config.yaml`：

  ```yaml
  executors:
    app_ios: agent-device          # 用例 platform: app、device: ios 时用它；app_<device> 比 app 优先
  agent_device:
    command: [agent-device]        # 可选：换成封装了 agent-device 的入口
    ios: { device: "iPhone 16", app: com.example.app }   # 模拟器名或 UDID；被测 App 的 bundle id
    proxy:                         # 可选：App 的请求走 mitmproxy（WebView 请求的证据、App 用例的 mock）
      hosts: [api.example.com, m.example.com]   # 被测接口和网页的域名（含子域名）；只有它们走代理，其余直连
      # port: 8899                 # 可选，PAC 用 port + 1
      # network_service: Wi-Fi     # 可选，默认取默认路由所在的网络
      # skip_user_agents: ["Chrome/"]   # 可选，User-Agent 带这些片段的连接原样放行（默认：Mac 上的 Chrome 系浏览器）
  targets:
    settings-web:
      platform: app
      device: ios
      link: myapp://settings/web   # 可选：直接打开这一页的 deep link
  ```

- 测试包要先装在设备上。登录：
  - 配了 `agent_device.login`（App 登录页的输入框和按钮的选择器，见下）：`device.py login --role <角色>` 用 `knowledge/accounts.local.md` 里的账号密码登录，已登录着别人时先按 `logout` 退出。它单独开一个不录制的会话，密码走 stdin（agent-device 的 `--text-stdin`），不进命令行、输出、证据和录制，会话的事件记录用完就删；登录态留在设备上，之后 `open` 的用例会话直接用。账号不对、`open` 的第一屏是登录页时先跑它。
  - 没配：请用户在设备上登录好，过期了再请用户登录。
  - 用例里要测登录页本身、必须在录制里填密码的：`fill` 用 `--text-stdin` 加 `--record-as QA_PASSWORD`，录制里只留变量名。

  ```yaml
  agent_device:
    login:
      email: 'label="Email" editable=true'
      password: 'label="Password" editable=true'
      submit: 'label="Log In"'
      logged_in: 'label="Projects"'                    # 可选：登录成功后出现的元素
      to_login: ['label="Log In"']                     # 可选：启动后先到欢迎页的，依次点这些进登录页
      after_submit: ['label="Test"']             # 可选：点登录后可能弹出的选择（比如测试包选服务器），出现才点
      logout: ['label="Settings"', 'label="Log Out"']   # 可选：登录着别人时依次点这些退出
  ```
- `doctor.py` 会查 agent-device 在不在、设备在不在、App 装没装；配了 `proxy` 的还查 mitmproxy、上次的代理有没有停干净、Mac 上是不是已经有别的代理（`device.py check`）。

## AI 执行一条用例

在项目的 `.qa-agent/` 目录下跑：命令里的 `tests/…`、`replays/…`、`runs/…` 都相对它。运行编号用 `qa.py run-id` 领。下面 `<id>` 是运行编号，`t1` 是这条用例在本次运行里的编号。
选知识用 `knowledge.py select --platform app --page <target>`（target 是 config.yaml 里这个功能的 key）。

```bash
python3 ~/.claude/skills/qa-agent/scripts/device.py open tests/app/<功能>/01-xxx.yaml --run <id> --test t1
# 配了 proxy 的先起代理（用例的 mock 在这里生效），再重启 App（--keep-state 不重启），打印会话名（qa-<id>-t1）和第一屏的元素，
# 第一屏存成 t1-s0.png / t1-s0.ui.txt。之后每一步：
python3 ~/.claude/skills/qa-agent/scripts/device.py begin s1 --run <id> --test t1
agent-device press 'label="Save"' --settle --session qa-<id>-t1     # 操作都带 --session
agent-device wait text "Saved" 5000 --session qa-<id>-t1             # 网络返回后才出现的结果：等它出现
python3 ~/.claude/skills/qa-agent/scripts/device.py end s1 --run <id> --test t1
# 用例结束，失败了也要跑（会停代理、还原 Mac 的代理设置）：
python3 ~/.claude/skills/qa-agent/scripts/device.py close --run <id> --test t1
# 核对通过后存成录制：
python3 ~/.claude/skills/qa-agent/scripts/device.py promote --run <id> --test t1 --to replays/app/<功能>/01-xxx
```

- **先核对账号**：第一屏 `t1-s0` 上看得到当前账号就用它；看不到的，第一步先打开项目 README 写的「看当前账号」的位置（个人中心、设置页），这一步的证据就是核对。README 没写的，找到后补进去。登错人就停下请用户处理。账号和角色的对应写在 `knowledge/accounts.local.md`：App 不用 ego profile，那一列留空，明细里写账号邮箱和登录在哪台设备上。
- **写预期前只读看一遍**：另开一个会话看，不保存、不提交，看完关掉：
  `agent-device open <bundle id> --platform ios --device "<设备>" --session look-<id>`，按需 `press` / `back`，截图存 `agent-device screenshot runs/<id>/look-<名字>.png --session look-<id>`，最后 `agent-device close --session look-<id>`。这个会话不走代理，看到的是真实数据。
- **操作前的样子**：上一步的证据就是这一步的「操作前」，第一步的是 `t1-s0`。
- **找元素**：用 `open`、`--settle` 打印的 @ref，或者 `label="Save"`、`role=button label="Save"`、`id="…"` 这类选择器；坐标只在无障碍树里没有这个元素时用。界面一变 ref 就失效，用最新一次输出里的。
  网页里输入框的名字常常和旁边的文字一样，`label="Project Name"` 会同时匹配两个（报 AMBIGUOUS_MATCH），加上角色：`role="textfield" label="Project Name"`（`snapshot` 里显示成 text-field，两种写法都认）。
- **返回上一页**：`agent-device back --settle`，会录进 `.ad`、能回放。要测的就是页面上某个返回按钮本身时，才点那个按钮，带上角色：`press 'role="button" label="…"'`（导航栏标题常和返回按钮同名）。
- **等结果、做检查**：点进新页面、网页加载、网络返回后才出现的结果，用 `wait text "…" 5000` 等它出现，不要用 `wait 1000` 这种只等时间的。这些 `wait` 会录进 `.ad`，回放时就是检查，所以预期里每个看得见的结果都要有一条。按选择器等（`wait 'label="…"'`）在回放时会核对录制时的元素身份，换个页面再回来常对不上；`promote` 会把只按名字等的改成 `wait text`。
- **填字**：`fill <目标> "<文字>"` 是替换，`type` 是在已经聚焦的输入框后面追加。清空没有专门的命令，用界面上的清除按钮。
- **证据**：`end` 先等界面停下来（默认最多 10 秒），再在 `runs/<id>/` 留下：
  - 截图 `t1-s1.png`、无障碍树 `t1-s1.ui.txt`；
  - `t1-s1.state.json`：等待结果、前台 App、系统弹窗、看得见的文字（滚动条这类不算）、输入框和值（空的是 `""`）、按钮、有没有 WebView、请求数（走代理的、其中假数据的）、完整日志的路径；
  - `t1-s1.network.json`：这一步的请求，一个请求一条，`source` 说明来源：
    - `proxy`：走代理的，WebView 里网页的请求在这里。`url`、`method`、`status`、`postData`、`body`，假数据的带 `mocked`（用的哪条规则，预检请求后面带「（预检）」）；
    - `app-log`：App 日志里解析出的，`url`、`method`、`status`，`log` 是对应的原始日志行和行号；
  - `t1-s1.log`：这一步的 App 日志，太长时只留头尾和带网址的行，省略处写了行号。
  `state.settle.settled` 为 false 的证据不全，加大 `--settle-ms` 重取，不拿它判对错。
  同一个页面在不同步里抓到的界面树结构可能不一样（agent-device 有时换一种读法），跨步骤比较看文字和截图，不比树的结构。
- **核对**：交给核对 agent 的就是这些文件。看得见什么按截图和 `ui.txt` 判；输入框的值按 `state.json` 的 `fields` 判；请求和返回按 `network.json` 判。
- **录制**：`open` 时就开始把操作录成 `runs/<id>/t1.ad`（取证用的命令不录），`close` 时写出。核对通过后 `device.py promote` 存成录制：每一步开头标好 `# qa-step`，App 换成 `${APP}`、运行编号换成 `${RUN}`，并把每一步的预期和录到的检查并排打出来，没进检查的看得见的结果在 `.ad` 里补 `wait text`；再按 `docs/replays.md`「App 的录制」检查、连跑两遍。
- **请求类预期**：预期里说到请求（「发了 /api/… 请求」）的，AI 执行时按 `network.json` 核对；回放核对不了请求，`cases.py lint` 会对这类步骤提醒。

## App 里的网页（WebView）：代理、证据、mock

配了 `agent_device.proxy` 后，`device.py open` 先起代理再开 App，`close` 停代理；回放时 `replay.py` 每条录制前起、后停。代理做三件事：

- **只代理被测域名**：在 Mac 当前的网络上设一个 PAC，`hosts` 里的域名（含子域名）走 mitmproxy，其余直连，这台 Mac 上别的流量不受影响。iOS 模拟器用 Mac 的网络设置，所以模拟器里 WebView 的请求和原生（URLSession）的请求都会走它。用完把 Mac 的代理设置还原。
- **留证据**：每个请求的方法、地址、状态码、请求体、返回都记下来（`runs/<id>/t1-proxy.ndjson`），`end` 按步骤写进 `network.json`；启动时就发的请求（deep link 直接打开网页）在 `t1-s0.network.json`。
- **mock**：用例写了 `mock` 的，命中的请求直接回假数据，不连真服务器（后端没部署也能测前端），跨域需要的响应头和 OPTIONS 预检请求都自动补上。写法和来源见 `docs/tests.md`「只测前端：接口用假数据」，假数据可以用 `mock.py save` 从这条路线的 `network.json` 里存。`close` 会打印每条规则命中几次、没用到的规则（接口地址变了，或用例没走到：这条用例可能打的是真接口）。

mitmproxy 的根证书在起代理时自动装进模拟器。设备不信任它时，这些域名的请求根本发不出去（页面是网络错误）。某个域名 TLS 握手失败、而且同一段时间里一次成功的请求都没有，`end` / `close` 会提示「请求没发出去」，回放判 `env`：这是环境问题，不判产品。有过成功请求的域名，偶尔的握手中断（App 重启时断开之类）不算。

注意：

- **只支持模拟器**。真机要手动在 Wi-Fi 里设代理、装证书，还没接；用例写了 `mock` 却配的真机，`open` 会停下。
- 用了 `mock` 的用例只判前端（页面怎么显示、前端怎么校验、发了什么请求）。改数据的结果、后端规则，用不带 `mock` 的用例走真实接口测。
- `--keep-state` 不重启 App，之前已经连上的请求可能不走代理，带 `mock` 的用例不要用。
- 代理开着时，这台 Mac 上别的程序访问这些域名也会经过代理。Chrome 系浏览器（ego 也是）连代理时自报带 `Chrome/` 的 User-Agent，原样放行，不解密、不记录、不换假数据（Chrome 有时干脆直连、不经过代理，也一样不受影响），同时在跑的 Web 测试不受影响。iOS 的 WKWebView（含 iPad 的桌面版网页）不带 `Chrome/`，照常处理。Safari 和 Mac 上其他用系统网络库的程序没验证，可能因为不信任证书连不上这些域名，测完就恢复。
- 同一时间整台 Mac 只能有一条用例用代理（PAC 是系统设置）。中途崩了、会话没 `close` 时，这些域名在 Mac 上会连不上：跑 `proxy.py stop` 还原，`proxy.py status` 看现在的状态。
- 抓不到的请求：原生代码做了证书校验（certificate pinning）的；不走系统网络设置的，比如 Flutter 里 Dart 的 `HttpClient` / Dio（默认不读系统代理）、自己建的 socket。WebView（WKWebView）的请求都能抓到。
- 要看网页的控制台、DOM 时：测试包打开 WKWebView 的 `isInspectable`（iOS 16.4+），在 Mac 的 Safari「开发」菜单里看。这是人看的，不进自动证据。

## 没配代理时的请求证据

不配 `proxy`，`network.json` 只有 App 日志里解析出的请求（`source: app-log`）：原生代码的请求在模拟器的系统日志里有地址，方法、状态码、返回只有 App 自己打日志时才有；WebView 里网页的请求不在 App 日志里，拿不到。这时改了数据的结果用查询接口核对，「没发某个请求」判不了。

## Android、macOS

agent-device 也能测 Android 和 macOS。已经有别的执行工具的平台（比如 App 自己的 MCP）继续用那个，`executors` 里按 `app_<device>` 分开写。代理目前只支持 iOS 模拟器。
