# 用例

一条用例一个 YAML 文件，放在 `<平台>/<功能>/` 下，文件名用两位序号开头。步骤用中文写，界面文案保留英文原文并加引号。
每个功能目录下有一份 `功能地图.md`（流程），可以有一份 `字段地图.yaml`（页面上有什么）和一份 `状态图.yaml`（对象有状态时：每个状态下每个动作能不能做）；新需求的需求清单在 `tests/需求/`，这三种见 `docs/scope.md`。`checklists/` 下是按页面类型列的必测项。

## 用例格式

```yaml
name: Tax Rates：新建 tax group 的表单校验
platform: web               # web | app | api，决定用哪个执行工具（config.yaml 的 executors）
device: ios                 # 只有 app 用例写：ios | android | macos | windows；执行工具按 config.yaml 的 executors 里 app_<device>，没有再看 app
target: tax-rates           # config.yaml 里 targets 的 key，和所在目录同名
role: settings-user         # knowledge/accounts.local.md 的角色 key；多个角色时写成列表
tags: [tax-rates, validation]   # known-bug：按现在的代码预期会失败，用来复测已知问题
covers: [TR-01]             # 测的是功能地图里的哪几个流程（必填）
bug: web/admin-tax_rates/bug-blank-name-saved.md   # 只有 known-bug 用例写：knowledge/memory 下的 bug 记录，可以是列表；每条都要对应到下面某一步。这次运行刚发现、还没 apply 的，lint 加 --run <运行编号>
distinct_from:              # 可选：和同功能下很像的用例的区别，写了才不算重复
  01-new-form-validation: 只复测已知 bug；01 测正常校验
setup:                      # 可选：执行前用 data.py setup 造好的前置数据，不在界面上点
  - make: customer          # 类型：项目 config.yaml 的 data.kinds 里有的（造数接口 data/adapter.mjs 能造的）
    as: buyer               # 步骤里写 {{buyer.name}}、{{buyer.id}} 引用
    label: 买家              # 可选；名字是「<前缀> <运行编号> <label>」
  - make: order
    as: draft
    with: { customer: buyer, currency: USD }   # 造这类要的参数；值写前面某条的 as 就引用那条
teardown: [order, customer] # 这条用例会造的数据类型（setup 造的、步骤里在界面上建的），结束时按运行编号删
mock:                       # 可选：只测前端时，把这些接口的返回换成假数据（见下面「只测前端：接口用假数据」）
  - name: 空列表
    url: /api/orders/query                    # 请求地址里包含的一段
    file: mocks/orders-query.json             # mock.py save 从真实运行的证据里存的返回（相对用例所在目录）
    patch: { data.result: [], data.count: 0 } # 可选：改录来的返回里几个字段
steps:
  - do: 要做的操作
    expect: 做完应该看到什么（核对只看证据，不看操作有没有执行）
    basis: 代码             # 预期的依据：需求 / 通用 / 代码 / 现状，可以写列表
    checklist: [表单-01]    # 可选：这一步测的是哪条必测项
    items: [name]           # 可选：这一步测了字段地图里的哪几项（docs/scope.md）
    req: [TAX-01]           # 可选：这一步验证了哪条需求清单的条目；basis 要有 需求
    conflict: 代码只拦空字符串，空格能保存   # 可选：代码或现状和预期不一样时写，basis 必须有 需求 或 通用
    bug: web/admin-tax_rates/bug-blank-name-saved.md   # 可选：这一步会因为哪个已知 bug 失败（要在顶层 bug 里）
```

失败的步骤怎么算：写了 `bug` 的算已知问题；只写了 `conflict` 没写 `bug` 的进「待拍板」；只有「现状」依据的报「行为变了」。

- 一步只做一组相关的操作；`expect` 可以有几个结论，但每个都要能从这一步的证据核对。没有可核对的结果就不写 `expect`。
- 会留下数据的用例写 `teardown`，列出会造的数据类型；结束时跑 `data.py teardown`，步骤失败了也要跑。`teardown` 里的类型必须是 `data.py` 能删的，删不掉的 lint 报错：先补删除办法，或者改用例不造它。规则见 `knowledge/policies/global.md`。
- 步骤里在界面上填的名字也写成「<前缀> {{run}} …」，`teardown` 才认得出。`{{run}}` 是运行编号（`qa.py run-id` 领的，带个人标识，如 `20261130-01-xt`），执行时替换；交给核对 agent 时要一并说明它的值。只读用的前置数据写进 `setup`，不要在步骤里点界面去造。
- 造每类数据要在 `with` 里写哪些参数，看项目 `config.yaml` 的 `data.kinds`（lint 按它查）；项目特有的限制写在项目的 `.qa-agent/README.md`。
- 带 `known-bug` 且会留下数据的用例，把核对已知问题的那一步放在清理之后，免得失败时数据留在环境里。不留数据的不受此限。
- `weaken_note`：比上次提交改弱了（删预期、加 known-bug、依据降成现状）时，用户同意后写原因和谁同意的，见下面「不能改弱」。

