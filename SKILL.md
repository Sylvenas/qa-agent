---
name: qa-agent
description: 测试智能体：在测试环境端到端测 web 功能、iOS App（含 App 里的网页 / WebView）和接口，先列字段地图、需求清单画范围图给人确认，写用例并做写入前检查、按用例执行留证据、另起 agent 核对、出测试报告和结果图、录制回放、造数和清理、只测前端时用接口假数据，并维护项目的 QA 知识库。当用户说「帮我测一下这个需求」「AI 测试 / 自测 / 端到端测试」「提测前跑一遍」「修完复测」「按 case 测」「重放上次的用例」「出测试报告」「这个需求要测哪些」「范围图」「在 iOS 模拟器上测」「测 App 里的网页」「测一下这个接口」「接口测试」「权限测试」「e2e test this PR」，或给了 Jira、PR、PRD、Slack 讨论加一句要测，或提到 qa-agent、.qa-agent 时使用；项目里还没有 .qa-agent/ 的，先用它的 init 建。替代已废弃的 feature-test、ego-case-replay、web-e2e-verification。不用于：生产环境、单元测试、只在 localhost 上看一眼。
---

# qa-agent

> 现状（2026-11-30）：定范围（字段地图、需求清单、范围图和结果图）、用例检查、知识沉淀、录制回放、测试报告、造数和清理、接口假数据可用；Web 用 ego，ArcSite 跨平台 App（macOS、Windows、Android）用 ArcSite 的 agent MCP（本分支 arcsite 专有），iOS App（含 WebView）用 agent-device，App 里网页的请求证据和 mock 走 mitmproxy 代理（只支持模拟器）；接口用例用 Hurl 的写法、在 ego 里按角色发请求（executors/http）。缺的部分如实告诉用户。

两层：
- **引擎**（本 skill 的目录，加载时显示的 Base directory；装在 `~/.claude/skills/qa-agent`）：方法、脚本、执行工具、文档、新项目模板。下面写 `$E` 指它，写命令时用 `~/.claude/skills/qa-agent`（允许列表按这个写）；那个路径不存在时用实际目录。
- **项目**（被测项目里的 `.qa-agent/`）：配置、知识库、用例、录制、造数接口、运行记录。下面写 `.qa-agent/` 指它。

脚本都在项目目录里跑，从当前目录往上找 `.qa-agent/config.yaml`：`python3 $E/scripts/<脚本>.py …`。
格式说明在 `$E/docs/`：定范围（字段地图、需求清单、范围图）`scope.md`，用例和功能地图 `tests.md`，知识库 `knowledge.md`，录制 `replays.md`，`run.json` `scripts.md`，报告 `report-template.md`。一次运行的完整步骤见 `$E/README.md`「一次运行怎么走」。

## 第一次在项目里用

先在项目目录里跑 `python3 $E/scripts/doctor.py`，按 ❌ 逐项补齐，全绿或只剩 ⚠️ 再开始测。每一项对用户怎么说：

1. **没有测试目录**：问「这个项目的测试环境网址是什么？」，跑 `python3 $E/scripts/init.py --web <网址>`。再问要测哪个功能，写进 `config.yaml` 的 `targets`。
2. **登录核对（`identity`）没填**：先在项目代码里找前端拿「当前登录用户」的接口（常见的如 `/me`、`/user/info`），把接口和返回里邮箱、姓名、组织的字段路径填进去；找不到再问用户。公开页面写 `identity: null`。
3. **没有测试账号**：问「这次测试要用哪几个角色？每个角色的测试账号和密码是什么？」然后：
   - 请用户在 ego 里给每个角色建一个 profile（ego 不能用脚本建，只能手动：在 ego 里新建 profile，名字比如「QA-管理员」），告诉你 profile 名；
   - 你在那个 profile 里打开测试环境的登录页，用账号密码登录；
   - 把角色 key、profile 名、账号邮箱填进 `knowledge/accounts.local.md`（不进 git）；
   - 跑 `doctor.py --login` 确认每个角色登录的是对的人。
   密码只在这一次登录时用，不写进任何文件（账号表、`run.json`、知识库、报告、提交说明都不写）。之后靠 ego profile 里保存的登录态，过期了再问用户要。
