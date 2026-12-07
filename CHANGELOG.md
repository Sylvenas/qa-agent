# 更新记录

每一版写清：改了什么、要不要升级项目格式（要的话在项目里跑 `init.py --upgrade`）。

## 0.8.1（2026-12-07）

- 项目自己的执行工具：项目的 `.qa-agent/executors/<名字>/executor.py`。录制的 `driver`、`config.yaml` 的 `executors` 写这个名字，引擎把回放（`replay_case`）、录制检查（`lint_recording`）、用例检查（`lint_case`）、自检（`doctor`）转交给它，写法见 `README.md`「执行工具」。某个 App 专用的测试工具放项目里，不用再给引擎拉分支。
  - `replay.py`：`driver` 不是引擎自带的、项目里也找不到执行工具时判 `error` 并说明放哪（以前会被当成旧的网页录制去跑）。
  - 扫目录找录制时跳过附带文件（两段后缀、里面不是录制的 JSON，如 `<名字>.expected.json`）。
- 项目格式不变，不用升级。

## 0.8.0（2026-12-06）

- 状态图：对象有状态（订单、合同、审批单这类）时，在功能目录下列 `状态图.yaml`：有哪些状态、有哪些动作，状态 × 动作的每一格写 `to`（可以，去到哪）/ `deny`（不可以）/ `na`（没有这种组合）/ `ask`（说不清）。做法和格式见 `docs/scope.md`「状态图怎么列」。
  - `scope.py check`：没写的格子和 `ask` 的格子列成要你判断；从起点走不到的状态、没有出路又不是终态的状态给提醒；写法不对（一格写两遍、`to` 不是已知状态…）是错误。
  - `scope.py draw`：范围图、结果图里多画一张状态图（框是状态，箭头是流转，颜色线型同卡片）和一张「每个状态下每个动作能不能做」的矩阵。漏掉的路在矩阵上是蓝色实心的格子。
  - 用例步骤用 `cells: [<状态 id>.<动作 id>]` 标测了哪一格；`cases.py lint` 和 `scope.py check` 查它在不在状态图里，还没定的、写了 `na` 的格子不能标。
  - 新的必测清单 `templates/project/tests/checklists/状态流转.md`（8 项：每条流转、不可以的动作在界面和接口两头、终态、页面开着时状态被改、连做两次、时间触发、各处显示一致）。已有项目把它拷进自己的 `tests/checklists/`。
  - 这是给人查漏的覆盖图，不是形式化验证；把对象直接造到某个状态靠项目的造数接口，按用到的状态补。
- 网页回放：已知 bug 那一步没过后接着跑后面的步骤（以前到这一步就停）。后面都过判 `known-bug`；后面还有步骤没过是新问题，判 `fail`。`known_bug` 写 `"stop": true` 的到这一步就停。
  - 起因是检出力实验：在 32 条定型的录制上往页面的接口请求里注入 4 种故障（保存被拒、保存没落库、读回来的数据不对、该拒的没拒），本来通过的录制 41 次注入全部报了问题；漏掉的 8 次里 5 次出在标了已知 bug 的录制上，bug 那一步和它后面的步骤没人看。
  - 已有的带 `known_bug` 的录制要重新回放一遍：bug 之后的步骤现在会跑，跑不过的补 `"stop": true` 或改录制，再 `--verify`。
- 项目格式不变，不用升级。

## 0.7.5（2026-12-06）

第五次完整测试（User Groups）后，按「宁可少、不要错」收紧自动生成的检查，并缩短一次测试的时间：

- `web.py promote` 的候选检查只生成请求这一类，并且按方法 + 完整路径精确对上：
  - `net.wait(_m, { method, path })`（以前是地址片段，`/groups/` 会认成 `/groups/add/`、`/groups/users/`）；挑哪些请求也改成预期里写到完整路径才算（以前 `/groups/` 是预期里 `/groups/add/` 的一段就被挑上）。
  - 改数据的接口比请求体、发了几次等几次；读接口只等一个、不比请求体。路径里有页面上刚建的数据的 id（不是 setup 造的）就不生成；setup 造的 id 换成引用。
  - 对照查询照执行时的方法、原样的请求体再发，并等到它（以前请求体里放了 `expect.stringMatching`，GET 也按 POST 发）。
  - 执行时的返回值、结束时开着的弹窗不再生成检查：真实语料里这两类 222 条几乎全被删改。返回值留一行参考注释（不带标记，不用处理）。真实语料上候选从 563 条降到 276 条。