## 写用例的顺序

1. **定范围**：先按 `docs/scope.md` 列字段地图或需求清单、画范围图给人确认；再看功能地图。给了改动（PR、分支）时先跑
   `python3 ~/.claude/skills/qa-agent/scripts/cases.py scope --diff web=origin/main..<分支>`，它按代码路径列出受影响的流程：
   有用例的去跑（有录制先回放），没用例的才补写。改动对不上任何流程、又是用户能感知的，先在功能地图里补流程。
2. **先看一遍页面**：要写新 `expect` 的页面，先用要测的角色只读走一遍：打开弹窗、展开下拉、看默认值，不保存、不删除，离开时点「Cancel」。截图放进这次运行的目录，文件名以 `look-` 开头。读代码定的预期和看到的不一样，先回代码查是读错了还是部署的版本不同，不要直接照页面改；页面上的文案、默认值在代码里找得到才能标 `代码`，找不到的标 `现状`。
3. **定预期**：每个 `expect` 标依据，优先级 需求 > 通用 > 代码 > 现状。
   - `需求`：PRD、Jira、用户在对话里说的。需求里的引号文字、数字、金额、百分比、日期要原样进 `expect`。
   - `通用`：`checklists/` 里的必测项，或同类产品的常识（如必填项不能静默存成 0）。
   - `代码`：读 `config.yaml` 的 `code` 分支上的代码定的。
   - `现状`：只是测试环境现在的样子。只有这种依据的步骤只能抓回归，失败时报「行为变了」，不能直接判 bug。
   - 代码和需求、通用规则不一样时，预期按需求或通用写，在 `conflict` 里写代码实际怎么做。不要自己挑一个当预期。
4. **补必测项**：对每个要测的流程，过一遍功能地图里它的「必测清单」：能测的写进用例并在那一步标 `checklist`；
   测不了的在功能地图的「不测」里写原因。`python3 ~/.claude/skills/qa-agent/scripts/cases.py coverage <功能>` 列出还缺哪些。
5. **写入前检查**：`python3 ~/.claude/skills/qa-agent/scripts/cases.py lint tests/<平台>/<功能>`，有需求文件时加 `--from <需求文件>`。
   有错误不能执行，先改用例。

## 只测前端：接口用假数据

页面的某个状态用真实数据很难造出来时（空列表、报错、超长名字、几千行、别的权限、接口很慢），用 `mock` 把接口返回换成假数据，不用造数也不用清理。

- 假数据从真实返回录，不手写：`python3 ~/.claude/skills/qa-agent/scripts/mock.py save runs/<id>/<步骤>.network.json <接口片段> tests/<平台>/<功能>/mocks/<名字>.json`，要改的字段写在用例的 `patch` 里。从同一条路线的真实运行里录：网页用例从 `web.py step` 的证据录，App 用例从走代理的证据录。
- 用了假数据的用例只判前端：页面怎么显示、前端怎么校验、发了什么请求。后端的规则、保存后的结果、副作用不在这类用例里判，这类问题也不从这类用例里报。
- 接口改了，假数据会过期：`mock.py check` 拿之后真实运行里同一接口的返回比字段，少了的、类型变了的要重新录。所以每个用假数据的接口，至少要有一条真实用例也会调到它。
- 主流程（建、存、删）仍用真实后端，假数据只补页面状态。
- 被换掉的请求在 `network.json` 里带 `mocked`（用的哪条规则）。

`mock` 的写法两条路线一样，执行各走各的，不混用：

| | Web 用例（浏览器） | App 用例（App 和 App 里的网页 / WebView） |
| --- | --- | --- |
| 谁换假数据 | 浏览器里拦截：执行前 `mock.py rules <用例> --out runs/<id>/<编号>-mock.json` 生成规则，`web.py open` 加 `--mock <规则文件>`；回放时 `replay.py` 按用例自动生成、自动开 | mitmproxy 代理：`device.py open` 按用例的 `mock` 自动起，`close` 停，不用手动生成规则。要先在 `config.yaml` 配 `agent_device.proxy.hosts`，只支持 iOS 模拟器，见 `executors/agent-device/README.md` |
| 回放 | 还不支持假数据 | 支持：`replay.py` 每条录制前按用例现在的 `mock` 起代理、回放完停；改了 `mock` 或它的假数据文件，录制作废（`stale`） |