4. **没有 ego、又要测网页**：告诉用户「网页测试要用 ego lite，请到 https://lite.ego.app/ 下载安装，按它的引导走完，好了告诉我」，等用户说好再继续。只测 App、接口的不用装。
5. **格式版本旧**：跑 `python3 $E/scripts/init.py --upgrade`，把它列出的「要你处理」逐条处理。
6. **要测 iOS App**：按 `$E/executors/agent-device/README.md`「准备」配 `config.yaml` 的 `executors`、`agent_device`；没有 agent-device 就跑 `npm install -g agent-device`。Xcode 要和 macOS 版本配套，runner 起不来、点击没反应多半是 Xcode 太旧，请用户升级，不要自己装。

## 每次开始前

1. 跑 `doctor.py`（要用账号时加 `--login`），有 ❌ 先按上面处理。
2. 读项目的 `.qa-agent/README.md`（项目特有的说明）、`config.yaml`、`knowledge/accounts.local.md`、`data.local.md`。
3. 跑 `python3 $E/scripts/qa.py env`，记下它打印的 JSON（引擎和项目路径、测试环境地址、登录核对 `identity`、个人标识 `user`、造数配置），写 ego 脚本时要用。
4. 跑 `python3 $E/scripts/knowledge.py select --platform <平台> --page <被测页面路径>`。它输出的规则整个运行期间都要遵守，和用例冲突时以规则为准；已生效的记录可以当依据，候选和待复核的只当线索。

## 定范围、写用例

先定范围，按 `$E/docs/scope.md`「一次怎么走」：

- 已有功能的回归：清单是功能的字段地图（页面 + 代码列出页面上有什么）。
- 新需求（给了 PRD、Jira、Slack 讨论，或用户在对话里讲了要做什么）：清单是需求清单（每条带原话和出处，和代码改动对账），再加上被改到的功能的字段地图。
- `scope.py check` 没有错误后，`scope.py draw <功能> [--req …] --run <id>` 出范围图交给用户。有蓝色实心的格子（要你判断）就在消息里逐条问、等答复；没有就说一声，接着写用例。
- 只复测一个已知问题、只重放录制时，可以不画范围图。

再按 `$E/docs/tests.md`「写用例的顺序」写用例：

1. 有代码改动（PR、分支）时，先跑 `python3 $E/scripts/cases.py scope --diff <仓库>=<范围>`，按它列出的流程挑用例；没有用例的流程才补写。仓库是 `config.yaml` 的 `code` 里的名字。
2. 补写前看范围图里要补用例的项、功能地图和 `cases.py coverage <功能>`：按流程的必测清单写，测不了的在功能地图「不测」里写原因。功能还没有功能地图的，先按用户能做的事写一份；新功能先在 `config.yaml` 的 `targets` 里加一项。
3. 写新 `expect` 前先只读看一遍页面（打开、展开、看默认值，不保存），文案和默认值以代码里找得到的为准，找不到的标 `现状`。细则见 `docs/tests.md`「写用例的顺序」第 2 步。
4. 每个 `expect` 标 `basis`；测到字段地图的项写 `items`，验证需求条目的写 `req`（`basis` 要有 需求）。需求、通用规则和代码不一样时，预期按需求或通用写，代码的做法写进 `conflict`，不要照着代码改预期。
5. 用例会造数据的写 `teardown`（类型要是项目造数接口能删的，删不掉的 lint 会报错：先停下问用户）；页面状态用真实数据造不出来、只测前端的写 `mock`。
6. 写完跑 `python3 $E/scripts/cases.py lint tests/<平台>/<功能>`，给了需求就加 `--from tests/需求/<名字>.yaml`（需求清单里要测条目的原话）。有错误先改，不能执行。

