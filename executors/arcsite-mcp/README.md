# arcsite-mcp（ArcSite 跨平台 App：macOS、Windows、Android）

> 只在 qa-agent 的 `arcsite` 分支上有。iOS 不归这里管，见 `executors/agent-device/`。

用 ArcSite 自己的 agent MCP（`arcsite-agent-mcp`，ArcSite 插件里的那个服务）操作用 `-m` 编出来的 ArcSite。和通用的设备工具比，它看得见画布：`drawing_page_state` 直接读图纸里的元素和几何，画墙、放门窗、改样式都有专门的工具，录制回放（scenario）还会逐步核对图纸变化。

每条用例由 `scripts/arcsite.py` 单独起一个 MCP 服务（常驻进程），不用会话里的 ArcSite MCP：会话里的服务从启动起就记录所有调用，探索时的操作会混进录制；单独起的服务一条用例一份干净的记录，取证也由脚本自己做。

## 准备

- **用 `-m` 编被测 App**（带 agent MCP 驱动，只能用于测试，不能和 `-e production` 一起）：
  - macOS：`ar-build.sh -p macos … -m`，或本机脚本 `run-arcsite-macos.sh --agent`（只编不启动），产物是 `arcsite_flutter/build/macos/Build/Products/Debug/ArcSite.app`。
  - Windows：`ar-build.ps1 -m`；Android：`ar-build.sh -p android … -m` 出 apk。
  - App 要登录好测试账号（MCP 启动的 App 用这台机器上已有的登录态）。
- **MCP 服务**：Claude 里装了 ArcSite 插件就有，`arcsite.py` 自己会找（`~/Library/Application Support/Claude/…/server/arcsite-agent-mcp`，取最新的）；找不到时在 config 里写 `server`。
- 项目 `config.yaml`：

  ```yaml
  executors:
    app: arcsite-mcp          # macOS / Windows / Android 的 ArcSite
    app_ios: agent-device     # iOS 走 agent-device
  arcsite_mcp:
    # server: /path/to/arcsite-agent-mcp   # 可选
    # window: visible                       # 可选：看得见 App 窗口（默认 background，不抢焦点）
    macos: { app: ~/Developer/flutter_app/arcsite_x/arcsite_flutter/build/macos/Build/Products/Debug/ArcSite.app }
    # windows: { app: C:/…/ArcSite.exe }
    # android: { apk: /…/app-debug.apk, device: <adb serial> }
  targets:
    drawing-mac:
      platform: app
      device: macos
  ```

- `doctor.py` 会查 MCP 服务、`-m` 的 App 在不在（`arcsite.py check`）。

## AI 执行一条用例

先读 `arcsite:arcsite-mcp-guide` skill：App 里每个界面、画布、面板怎么操作以它为准（画之前先设工具样式、门窗先选中再拖、哪些按钮会上传云端……）。在项目的 `.qa-agent/` 目录下：

```bash
E=~/.claude/skills/qa-agent/scripts
python3 $E/arcsite.py open tests/app/<功能>/01-xxx.yaml --run <id> --test t1   # 起服务、启动 App，第一屏存成 t1-s0
python3 $E/arcsite.py tools --run <id> --test t1                               # 能用的工具和参数
python3 $E/arcsite.py begin s1 --run <id> --test t1
python3 $E/arcsite.py call create_project '{"name": "AI-QA 261201-165944 画房间"}' --run <id> --test t1
python3 $E/arcsite.py call create_drawing '{"name": "画房间", "units": "Feet"}' --run <id> --test t1
python3 $E/arcsite.py end s1 --run <id> --test t1                              # 取证
# …每一步 begin、call、end
python3 $E/arcsite.py close --run <id> --test t1        # 按 begin 的位置存成 scenario（每一步一段），关 App、停服务
python3 $E/arcsite.py promote --run <id> --test t1 --to replays/app/<功能>/01-xxx   # 核对通过后
```

