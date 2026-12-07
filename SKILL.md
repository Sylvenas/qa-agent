---
name: qa-agent
description: 测试智能体：在测试环境端到端测 web 功能（含手机网页 H5）、iOS App（含 App 里的网页 / WebView）和接口，先列字段地图、需求清单画范围图给人确认，写用例并做写入前检查、按用例执行留证据、另起 agent 核对、出测试报告和结果图、录制回放、造数和清理、只测前端时用接口假数据，并维护项目的 QA 知识库。当用户说「帮我测一下这个需求」「AI 测试 / 自测 / 端到端测试」「提测前跑一遍」「修完复测」「按 case 测」「重放上次的用例」「出测试报告」「这个需求要测哪些」「范围图」「在 iOS 模拟器上测」「测 App 里的网页」「测一下这个接口」「接口测试」「权限测试」「e2e test this PR」，或给了 Jira、PR、PRD、Slack 讨论加一句要测，或提到 qa-agent、.qa-agent 时使用；项目里还没有 .qa-agent/ 的，先用它的 init 建。替代已废弃的 feature-test、ego-case-replay、web-e2e-verification。不用于：生产环境、单元测试、只在 localhost 上看一眼。
---

# qa-agent

> 现状（2026-12-05）：定范围（字段地图、需求清单、范围图和结果图）、用例检查、知识沉淀、录制回放、测试报告、造数和清理、接口假数据、测试账号自动登录和切换可用；网页和手机网页（H5）用 Playwright（executors/playwright），iOS App（含 WebView）用 agent-device，App 里网页的请求证据和 mock 走 mitmproxy 代理（只支持模拟器）；接口用例用 Hurl 的写法、在浏览器里按角色发请求（executors/http）。ego 是旧做法，项目写了 `executors.web: ego` 才用。缺的部分如实告诉用户。

两层：
- **引擎**（本 skill 的目录，加载时显示的 Base directory；装在 `~/.claude/skills/qa-agent`）：方法、脚本、执行工具、文档、新项目模板。下面写 `$E` 指它，写命令时用 `~/.claude/skills/qa-agent`（允许列表按这个写）；那个路径不存在时用实际目录。
- **项目**（被测项目里的 `.qa-agent/`）：配置、知识库、用例、录制、造数接口、运行记录。下面写 `.qa-agent/` 指它。

脚本都在项目目录里跑，从当前目录往上找 `.qa-agent/config.yaml`：`python3 $E/scripts/<脚本>.py …`。
格式说明在 `$E/docs/`：定范围（字段地图、需求清单、范围图）`scope.md`，用例和功能地图 `tests.md`，知识库 `knowledge.md`，录制 `replays.md`，`run.json` `scripts.md`，报告 `report-template.md`。一次运行的完整步骤见 `$E/README.md`「一次运行怎么走」。

## 已有项目、测一个网页功能：最短路径

项目里已经有 `.qa-agent/`、`doctor.py` 没有 ❌ 时（最常见的情况），按这个顺序做；文档只在做到那一步时读括号里那一节，别的不用先读：

1. 「每次开始前」的 4 步。
2. `config.yaml` 的 `targets` 加这个功能。页面上会建数据、造数接口（`data/adapter.mjs`）还没有这个类型的，照里面已有的类型补一个，id 一律当字符串传；只改共用设置、不建数据的，按 `docs/replays.md`「只改共用设置、不造数据的功能」存快照、每条用例结束前还原。
3. 字段地图 → 范围图（`docs/scope.md`「一次怎么走」「字段地图怎么列」）→ 功能地图和用例（`docs/tests.md`「写用例的顺序」「功能地图」，格式照同项目已有功能的用例）→ `cases.py lint`。
4. 执行（`executors/playwright/README.md`「AI 执行一条用例」）：每条执行完跑 `qa.py brief`，交给后台 agent 核对，接着执行下一条。
5. 录制（`docs/replays.md`「网页的录制（Playwright）」）：`web.py promote` → 补检查 → `cases.py lint` → `replay.py --verify`。
6. 收尾：结果图、`report.py`、`knowledge.py apply`（`run.json` 的格式见 `docs/scripts.md`）。