## 写入前检查（cases.py lint）

不调模型，只看文件。错误必须改；提醒要看一眼。

| 检查 | 拦什么 |
| --- | --- |
| 能判对错 | `expect` 里没有引号文字、数字、请求、某个元素的状态（如「保存成功」「页面正常」）；在 `expect` 里又做操作（「点「Update」被拦下」）；条件分支（「如果能打开…」）；写死时间戳、UUID 这类每次会变的值；说「提示…」却没写提示的具体文字（不知道文字时要写出出现在哪个字段旁）；说「没有发请求」却没写是哪个接口。只是复述刚输入的值、中间没有保存或刷新的，给提醒 |
| 要看接口 | 必测清单里标了「证据：接口」的项（如 表单-14、开关-03、权限-02），那一步的 `expect` 要写出请求体或接口返回的哪个字段 |
| 需求的值不丢 | `--from` 的需求文件（需求清单只看要测条目的 `quote`）里的引号文字、金额、百分比、小数、分数、日期，没进任何 `expect` 的列出来；确实不测的写进 `run.json` 的 `not_covered`，用 `--run runs/<id>` 指过去 |
| 不重复 | 同一功能下步骤文字太像（字的二元组相似度 ≥ 0.5），或录制里的检查重合 ≥ 0.5。合并成一条，或在 `distinct_from` 写区别 |
| 不能改弱 | 和 git 里上次提交的版本比（`--base`，默认 HEAD；写错的版本直接报错）：少了预期、加了 known-bug、某条预期的依据降成现状；录制少了检查、某类检查变少（如把接口检查换成看文字）、改成包含匹配、加了 `any_status`、加了 `known_bug`。改了文件名的，按同目录里被删掉的相似文件比。必须先给用户看，用户同意后写 `weaken_note` |
| 格式 | 必填字段、`covers` 和 `checklist` 编号存在、`basis` 的取值；known-bug 要有 `bug`、记录存在，且每条都对应到某一步的 `bug`；录制里不能有 `sleep` |
| 造数和清理 | `setup` 的类型 `data.py` 能造、参数齐、`as` 不重复；`teardown` 的类型 `data.py` 能删；步骤里引用的 `{{名字.id}}` 在 `setup` 里有 |
| 字段和需求 | 步骤的 `items` 在本功能的字段地图里；`req` 在某份需求清单里，且 `basis` 有 需求；`req` 指的条目不是「要测」时提醒 |
| 假数据 | `mock` 每条有 `url`、有 `file`（文件存在、是 JSON）或 `body`；`patch` 是 {字段路径: 值}；手写的 `body` 给提醒；App 用例的 `mock` 要用 agent-device 执行、配了 `agent_device.proxy.hosts` |

阈值是 2026-11-30 拿现有 15 条用例校准的：不同用例之间文字相似度最高 0.37。

## 功能地图

`<平台>/<功能>/功能地图.md`，按用户能做的事列流程，既是「该测什么」的清单，也是核对时的标准。

```markdown
### TR-01 新建 tax group
- 做什么：用户视角的一句话操作
- 应该看到：关键的可观察结果
- 代码：web:src/pages/tax-rates/TaxRateForm.tsx, api:app/tax/views.py
- 必测清单：表单弹窗, 列表-01
- 不测：表单-12（要模拟接口失败，现在做不了）；列表-09（要第二个 Org 的账号）
```

- 编号用功能缩写加两位序号，一经使用不改。
- `代码`：`仓库:路径`，路径以 `/` 结尾或是目录时匹配下面所有文件。`scope` 靠它把改动对到流程，写全。项目没配 `code`（测外部网站、手里没源码）时不写这一行。
- `必测清单`：`checklists/` 的文件名（整份）或具体编号。
- `不测`：必测清单里测不了的项和原因，格式 `编号（原因）`，用 `；` 分隔。

## 必测清单

`checklists/<页面类型>.md`：表单弹窗、列表增删改、设置开关、权限、建业务对象、状态流转（对象有状态时，配合状态图用），接口用例用「接口」（通用检查和权限矩阵）。每项写怎么测、应该怎样、来源（哪次发现的问题）；
只看界面证明不了的写「证据：接口」，lint 会要求测这一项的步骤写出接口字段。
同一类问题漏测两次以上，就加一项进来；长期没抓到过问题的项，定期删掉。