- `net.wait` / `net.find` 认 `{ method, path }` 精确写法（`executors/web/req.mjs`），字符串仍是地址片段，老录制照常回放。
- `tests/corpus.py` 加两条规则：候选里等请求不能用地址片段；对照查询的请求体里不能有 `expect.*`、方法和路径要对得上执行时补发的那个。用 0.7.4 的 promote 跑真实语料，这两条查出 109 处和 7 处；0.7.5 是 0。
- `qa.py brief --run <id> --test <编号> --case <用例>`：打印交给核对 agent 的完整说明（每步的预期、证据文件、判定规则、回答格式）。流程改成边执行边核对：一条执行完就交给后台 agent，接着执行下一条。
- `SKILL.md` 加「已有项目、测一个网页功能：最短路径」：每一步读哪一节，哪些不用读。
- 第六次完整测试（Email Templates，0.7.5）之后又修了三处：
  - promote 的请求体检查里，长文本（超过 80 个字或带换行，如邮件正文）不整段写死：带运行编号的写成 `expect.stringContaining(name())`，不带的（还原时写回的原内容）不比。以前整段写死，同事一改模板回放就误判失败，lint 和 `--verify` 都拦不住。
  - `cases.py lint`：代码里用 `name()`、`setup.<as>.<字段>`、模板字符串（`Edit ${n} Email Template`）、`+` 拼出来的文字，算检查到了预期里的那段。User Groups 和 Email Templates 的录制上，这类提醒从 43 条降到 6 条，抽查过的几条确实是代码里没查。
  - `docs/replays.md` 加「只改共用设置、不造数据的功能」：AI 执行时怎么存快照、每条用例结束前还原；录制里用 `snapshots` + `cleanup.restore`，或 `cleanup()` 里用 `snap()` 写回。
- 项目格式不变，不用升级。已有录制不用改。

## 0.7.4（2026-12-06）

按第四次完整测试（discount）暴露的问题修，每条都有回归测试：

- `web.py promote` 的候选检查：
  - 名字里运行编号后面的部分原样留着（以前 `.strip()` 把末尾的空格、`\t`、`\n` 裁掉，生成的检查回放时必定失败；前几轮的证据里有 10 条这样的）。
  - 3 位以内的 setup id 也换成引用：只在 id 类字段（`id`、`xxx_id`、`xxxId`）上按整个值认，路径里的一段（`/detail/7`、`?id=7`）也换；`count: 7` 这种不换。以前只认 4 位以上的，短 id 写死、也不在「要手改」的清单里。
  - setup 造的值是数字、执行时看到的是字符串（或反过来）时，写成 `String(setup.d.id)` / `Number(…)`，免得 `toMatchObject` 类型对不上。
