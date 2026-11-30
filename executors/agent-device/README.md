# agent-device（iOS App 和 App 里的网页）

用 [callstack/agent-device](https://github.com/callstack/agent-device)（MIT）在 iOS 模拟器或真机上操作被测 App。App 里用 WebView 打开的网页也用它测：网页内容在系统的无障碍树里，和原生界面一样按文字、角色找元素。

## 准备

- 装：`npm install -g agent-device`（Node 22+）。iOS 还要 Xcode 和模拟器，**Xcode 要和 macOS 版本配套**：太旧时 agent-device 的 XCTest runner 起不来（`snapshot` 超时）或能读不能点（`press` 报 lost its transport response），升级 Xcode 才能解决。真机要信任这台电脑、打开开发者模式。
- 第一次在一台设备上用会构建 runner，要几分钟。先跑一次：
  `agent-device prepare ios-runner --platform ios --device "<设备>" --timeout 900000`
- 项目 `config.yaml`：

  ```yaml
  executors:
    app_ios: agent-device          # 用例 platform: app、device: ios 时用它；app_<device> 比 app 优先
  agent_device:
    command: [agent-device]        # 可选：换成封装了 agent-device 的入口
    ios: { device: "iPhone 16", app: com.example.app }   # 模拟器名或 UDID；被测 App 的 bundle id
  targets:
    settings-web:
      platform: app
      device: ios
      link: myapp://settings/web   # 可选：直接打开这一页的 deep link
  ```

- 测试包要先装在设备上、登录好要测的账号。账号和设备的对应写进 `knowledge/accounts.local.md`；App 的登录态留在设备上，过期了请用户重新登录，密码不写进任何文件。
- `doctor.py` 会查 agent-device 在不在、设备在不在、App 装没装（`device.py check`）。

## AI 执行一条用例

在项目的 `.qa-agent/` 目录下跑：命令里的 `tests/…`、`replays/…`、`runs/…` 都相对它。运行编号用 `qa.py run-id` 领。下面 `<id>` 是运行编号，`t1` 是这条用例在本次运行里的编号。
选知识用 `knowledge.py select --platform app --page <target>`（target 是 config.yaml 里这个功能的 key）。

```bash
python3 ~/.claude/skills/qa-agent/scripts/device.py open tests/app/<功能>/01-xxx.yaml --run <id> --test t1
# 重启 App（--keep-state 不重启），打印会话名（qa-<id>-t1）和第一屏的元素，第一屏存成 t1-s0.png / t1-s0.ui.txt。之后每一步：
python3 ~/.claude/skills/qa-agent/scripts/device.py begin s1 --run <id> --test t1
agent-device press 'label="Save"' --settle --session qa-<id>-t1     # 操作都带 --session
agent-device wait text "Saved" 5000 --session qa-<id>-t1             # 网络返回后才出现的结果：等它出现
python3 ~/.claude/skills/qa-agent/scripts/device.py end s1 --run <id> --test t1
# 用例结束，失败了也要跑：
python3 ~/.claude/skills/qa-agent/scripts/device.py close --run <id> --test t1
# 核对通过后存成录制：
python3 ~/.claude/skills/qa-agent/scripts/device.py promote --run <id> --test t1 --to replays/app/<功能>/01-xxx
```

- **先核对账号**：第一屏 `t1-s0` 上看得到当前账号就用它；看不到的，第一步先打开项目 README 写的「看当前账号」的位置（个人中心、设置页），这一步的证据就是核对。README 没写的，找到后补进去。登错人就停下请用户处理。账号和角色的对应写在 `knowledge/accounts.local.md`：App 不用 ego profile，那一列留空，明细里写账号邮箱和登录在哪台设备上。
- **写预期前只读看一遍**：另开一个会话看，不保存、不提交，看完关掉：
  `agent-device open <bundle id> --platform ios --device "<设备>" --session look-<id>`，按需 `press` / `back`，截图存 `agent-device screenshot runs/<id>/look-<名字>.png --session look-<id>`，最后 `agent-device close --session look-<id>`。
- **操作前的样子**：上一步的证据就是这一步的「操作前」，第一步的是 `t1-s0`。
- **找元素**：用 `open`、`--settle` 打印的 @ref，或者 `label="Save"`、`role=button label="Save"`、`id="…"` 这类选择器；坐标只在无障碍树里没有这个元素时用。界面一变 ref 就失效，用最新一次输出里的。
  网页里输入框的名字常常和旁边的文字一样，`label="Project Name"` 会同时匹配两个（报 AMBIGUOUS_MATCH），加上角色：`role="textfield" label="Project Name"`（`snapshot` 里显示成 text-field，两种写法都认）。
- **返回上一页**：`agent-device back --settle`，会录进 `.ad`、能回放。要测的就是页面上某个返回按钮本身时，才点那个按钮，带上角色：`press 'role="button" label="…"'`（导航栏标题常和返回按钮同名）。
- **等结果、做检查**：点进新页面、网页加载、网络返回后才出现的结果，用 `wait text "…" 5000` 等它出现，不要用 `wait 1000` 这种只等时间的。这些 `wait` 会录进 `.ad`，回放时就是检查，所以预期里每个看得见的结果都要有一条。按选择器等（`wait 'label="…"'`）在回放时会核对录制时的元素身份，换个页面再回来常对不上；`promote` 会把只按名字等的改成 `wait text`。
- **填字**：`fill <目标> "<文字>"` 是替换，`type` 是在已经聚焦的输入框后面追加。清空没有专门的命令，用界面上的清除按钮。
- **证据**：`end` 先等界面停下来（默认最多 10 秒），再在 `runs/<id>/` 留下：
  - 截图 `t1-s1.png`、无障碍树 `t1-s1.ui.txt`；
  - `t1-s1.state.json`：等待结果、前台 App、系统弹窗、看得见的文字（滚动条这类不算）、输入框和值（空的是 `""`）、按钮、有没有 WebView、请求数、完整日志的路径；
  - `t1-s1.network.json`：这一步的请求，一个请求一条（`url`、`method`、`status`，`log` 是对应的原始日志行和行号，行号是完整日志里的）；
  - `t1-s1.log`：这一步的 App 日志，太长时只留头尾和带网址的行，省略处写了行号。
  `state.settle.settled` 为 false 的证据不全，加大 `--settle-ms` 重取，不拿它判对错。
  同一个页面在不同步里抓到的界面树结构可能不一样（agent-device 有时换一种读法），跨步骤比较看文字和截图，不比树的结构。
- **核对**：交给核对 agent 的就是这些文件。看得见什么按截图和 `ui.txt` 判；输入框的值按 `state.json` 的 `fields` 判。
- **录制**：`open` 时就开始把操作录成 `runs/<id>/t1.ad`（取证用的命令不录），`close` 时写出。核对通过后 `device.py promote` 存成录制：每一步开头标好 `# qa-step`，App 换成 `${APP}`、运行编号换成 `${RUN}`，并把每一步的预期和录到的检查并排打出来，没进检查的看得见的结果在 `.ad` 里补 `wait text`；再按 `docs/replays.md`「App 的录制」检查、连跑两遍。
- **请求类预期**：预期里说到请求（「发了 /api/… 请求」）的，App 回放核对不了，只能 AI 执行时按 `network.json` 或查询接口核对；`cases.py lint` 会对这类步骤提醒。

## App 里的网页（WebView）

- **能测的**：网页上看得见的文字、输入框、按钮，点、填、等结果，做法和原生界面一样。进没进 WebView 看 `state.json` 的 `webview`。
- **请求和返回拿不到**：agent-device 的 `network` 只解析 App 日志里打出来的请求，WebView 里网页发的请求不在 App 日志里（实测：请求到了服务端，App 日志里一条都没有），`network.json` 会是空的。所以：
  - 改了数据的，用不改数据的查询接口或项目造数接口的查询去核对，查询结果存进 run 目录当证据；
  - 「没发某个请求」判不了，不能算通过；
  - 网页自己的逻辑（校验、接口参数、报错）用 ego 打开同一个网页按 Web 用例测；App 里只测 App 和网页之间的事：入口、带过去的参数和登录态、返回键、网页调用 App 的能力。
- 要看网页的控制台、DOM、请求细节时：测试包打开 WKWebView 的 `isInspectable`（iOS 16.4+），在 Mac 的 Safari「开发」菜单里看。这是人看的，不进自动证据。

## 原生页面的请求

原生代码（URLSession）发的请求，模拟器的系统日志里有地址，`network.json` 能列出这一步请求了哪些地址；方法、状态码、返回只有 App 自己打日志时才有。核对改数据的结果，仍以查询接口为准。要不要让测试包打请求日志，是项目的决定，写进项目 README。

## Android、macOS

agent-device 也能测 Android 和 macOS。已经有别的执行工具的平台（比如 App 自己的 MCP）继续用那个，`executors` 里按 `app_<device>` 分开写。