## 执行

执行工具的用法在 `$E/executors/<名字>/README.md`（项目自己的在 `.qa-agent/executors/<名字>/`），按 `config.yaml` 的 `executors` 和用例的 `platform` 选。
App 用例（`platform: app`）的执行工具按 `executors` 里的 `app_<device>`，没有再看 `app`。ArcSite 在 macOS、Windows、Android 上用 ArcSite 的 agent MCP：`python3 $E/scripts/arcsite.py open / begin / call / end / close` 为每条用例起一个自己的 MCP 服务、每步取证（截图、界面树、图纸数据），`close` 存成 scenario、`promote` 存成录制，回放跑 `scenario_run`，见 `$E/executors/arcsite-mcp/README.md`；操作 App 先读 `arcsite:arcsite-mcp-guide`。iOS 用 agent-device：`python3 $E/scripts/device.py open / begin / end / close` 开会话和每步取证，中间的操作直接用 agent-device 命令，见 `$E/executors/agent-device/README.md`。App 里的网页（WebView）也走这条路线，不拿 ego 测：请求证据和 mock 靠 mitmproxy 代理（项目配 `agent_device.proxy`，`device.py` 自动起停），回放用 agent-device，见同一文件。
接口用例（`platform: api`）用 Hurl 的写法写 `runs/<id>/<编号>.hurl`，`python3 $E/scripts/api.py run` 在 ego 里按角色的 profile 发请求、每步留证据，核对通过后 `api.py promote` 存成录制，见 `$E/executors/http/README.md`。和 Web、App 是三条独立路线，不混用；每个被测接口过一遍 `tests/checklists/接口.md`（通用检查和权限矩阵）。
Web 用例由 AI 执行时，用 `$E/executors/ego/evidence.mjs` 核对身份（`whoami(page, 邮箱, env.identity)`）、每步留证据（截图、请求和返回、页面状态含表单字段的值）、判断「没发请求」，不要自己再写一份；用法在文件开头。它会等这一步的请求都返回、页面停下来再取证；`state.settle.settled` 为 false 的证据不全，加大 `settleMs` 重取这一步，不拿它判对错。运行编号用 `python3 $E/scripts/qa.py run-id` 领。

0. **造数和清理**：运行开始先跑 `python3 $E/scripts/data.py sweep`，清掉以前运行没删掉的测试数据。每条用例有 `setup` 的先跑 `data.py setup <用例> --run <id> --test <编号>`，按它打印的编号和名字执行；结束跑 `data.py teardown <用例> --run <id>`，前面的步骤失败了也要跑。AI 自己的 ego 脚本里也可以直接用 `$E/executors/ego/data.mjs` 的 `load()`（用法在文件开头）。界面上填的名字用「<前缀> <运行编号> …」（前缀是 `env.data.prefix`，运行编号带个人标识，如 `20261130-01-xt`：测试账号是大家共用的，清理时靠它只删自己造的）。
   用例有 `mock`（只测前端、接口用假数据）的：Web 用例执行前跑 `python3 $E/scripts/mock.py rules <用例> --out runs/<id>/<编号>-mock.json`，在 ego 脚本里用 `$E/executors/ego/mock.mjs` 开拦截，结束时 `stop()`；App 用例不用手动做，`device.py open` 起代理时就换上，`close` 时停。这类用例只判前端，见 `docs/tests.md`「只测前端：接口用假数据」。
1. **先回放**：要测的用例有录制（`.qa-agent/replays/` 下同名 json；App 的录制还有同名 `.ad`）就先跑 `python3 $E/scripts/replay.py <录制或目录>`。结论是 `pass`、`known-bug` 的不用再跑。
2. **AI 只接手其余的**，按 `docs/replays.md` 的「谁接手」处理：
   - `miss`：从这一步开始由 AI 执行。页面确实改了，就改这一步的录制，并在运行记录里提出 `procedure` 记录（`supersedes` 被推翻的旧记录）。
   - `fail`：AI 按用例从失败那一步执行一遍，核对是真退化还是录制写错；真退化记 bug，录制写错就改录制。
   - `stale`、没有录制的：AI 按用例完整执行。
   - `fixed?`：AI 确认已知 bug 是否已修，修了就更新知识、去掉用例的 `known-bug` 标签和录制的 `known_bug`。