不用读：「第一次在项目里用」、App 和接口路线的文档、旧的网页录制（JSON 动作）、`docs/knowledge.md` 全文。

## 第一次在项目里用

先在项目目录里跑 `python3 $E/scripts/doctor.py`，按 ❌ 逐项补齐，全绿或只剩 ⚠️ 再开始测。每一项对用户怎么说：

1. **没有测试目录**：问「这个项目的测试环境网址是什么？」，跑 `python3 $E/scripts/init.py --web <网址>`。再问要测哪个功能，写进 `config.yaml` 的 `targets`。
2. **登录核对（`identity`）没填**：先在项目代码里找前端拿「当前登录用户」的接口（常见的如 `/me`、`/user/info`），把接口和返回里邮箱、姓名、组织的字段路径填进去；找不到再问用户。公开页面写 `identity: null`。
3. **没有测试账号**：请用户按 `knowledge/accounts.example.md` 把测试环境专用的测试账号、密码、用来做什么填进 `knowledge/accounts.local.md`（不进 git），角色 key 对应到账号。网页、App、接口三条路线共用这一份；网页不用建浏览器 profile，每个角色的登录态存在 `.qa-agent/.auth/<角色>.json`（不进 git）。
   - **自动登录（推荐）**：在项目代码里找前端的登录、退出接口，写进 `config.yaml` 的 `login`，`hosts` 只写测试环境的域名。之后没登录、登错人、登录过期时，网页会话、回放、造数、接口用例自己登录或切换，不用请用户登录。App 在 `agent_device.login`（或执行工具对应的配置）写登录页的选择器，用 `device.py login --role <角色>` 登录；App 里的网页跟着 App 的登录走。
   - 不配自动登录：网页只能核对、不能登录，要配上 `login` 才能测要登录的页面。
   - 跑 `doctor.py --login` 确认每个角色登录的是对的人（配了自动登录的会顺手登好）。
   看账号用 `python3 $E/scripts/accounts.py list`，不要直接读 `accounts.local.md`。密码只给脚本用：不写进对话、`run.json`、知识库、报告、录制、提交说明；账号表不提交进 git。只往测试账号表里写测试环境专用的账号，个人账号、线上也能用的密码不收。
4. **Playwright 没装、又要测网页**：有 Node.js（18 以上）就跑 `python3 $E/scripts/install.py`（会在引擎里装 Playwright 和 Chromium）；没有 Node 就告诉用户「网页测试要用 Node.js，请装好（比如 `brew install node`）告诉我」，等用户说好再继续。只测 App 的不用装。
5. **格式版本旧**：跑 `python3 $E/scripts/init.py --upgrade`，把它列出的「要你处理」逐条处理。
6. **要测 iOS App**：按 `$E/executors/agent-device/README.md`「准备」配 `config.yaml` 的 `executors`、`agent_device`；没有 agent-device 就跑 `npm install -g agent-device`。Xcode 要和 macOS 版本配套，runner 起不来、点击没反应多半是 Xcode 太旧，请用户升级，不要自己装。

## 每次开始前

1. 跑 `doctor.py`（要用账号时加 `--login`），有 ❌ 先按上面处理。
2. 读项目的 `.qa-agent/README.md`（项目特有的说明）、`config.yaml`、`data.local.md`；账号用 `accounts.py list` 看（每个角色的账号、能不能自动登录、用来做什么、限制）。
3. 跑 `python3 $E/scripts/qa.py env`，记下它打印的 JSON（引擎和项目路径、测试环境地址和域名、登录核对 `identity`、自动登录 `login`、个人标识 `user`、造数配置、各功能的 `base` / `device`）。
4. 跑 `python3 $E/scripts/knowledge.py select --platform <平台> --page <被测页面路径>`。它输出的规则整个运行期间都要遵守，和用例冲突时以规则为准；已生效的记录可以当依据，候选和待复核的只当线索。