- 待拍板（`pending`）和已知 bug（`known_bug`）的 `detail_contains` 改成可选：不写时这一步任何检查没过都算命中（以前非写不可，同一步换一条检查没过、文案一改就判成 `fail`）。`promote` 不再生成它的 TODO；`cases.py lint` 只要求 `decision`，写了 `detail_contains` 就不能还是 TODO。
- `cases.py lint --run <运行编号>`：用例 `bug` 指向的记录还没建、但这次运行的 run.json 里提了（`knowledge.proposals`），先认、只提醒。以前要先跑 `knowledge.py apply` 建记录才能录已知 bug 的用例，只能提前收尾。
- 取证：没有 label 的输入框，字段名只从和它同一行或在它上面的文字里找；框下面的报错、说明、字数不算，`role=alert` / `status`、`aria-live`、被 `aria-describedby` / `aria-errormessage` 指向的文字在哪都不算。只有一个「%」后缀的金额框，以前取成了框下面的报错，现在是「%」；带说明的开关以前把说明也拼进字段名，现在只有标题。
- `replay.py --verify`：录制第一遍清理失败、第二遍被自己挡住时，去掉旧的定型（以前当成「没跑、定型保持原样」，没过的录制还标着能回放）。只有每一遍都被挡着、或真跑的那遍过了的，才保持原样。
- 引擎有了回归测试（`tests/`，见 `tests/README.md`）：`python3 tests/run.py` 约 40 秒跑完 promote、lint、报告、回放判定、造数账本、取证，以及在本地站点上的端到端回放；`--quick` 不开浏览器，几秒钟。还没修的问题写成「已知问题」测试，照常跑、单独列出。
- `tests/corpus.py <项目的 .qa-agent>`：拿项目以前 AI 执行的真实证据重新跑 promote，查必定失败的候选检查和写死的 setup 值（只读项目）。
- 项目格式不变，不用升级。

## 0.7.3（2026-12-05）

按第三次完整测试（新建 project）暴露的问题修：

- `web.py promote` 给核对通过的步骤生成候选检查（标「候选（自动）」）：执行时脚本返回的值、预期里写到的和会改数据的接口（状态、返回的 code、请求体）、对照查询和「没有 …」的请求、结束时开着的弹窗；setup 的值换成引用，运行编号换成 `name()`，时间、uuid、长 id 换成正则，布局数值不要。没过的步骤不生成。`cases.py lint` 见到没删的标记报错，逼着逐条核对。以前草稿里的检查全是 TODO，要从证据里一条条手写。字符串里写死的运行编号也换成 `${name()}`。
- `web.py step --control` 存进 `<编号>.steps/<步骤>.meta.json`，证据 `network.json` 里补发的对照请求标 `control: true`。
- 回放报告：只有待拍板、已知 bug 没过时，结论写「没有新问题：N 条通过，M 条待拍板仍在…」，不再写「全部通过」；「待拍板」一节列出待拍板仍在的每一步（问题取录制 `pending` 的 `decision`），计数对得上。
- `cases.py lint`：注释里的 `expect(` 不算检查（以前草稿里的「TODO 检查：expect(…)」会被当成有检查）。
- 回放核对登录时请求超时判 `env`（以前判 `error`）；失败信息多留几行，`toMatchObject` 的差异看得出是哪里。
- 项目格式不变，不用升级。

## 0.7.2（2026-12-05）

按第二次完整测试（新建 proposal、增删改 option）暴露的问题修：

- 录制能直接用 setup 造的数据：回放先按 `setup` 造数、再打开起始页，录制的 `url` 能写 `{{p.id}}`；`data.py setup --test t1` 把造出来的存成 `runs/<id>/t1.setup.json`，`web.py promote` 据此把起始页和代码里写死的 id、名字换成 `{{p.id}}` / `setup.p.id`，换不掉的列出来。以前录制里写死了 AI 执行那次造的 id，回放时对不上，只能手写。
- `web.py promote --pending s4,s5`：指定这次没过的待拍板步骤。没给、`run.json` 里也还没有这条用例的步骤结论时不再猜（以前把所有写了 conflict 的步骤都标成 pending，连这次通过的也标）。
- `data.py teardown --test t1` 只删账本里记在这条用例名下的数据；按名字找到、认不出是谁的留给最后不带 `--test` 的那次。以前按运行编号删，会把同一次运行里别的用例造的一起删掉，几条用例没法先一起造数再逐条清理。
- 项目格式不变，不用升级。

## 0.7.1（2026-12-05）

按一次完整测试（新建 Product Group）暴露的问题修：目标是通过的用例都能存成录制、修完 bug 能快速回放复测。