3. **核对**：AI 执行的步骤，另起一个 agent 只看证据核对，每个 `expect` 都要给「通过」或「不通过」。给不出确定结论的不算测过：改写这条 `expect`（`cases.py lint` 过了）再测。`state.json` 里 `settle.settled` 为 false 的一步，核对时直接判「证据不全」，退回重取。回放的步骤不用，检查已经写在录制里。
   - 失败的步骤按这一步的字段判：写了 `bug` 的算已知问题；只有 `conflict` 没有 `bug` 的写进「待拍板」；只有「现状」依据的写「行为变了」，先确认是不是有意改的。
   - 「没有发某个请求」的证据：网络记录要在操作前就开着，操作后再调一次不改数据的查询接口当对照；记录里有对照请求、没有那个保存请求，才算没发。只有一个空的网络记录判不了，不能算通过。
   - 同一个检查修了 3 轮（改用例、改录制或重测）还过不去就停下，把三轮各试了什么写进「待拍板」交给用户，不要继续试。
4. **录制**：AI 执行并核对通过的用例，按 `docs/replays.md` 写录制（App 用例用 `device.py promote` 从执行记录生成）；检查从核对通过的证据里提炼成确定条件，环境里会变的值用快照引用，不写死，不用 `sleep`。写完先跑 `cases.py lint <录制>`，再跑 `replay.py <录制> --verify`，连跑两遍全过才算定型。
5. **不能改弱**：为了让用例或录制通过而删预期、加 known-bug、把依据降成现状、放宽检查的，`cases.py lint` 会报错。先把改动和原因给用户看，用户同意后才写 `weaken_note`。

## 收尾

- 画结果图：写好 `run.json` 后跑 `python3 $E/scripts/scope.py draw <功能> [--req …] --run <id> --result`（这次画过范围图的都要画），再生成报告，报告开头会链到两张图。
- 写报告：按 `$E/docs/report-template.md` 把结论、问题、没测完的、待拍板、阶段用时、知识变化写进 `run.json`，跑 `python3 $E/scripts/report.py <run 编号>` 生成 `报告.md`，把它交给用户。
- 自己造的测试数据按项目的 `knowledge/policies/global.md` 清理：每条用例都跑过 `data.py teardown`；报告的「测试数据」一行由 `runs/<id>/data.json` 自动生成，有没删掉的会列出来。改过的设置改回原值，并在结果里说明。
- 沉淀知识（不要手改 `.qa-agent/knowledge/memory/` 下的文件）：
  1. 在 `run.json` 的 `knowledge` 里写：用到的每条记录这次是成立还是被推翻（`observations`）；学到的新知识（`proposals`），尤其是失败后摸索成功的走法，写成 `procedure`，界面变了导致旧记录被推翻的，用 `supersedes` 替换旧记录。格式见 `$E/docs/scripts.md`。
  2. 先跑 `python3 $E/scripts/knowledge.py apply <run 编号> --dry-run` 看变化，再去掉 `--dry-run` 正式写入。
  3. 把变化清单和 `git diff .qa-agent/knowledge` 交给用户审；用户要确认或否决的，用 `approve` / `reject`。
- 选知识时标了「待复核」（代码改过）的记录，重读相关代码：仍成立就 `recheck --note <依据>`；不成立就在运行记录里写推翻，或提出新记录替换它。
- 业务知识（产品怎么设计的、代码在哪）不写进引擎；项目特有的测试做法写进项目的 `.qa-agent/README.md` 或知识库。