## 定范围、写用例

先定范围，按 `$E/docs/scope.md`「一次怎么走」：

- 已有功能的回归：清单是功能的字段地图（页面 + 代码列出页面上有什么）。
- 新需求（给了 PRD、Jira、Slack 讨论，或用户在对话里讲了要做什么）：清单是需求清单（每条带原话和出处，和代码改动对账），再加上被改到的功能的字段地图。
- 对象有状态（订单、合同、审批单这类，状态 3 个以上，不同状态下能做的事不一样）：再列状态图（`状态图.yaml`，每个状态下每个动作能不能做），没写清的格子在范围图上是要你判断；用例按 `tests/checklists/状态流转.md` 写。设置页、单纯的增删改不用。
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
App 用例（`platform: app`）的执行工具按 `executors` 里的 `app_<device>`，没有再看 `app`。名字不是引擎自带的，就是项目自己的执行工具：用法读项目的 `.qa-agent/executors/<名字>/README.md`，回放、录制检查、自检引擎会转交给它。iOS 用 agent-device：账号不对或第一屏是登录页时先 `python3 $E/scripts/device.py login --role <角色>`（配了 `agent_device.login` 的），再 `device.py open / begin / end / close` 开会话和每步取证，中间的操作直接用 agent-device 命令，见 `$E/executors/agent-device/README.md`。App 里的网页（WebView）也走这条路线，不拿浏览器（Playwright）测：请求证据和 mock 靠 mitmproxy 代理（项目配 `agent_device.proxy`，`device.py` 自动起停），回放用 agent-device，见同一文件。
接口用例（`platform: api`）用 Hurl 的写法写 `runs/<id>/<编号>.hurl`，`python3 $E/scripts/api.py run` 在浏览器里按角色的登录态发请求、每步留证据，核对通过后 `api.py promote` 存成录制，见 `$E/executors/http/README.md`。和 Web、App 是三条独立路线，不混用；每个被测接口过一遍 `tests/checklists/接口.md`（通用检查和权限矩阵）。
网页用例（含手机网页 H5）由 AI 执行时，用 `python3 $E/scripts/web.py`：`open --run <id> --test t1 --role <角色> --target <功能>` 开浏览器会话（按角色的登录态，没登录、登错人自动登录；域名、设备按功能的 `base`、`device`），每一步把操作写成小脚本交给 `step … s1 -`（heredoc），它在同一个页面上接着执行并自动取证（截图、请求和返回、页面状态含表单字段的值），「没发请求」加 `--control`；用完 `close`。不要自己另写取证。它会等这一步的请求都返回、页面停下来再取证；打印里 `settled` 为 false 的证据不全，加 `--settle-ms` 重做这一步，不拿它判对错。用法见 `$E/executors/playwright/README.md`。运行编号用 `python3 $E/scripts/qa.py run-id` 领。

0. **造数和清理**：运行开始先跑 `python3 $E/scripts/data.py sweep`，清掉以前运行没删掉的测试数据。每条用例有 `setup` 的先跑 `data.py setup <用例> --run <id> --test <编号>`（一定带 `--test`：造出来的存成 `<编号>.setup.json`，生成录制时靠它把写死的 id 换成引用），按它打印的编号和名字执行；每条用例结束跑 `data.py teardown <用例> --run <id> --test <编号>`（只删这条用例的），前面的步骤失败了也要跑；整次运行最后再不带 `--test` 跑一次兜底。步骤脚本里也可以用 `ctx.data()` 直接造（同 `$E/executors/web/data.mjs` 的 `load()`）。界面上填的名字用「<前缀> <运行编号> …」（步骤脚本里 `ctx.name("…")`）（前缀是 `env.data.prefix`，运行编号带个人标识，如 `20261130-01-xt`：测试账号是大家共用的，清理时靠它只删自己造的）。
   用例有 `mock`（只测前端、接口用假数据）的：网页用例执行前跑 `python3 $E/scripts/mock.py rules <用例> --out runs/<id>/<编号>-mock.json`，`web.py open` 加 `--mock runs/<id>/<编号>-mock.json`，`close` 时停；App 用例不用手动做，`device.py open` 起代理时就换上，`close` 时停。这类用例只判前端，见 `docs/tests.md`「只测前端：接口用假数据」。