- 录制里能标待拍板的步骤（`pending`，只有 Playwright 录制）：用例里写了 `conflict`、没写 `bug` 的步骤失败在预期的地方，记「待拍板仍在」并接着跑后面的步骤；别的都过整条判 `pending`；这一步反而过了判 `resolved?`。以前一条用例有一步待拍板，整条都存不成录制。`web.py promote` 自动列出这次没过的 `conflict` 步骤，`cases.py lint` 只许标写了 `conflict` 的步骤。
- `--verify` 每条录制各自定型：两遍都是 `pass` / `known-bug` / `pending` 的在录制 JSON 里记 `verified`（含录制的指纹），别的不定型；一批里有一条不稳不影响别的。平时回放时没定型（或定型后改过）的录制会标出来。
- 命中已知 bug 的录制不再重跑（以前每条都跑两遍，会建数据的 bug 也多触发一次）。
- 一条录制清理失败，只停同一功能目录、用到同类数据的录制，别的照跑；最后列出要人工核对的。以前后面的全部不跑。
- 清理认得出名字被改掉的数据：项目造数接口的类型可以写 `created(r)` / `deleted(r)`，AI 执行和回放时从请求里认出页面上建、删的数据，按 id 记账、按 id 删；报告的造数条数也算上界面上建的。
- 回放会按用例的 `setup` 造数（以前不跑），造出来的在录制代码的 `setup` 里。
- `web.py step --again`：证据不全（没等到页面停下来）时不重做操作，接着等、重新取证；`config.yaml` 的 `playwright.settle_ms` 改每一步的默认等待。
- 开会话、回放打开起始页只等 DOM 加载完，超时自动再试一次，打不开给一句人话。
- `web.py promote`：执行脚本里的 `return` 改成 `const returned =`（以前补在后面的检查不会执行）；不再写「核对通过」；已有 `.spec.mjs` 时不覆盖，草稿另存 `.spec.draft.mjs`。
- `cases.py lint`：用例 YAML 里值带「: 」没加引号时直接说加引号；读不出来的用例也算进「检查了几条」；预期里的「<前缀> {{run}} …」和代码里的 `name()` 对得上、调用了看请求的辅助函数，都不再误报。
- `knowledge.py`：同一份 run.json 再 apply 一次，已经建过的新记录跳过（以前整体报错）；记录可写 `tool: ego`，网页用 Playwright 时 `select` 不带上它。
- `doctor.py`：查引擎更新最多等 8 秒（以前 30 秒）；被测功能超过 8 个时注明只列了前 8 个。
- 录制里 `expect.soft` 失败也算这一步没过（以前判通过）；回放打不开起始页判 `env`（以前判 `error` 还重跑一次）。
- 用例的 `setup` 改了，录制作废（`stale`）；`--verify` 跑的过程中改过的录制不记定型；被前面清理失败挡着没跑的录制，定型保持原样。
- 给已有录制加 `pending` 和加 `known_bug` 一样算改弱，要写 `weaken_note`。
- 项目格式不变，不用升级。想让清理认得出界面上建的数据，给项目 `data/adapter.mjs` 的类型加 `created` / `deleted`（见模板）。

## 0.7.0（2026-12-05）