- **一次只能开一条**：同一台机器上同时只能跑一个 ArcSite。`open` 发现别的会话还开着会停下；用完一定 `close`，存不成录制就 `close --no-save`。
- **`call` 的工具和会话里的 ArcSite MCP 一样**，`appId` 自动带上。能用组合工具（`create_project`、`select_tool`、`place_opening`、`set_tool_style` 这类）就不用点坐标：录制里存的是意图，回放更稳。按 ref、文字、icon、key 点 UI，不按窗口坐标点。
- **名字带时间戳**：建的 project、drawing 名字里写 `yyMMdd-HHmmss`（`AI-QA 261201-165944 画房间`），存录制时变成 `${run.stamp}`，每次回放各用各的，不撞名。前缀用项目的 `data.prefix`。
- **证据**（`end` 先等 App 停下来，再在 `runs/<id>/` 留下）：
  - `t1-s1.png` 截图、`t1-s1.ui.txt` 界面树；
  - `t1-s1.drawing.txt`：在画布上时的图纸数据（工具、选中、元素和几何、历史、单位、图层）。画布上的内容按它核对，不靠截图猜；
  - `t1-s1.state.json`：路由、元素个数、这一步 App 的报错。
- **核对**：另起 agent 按用例的 `expect` 看这些证据。几何按图纸数据的 doc 单位（`units` 一行写了 1 in 是多少 doc）。
- **只读的步骤**（只核对不操作）不成段，回放时由前一段的检查覆盖；`close` 会列出来。同一步重做时再 `begin` 一次没关系，沿用第一次的位置；第一步 `begin` 之前就改了 App 的操作会并进第一段（`close` 会提示）。
- **`close` 存不成时**（MCP 说某个调用改了什么不知道、或某个点击只能按坐标），按它打印的提示处理：没有效果的调用 `save --drop 7,8`，或用 `save --replace '{"7": [{"ui_click": {"text": "Save"}}]}'` 写清楚；存好后再 `close`（不会再存一遍）。处理不了的就换一种操作重做这一步。

## 回放

`replay.py replays/app/<功能>` 和别的录制一起跑：另起一个 MCP 服务跑 `scenario_run`，不调模型，一条半分钟左右。MCP 逐步核对每一步改了什么：路由、弹窗、按用例文字找的 UI、开关状态、图纸元素（墙 1 cm、门窗 5 cm、家具 10 cm 的容差内）。

| 结论 | 什么时候 |
| --- | --- |
| `pass` | 每一步都和录制时一样 |
| `fail` | 某一步做出来和录制时不一样：结论里写着预期什么、实际什么（比如墙的 bounds），交给 AI 核实 |
| `error` | 工具失败、App 没回话、步骤改过（scenario 里每步有指纹，改了参数就跑不了，要重录） |
| `env` | App 没起来（多半是还开着一个 ArcSite）、App 设不成录制要的设置 |
| `flaky` | 第一次没过、重跑过了（Object Snap 开着时拖拽偶尔会吸到别处） |

失败那一段之后的标 `untested`；停下时的截图、界面树、图纸数据和 MCP 的报告（`report.md`）都在证据里。录制是 JSON + 同名 `.scenario.yaml` / `.expected.json`，格式见 `docs/replays.md`「ArcSite App 的录制」。

## 测试数据

建的 project 都叫「AI-QA <时间戳> …」，在测试账号里会同步到云端。用完删：在 App 里删，或用项目的造数接口 `data.py find project "AI-QA 2612"` 找到后 `data.py rm project "<完整名字>"`。回放失败停在中途时也要删。

## 踩过的坑

- **App 比 MCP 服务旧时**，`wall_add_rectangle` 这类组合工具改了什么报不出来，存录制时被拒（「effect unknown」）：换成 `select_tool` + `canvas_drag`，或更新 App 代码重编。启动结果里 `driver x.y.z`、存录制时「this version of the app reports no settings」就是旧的信号。
- **doc 坐标 (0,0) 在画布最下边**，点在边上会报「outside the canvas」：先 `canvas_info` 看可见范围，点画布中间。
- 第一次启动后几秒内 App 会卡一下（报 Input timing），不影响结果。