1. **先回放**：要测的用例有录制（`.qa-agent/replays/` 下同名 json；App 的录制还有同名 `.ad`）就先跑 `python3 $E/scripts/replay.py <录制或目录>`。结论是 `pass`、`known-bug`、`pending` 的不用再跑。
2. **AI 只接手其余的**，按 `docs/replays.md` 的「谁接手」处理：
   - `miss`：从这一步开始由 AI 执行。页面确实改了，就改这一步的录制，并在运行记录里提出 `procedure` 记录（`supersedes` 被推翻的旧记录）。
   - `fail`：AI 按用例从失败那一步执行一遍，核对是真退化还是录制写错；真退化记 bug，录制写错就改录制。
   - `stale`、没有录制的：AI 按用例完整执行。
   - `fixed?`：AI 确认已知 bug 是否已修，修了就更新知识、去掉用例的 `known-bug` 标签和录制的 `known_bug`。
   - `resolved?`：待拍板的那一步通过了，AI 确认是不是已经按预期改了，写进报告的「待拍板」请用户确认后去掉。
3. **核对**：AI 执行的步骤，另起 agent 只看证据核对，每个 `expect` 都要给「通过」或「不通过」。**边执行边核对**：一条用例执行完（teardown 之后）就跑 `python3 $E/scripts/qa.py brief --run <id> --test <编号> --case <用例>`，把打印的说明原样交给一个后台 agent，接着执行下一条，不要等全部执行完再核对；结论回来再写进 `run.json`，先核对完的用例可以先存录制。开不了后台 agent 的，全部执行完再一起交。给不出确定结论的不算测过：改写这条 `expect`（`cases.py lint` 过了）再测。`state.json` 里 `settle.settled` 为 false 的一步，核对时直接判「证据不全」，退回重取。回放的步骤不用，检查已经写在录制里。
   - 失败的步骤按这一步的字段判：写了 `bug` 的算已知问题；只有 `conflict` 没有 `bug` 的写进「待拍板」；只有「现状」依据的写「行为变了」，先确认是不是有意改的。
   - 「没有发某个请求」的证据：网络记录要在操作前就开着，操作后再调一次不改数据的查询接口当对照；记录里有对照请求、没有那个保存请求，才算没发。只有一个空的网络记录判不了，不能算通过。
   - 同一个检查修了 3 轮（改用例、改录制或重测）还过不去就停下，把三轮各试了什么写进「待拍板」交给用户，不要继续试。
4. **录制**：核对完的用例，整条通过的、只在已知 bug 或待拍板（`conflict`）的步骤上失败的，都存成录制，按 `docs/replays.md` 写（网页用例用 `web.py promote` 生成 `.spec.mjs` 草稿：核对通过的步骤带「候选（自动）」的请求检查，逐条对照预期核对后删掉标记；页面上看得到的和没过的步骤按预期写；待拍板的步骤它会列进 `pending`；App 用例用 `device.py promote`）；检查从核对通过的证据里提炼成确定条件，环境里会变的值用快照引用，不写死，不用 `sleep`。写完先跑 `cases.py lint <录制>`，再跑 `replay.py <录制或目录> --verify`：每条录制各自定型，没定型的单独修，不影响别的。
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