- 网页（含手机网页 H5）改用 Playwright（`executors/playwright/README.md`），不再要装 ego。项目 `config.yaml` 的 `executors.web` 默认就是 `playwright`；写 `ego` 的照旧能跑，但不再维护，下个版本删掉。
  - 登录态：每个角色一个文件 `.qa-agent/.auth/<角色>.json`（不进 git），用前按 `identity` 核对，没登录、登错人、过期了按 `login` 用账号表的密码自动登录再存回。不用建浏览器 profile；几个角色各一个浏览器上下文，可以同时在线。账号表里没写密码的账号用 `web.py auth --role <角色> --manual` 请人在弹出的浏览器里登录一次。`doctor.py --login` 里没账号、没密码的角色只提醒（默认角色除外）。账号表网页、App、接口三条路线共用（App 里的网页跟着 App 的登录走）。
  - AI 执行：`scripts/web.py open / step / run / close`。会话在后台一直开着；每一步的操作写成小脚本交给 `step`，在同一个页面上接着执行并自动取证（截图、请求和返回、页面状态），「没发请求」用 `--control`；`--mock` 开接口假数据，`--trace` 录 trace，`--session` 开第二个角色。
  - 取证：请求体、返回体在请求返回时就取好，整页跳转后也拿得到；env 里各域名的接口请求都留（客户页调另一个域名的接口也看得到）。
  - 录制：新录制是 JSON + 同名 `.spec.mjs`（`driver: "playwright"`，每一步一个 `step()`，Playwright 的 locator 和 `expect`），`replay.py` 用 Playwright Test 跑，结论和以前一样（fail / miss / error / known-bug / fixed? / stale）；失败留截图、这一步的请求和 trace。`web.py promote` 从这次执行的步骤脚本生成草稿。录制里能等请求（`net.wait`）、调接口（`api`）、按运行编号起名（`name`）、登记清理（`cleanup`）。
  - 旧的 JSON 动作录制不用改，在 Playwright 上照样回放；要改或 `stale` 了再换成 `.spec.mjs`。
  - 手机网页：`targets.<功能>.base` 写 env 里的 key（如 `h5`）或完整网址，`device` 写 Playwright 的设备名（如 `"iPhone 13"`）。
  - 造数（`data.py`）、接口路线（`api.py`）、`doctor.py --login` 都改在 Playwright 里跑；项目的 `data/adapter.mjs` 不用改。
  - `cases.py lint` 查 `.spec.mjs`：每一步有 `step()` 和 `expect`、不用 `waitForTimeout`、UI 库类名和 `force: true` 提醒、预期里的文字没进检查的提醒、和上次提交比少了检查要写 `weaken_note`。
  - 项目辅助函数（可选）：`playwright.helpers` 指向项目的 `helpers.mjs`，执行脚本和录制里用 `h.<名字>()`；UI 库的写法只放这里，不进引擎。
  - 取证、旧录制回放、造数、接口假数据的通用代码从 `executors/ego/` 移到 `executors/web/`（旧路径还能 import）。
  - `install.py` 在 `executors/playwright/` 里装 Playwright 和 Chromium（要 Node 18 以上），允许列表不再加 ego-browser。
- 项目格式不变，不用升级。已有项目：`config.yaml` 的 `executors.web: ego` 改成 `playwright`（或删掉这行），跑 `doctor.py --login` 让每个角色登录一次；`accounts.local.md` 的「ego profile」列可以删。

## 0.6.0（2026-12-04）

- 测试账号自动登录：测试环境里登录、切换测试账号不再要人来做。
  - 账号表 `knowledge/accounts.local.md`（不进 git）可以写测试环境专用账号的密码和「用来做什么」；角色表加「账号」列，几个角色可以共用一个 ego profile，用到谁切换成谁。老写法（按 profile 名对应账号）照样认。
  - `scripts/accounts.py`：解析账号表；`list` 给 AI 看账号（不打印密码），`_secret` 只给登录脚本用。
  - 网页：项目 `config.yaml` 配 `login`（登录、退出接口，只在 `hosts` 的测试域名上登录）后，`evidence.mjs` 的 `ensureLogin(page, 角色, env)` 在页面里调登录接口，登录态不出浏览器；回放、造数、接口用例、`doctor.py --login` 都改用它：没登录、登错人自动登录或切换，访客角色自动退出，还不行才判 `env`。
  - App（agent-device）：配 `agent_device.login`（登录页的选择器）后，`device.py login --role <角色>` 单独开不录制的会话登录，密码走 stdin，用完删掉会话事件记录。`after_submit` 写点登录后可能弹出的选择（比如测试包让选服务器），出现才点。
  - 证据打码：网页、接口、mitmproxy 的请求证据里 `password`、`pwd`、`secret` 之类字段的值换成 `***`。
  - `doctor.py`：查 `login` 配没配全、哪些角色没写密码、账号表有没有被 git 跟踪；`api.py`：同一条用例里两个角色用同一个 profile 时报错（同时在线会互相挤掉）。
- 项目格式不变（`login`、`agent_device.login` 都是可选的），不用升级。要用自动登录：按新的 `accounts.example.md` 补「账号」「密码」「用来做什么」，在 `config.yaml` 写 `login`。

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
