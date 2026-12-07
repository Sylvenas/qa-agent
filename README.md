# qa-agent

测试智能体（QA agent）的引擎：
大脑是 Claude Code（`SKILL.md`），执行工具按平台接入（`executors/`），每个被测项目的用例、知识、证据放在项目自己的 `.qa-agent/` 里。

## 装上

**给 agent**：用户让你装这个仓库时，读 [`AGENTS.md`](AGENTS.md) 照做。

自己装：

```bash
git clone https://github.com/Sylvenas/qa-agent.git ~/Developer/qa-agent
python3 ~/Developer/qa-agent/scripts/install.py        # 装 PyYAML、挂到 ~/.claude/skills/qa-agent、装 Playwright 和 Chromium
python3 ~/.claude/skills/qa-agent/scripts/doctor.py    # 自检；在项目目录里跑还会检查项目
```

网页测试（含手机网页 H5）用 [Playwright](https://playwright.dev)，要 Node.js 18 以上，`install.py` 会在 `executors/playwright/` 里装好它和 Chromium，见 `executors/playwright/README.md`；只测 App 的可以不装。iOS App 用 [agent-device](https://github.com/callstack/agent-device)（`npm install -g agent-device`，要 Xcode），App 里网页的请求证据和 mock 还要 [mitmproxy](https://mitmproxy.org/)（`brew install mitmproxy`），见 `executors/agent-device/README.md`。接口用例要 [Hurl](https://hurl.dev)（`brew install hurl`，用它的写法和 `hurlfmt`），请求在浏览器里按角色发，见 `executors/http/README.md`。更新：`git pull` 后看 [`CHANGELOG.md`](CHANGELOG.md)。

## 两层

| 在哪 | 放什么 |
| --- | --- |
| 引擎（本仓库） | `SKILL.md`（流程）、`scripts/`（检查、回放、报告、知识、造数、假数据、初始化）、`executors/`（执行工具）、`docs/`（格式说明）、`templates/project/`（新项目的骨架） |
| 项目的 `.qa-agent/` | `config.yaml`、`knowledge/`、`tests/`、`replays/`、`data/adapter.mjs`、`runs/`（不进 git）；项目专用的执行工具放 `executors/` |

脚本从当前目录往上找 `.qa-agent/config.yaml`（也可以用环境变量 `QA_AGENT_PROJECT` 指定），所以在项目的任何子目录、任何 worktree 里都能跑。

## 新项目

```bash
cd <项目根目录>
python3 ~/.claude/skills/qa-agent/scripts/init.py --web https://test.example.com
```

它建好 `.qa-agent/` 骨架（配置、规则、账号模板、必测清单、造数接口模板），并打印接下来要填的东西。

## 格式版本

项目的 `config.yaml` 有 `format`，引擎在 `scripts/qa_common.py` 的 `FORMAT`。每个脚本开始前都会比一下：
- 一样：照常跑。
- 项目旧：停下，提示 `init.py --upgrade`。升级按 `init.py` 的 `MIGRATIONS` 一版一版改，只改文本、保留注释，最后列出要人手填的地方。
- 项目新（引擎旧）：停下，提示更新引擎。

只加可选字段不升版本；改了会让老项目出错的格式才升，同时在 `MIGRATIONS` 里写升级办法。`init.py --check` 只看版本。

## 一次运行怎么走

1. 在项目目录里：`doctor.py` 没有 ❌；读 `.qa-agent/README.md`、`config.yaml`、`knowledge/accounts.local.md`、`knowledge/data.local.md`；`qa.py env` 拿配置；`knowledge.py select --platform <平台> --page <页面>`，把它输出的规则和记录带进整个运行。
2. `data.py sweep` 清掉以前运行没删掉的测试数据。定范围：按 `docs/scope.md` 列字段地图（回归）或需求清单（新需求），`scope.py draw` 出范围图给人确认。选用例：有代码改动时用 `cases.py scope` 按功能地图挑；缺的用例按 `docs/tests.md`「写用例的顺序」补写，`cases.py lint` 没有错误才执行。按 `platform` 找执行工具，按 `role` 找账号。
3. 有录制的先回放：`replay.py replays/<平台>/<功能>`，不调模型。只有没有录制、或回放结论不是 `pass` / `known-bug` 的用例，才由 AI 按步骤执行（怎么接手见 `docs/replays.md`）。
4. 用例有 `setup` 的先用 `data.py setup` 造好数据；网页用例用 `web.py` 开浏览器会话、每步取证，有 `mock` 的先 `mock.py rules` 生成拦截规则、开会话时带上；App 用例用 `device.py` 开会话、每步取证，`mock` 由它起的 mitmproxy 代理换上。证据写进 `runs/<run-id>/`；用例结束跑 `data.py teardown`，失败了也要跑。
5. 另起 agent，只看证据核对每一步的 `expect`，每条都要给「通过」或「不通过」；给不出确定结论的，是用例没写好，改写后重测。一条用例执行完就用 `qa.py brief` 生成说明交给后台 agent 核对，接着执行下一条。
6. 失败分类：真 bug / 用例问题 / 环境或数据问题 / 工具不稳定。看失败那一步：写了 `bug` 的算已知问题；只有 `conflict` 没有 `bug` 的进「待拍板」；只有「现状」依据的报「行为变了」。
7. 写 `run.json`，`scope.py draw --result` 出结果图，再用 `report.py` 生成给人看的 `报告.md`（写法见 `docs/report-template.md`；回放会自动生成）。
8. 沉淀知识：在 `run.json` 里写清用到的记录是成立还是被推翻、学到了什么新知识，跑 `knowledge.py apply <run 编号>`，把变化清单交给用户审。
9. AI 执行并核对通过的用例，录制成 `replays/` 下的 json，用 `replay.py --verify` 连跑两遍全过才算定型。

## 脚本

| 脚本 | 做什么 |
| --- | --- |
| `install.py` | 装依赖（PyYAML、Playwright 和 Chromium）、挂成 skill；`--allow-permissions` 加允许列表 |
| `doctor.py` | 自检：引擎、工具、当前项目缺什么；`--login` 核对每个角色的登录态（配了自动登录的顺手登好） |
| `accounts.py` | `list` 看每个角色的账号、能不能自动登录、用来做什么（不打印密码） |
| `init.py` | 新项目建 `.qa-agent/`；`--upgrade` 升级格式；`--check` 看版本 |
| `qa.py` | `env` 打印项目配置（地址、域名、登录核对、造数）；`run-id` 领运行编号；`brief` 打印交给核对 agent 的说明 |
| `web.py` | 网页：开浏览器会话、每步取证（`open` / `step` / `run` / `close`）、核对登录态（`auth`）、生成录制草稿（`promote`）、回放 Playwright 录制 |
| `scope.py` | 定范围：检查字段地图和需求清单、和代码改动对账（`check`），画范围图和结果图（`draw`） |
| `cases.py` | 用例写入前检查（`lint`）、功能地图覆盖（`coverage`）、按代码改动挑用例（`scope`） |
| `knowledge.py` | 知识库的选取、按运行结果沉淀、人工确认、过期检测 |
| `replay.py` | 按录制回放（网页、App） |
| `device.py` | App 用例用 agent-device 执行时的会话和取证 |
| `report.py` | 从 `run.json` 生成 `报告.md` |
| `data.py` | 造数和清理（通用部分在 `executors/web/data.mjs`，每类数据怎么造在项目的 `data/adapter.mjs`） |
| `mock.py` | 只测前端时的接口假数据：从真实证据存、按用例生成规则、和真实返回比字段 |
| `api.py` | 接口用例：按 Hurl 写法的 `.hurl` 在浏览器里按角色发请求、取证、存成录制 |
| `proxy.py` | App 用例的请求代理（mitmproxy）：WebView 请求的证据、App 用例的 mock；由 `device.py` 和回放自动起停，手动只用 `status` / `stop` |

## 执行工具

| 目录 | 状态 |
| --- | --- |
| `executors/playwright/` | 网页（含 H5）的执行工具：浏览器、角色的登录态、AI 执行的会话、回放 `.spec.mjs` 录制 |
| `executors/web/` | 网页的通用部分：取证（`evidence.mjs`）、旧 JSON 录制的回放、造数、接口假数据 |
| `executors/ego/` | 旧的网页执行工具（`executors.web: ego` 时才用，不再维护） |
| `executors/http/` | 接口：执行器（`runner.mjs`，Hurl 写法的断言和取值）、写法和权限矩阵 |
| `executors/agent-device/` | iOS App 和 App 里的网页（WebView）：会话、取证（`scripts/device.py`）、mitmproxy 代理的插件（`proxy_addon.py`，证据和 mock）、`.ad` 录制回放 |
| `executors/http/` | 接口测试：规划中 |

项目专用的执行工具（比如某个 App 自己的测试服务）放项目的 `.qa-agent/executors/<名字>/`，不进引擎：

- `config.yaml` 的 `executors` 里写它的名字（如 `app: <名字>`），录制 JSON 的 `driver` 也写这个名字。
- 目录里放 `executor.py`，引擎按名字加载它，把这些转交过去（都可选）：
  - `replay_case(qa, cfg, rec, rec_path, run_dir, run_id, test_id, timeout)`：回放一条录制，返回 `{verdict, detail, steps, cleanup}`，和引擎自带的回放一样；`replay.py` 照常重跑、判已知 bug、出报告。
  - `lint_recording(path, rec, old)`：检查录制的格式，返回 `{"problems": [(级别, 步骤, 说明)], "weak": [比上次提交改弱的地方]}`；`old(p)` 给出文件在上次提交里的内容。
  - `lint_case(case, cfg)`：检查用例（设备、配置齐不齐），返回 `[(级别, 步骤, 说明)]`。
  - `doctor(qa, cfg)`：自检，返回 `[("ok" | "warn" | "fail", 说明, 下一步)]`。
- 加载时引擎的 `scripts/` 在 `sys.path` 里，可以直接 `import qa_common`、`accounts`。操作、取证、存录制的命令行脚本和说明（`README.md`）也放在这个目录。
- 录制的附带文件用两段后缀（如 `<名字>.expected.json`）：扫目录找录制时会跳过。

## 改引擎

改了 `scripts/`、`executors/` 之后先跑 `python3 tests/run.py`（约 40 秒），见 `tests/README.md`。
