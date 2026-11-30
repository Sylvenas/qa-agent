# 更新记录

每一版写清：改了什么、要不要升级项目格式（要的话在项目里跑 `init.py --upgrade`）。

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
