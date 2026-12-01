# replays：录制与回放

用例被 AI 执行、核对通过后，把每一步「做了什么、怎么判断对」存成一份录制。之后先用录制回放：不调模型，几秒到几十秒一条；
只有回放不过的，才交给 AI。思路参考 agent-qa 的动作缓存，按我们的页面改过：认元素靠可见文字而不是可访问性角色，
回放时用确定的检查代替模型核对。

## 文件

`replays/<平台>/<功能>/<用例文件名>.json`，和 `tests/<平台>/<功能>/<用例文件名>.yaml` 一一对应。

```json
{
  "case": "tests/web/payment-settings/03-deposit-save.yaml",
  "case_hash": "用例里 do / expect / 角色的指纹；这些一改，录制作废",
  "recorded_from": "run 20261129-01（AI 执行，核对通过）",
  "url": "/admin/payment",
  "role": "settings-user",
  "known_bug": { "step": "s4", "record": "web/admin-payment/bug-xxx.md" },
  "snapshots": [ { "name": "payment", "method": "POST", "url": "/api/settings/payment/query", "body": {} } ],
  "steps": [
    { "id": "s2", "do": "这一步在干什么（给人看）", "actions": [ … ], "checks": [ … ] }
  ],
  "cleanup": [ { "restore": { "snapshot": "payment", "path": "data.result.0", "url": "/api/settings/payment/save", "ignore": ["update_time"] } } ]
}
```

- `case_hash` 生成：`python3 ~/.claude/skills/qa-agent/scripts/replay.py --hash tests/<平台>/<功能>/<用例>.yaml`。只算 platform、target、role 和每步的 `do` / `expect`，改 `covers`、`basis`、`checklist` 这类标注不会让录制作废。
- `known_bug`：只给带 `known-bug` 标签的用例写，`step` 是核对已知问题的那一步；`detail_contains` 写预期失败信息里的一段，对不上就仍判 `fail`（防止同一步里别的检查失败被当成已知 bug）。
- `snapshots`：开始前调接口存一份原始数据（存进 run 目录），检查和清理都可以引用它，写法 `名字:路径`，如 `payment:data.result.0.deposit`。路径按接口原样返回的结构写（通常有一层 `data`）。同一条录制在一次运行里只取一次，重跑和 `--verify` 第二轮都用第一次的，不会把改了一半的数据当成原始数据。
- `cleanup`：目前只支持 `restore`，不管成功失败都会执行：先比对当前数据和快照，不一样才把快照原样写回。快照里没有要还原的路径时，这条录制不跑（`env`）。回放进程超时被结束时，`replay.py` 会单独补做还原，并关掉留下的 TaskSpace。

## 找元素（target）

只按用户看得见的东西找，必须恰好找到 1 个，否则这一步判 `miss`。不写 UI 库的类名。

| 写法 | 找的是 |
| --- | --- |
| `{ "text": "Update" }` | 可见文字完全等于它的元素；`"exact": false` 改为包含 |
| `{ "label": "Deposit is required" }` | 这段文字旁边唯一的输入框；`"kind": "checkbox"` / `"combobox"` 找勾选框、下拉 |
| `{ "placeholder": "eg. due upon job completion" }` | placeholder 等于它的输入框 |
| `{ "input": "number" }` | 某种类型的输入框（没有 label 和 placeholder 时用，配合 `within`、`nth`） |
| `"role": "button"` | 把找到的文字换成它所在的按钮（也有 `link`、`checkbox`、`option`、`tab`） |
| `"within": "Update Payment Settings"` | 只在这段文字（通常是弹窗标题）所在的区域里找；有两层弹窗时靠它区分 |
| `"nth": 0` | 多个里按页面顺序取第几个（从 0 开始），只给一行里的分子、分母这类没有别的区分办法的用，**必须同时写 `within`** |
| `"css": "…"` | 最后手段，尽量不用 |

## 动作（actions）

| 动作 | 写法 |
| --- | --- |
| 点击 | `{ "click": target }` |
| 输入（输入后回读，不一致重试一次） | `{ "fill": { "target": target, "value": "12.5" } }` |
| 勾选到指定状态（已是就不点） | `{ "check": { "target": { "label": "…" }, "value": false } }` |
| 下拉选一项 | `{ "pick": { "target": { "label": "Ratio", "kind": "combobox" }, "option": "Percentage (eg. 50%)" } }` |
| 等出现 / 消失 | `{ "wait": { "text": "…" } }`、`{ "wait": { "text": "…", "gone": true } }` |
| 刷新、跳转、按键 | `{ "reload": {} }`、`{ "goto": "/admin/payment" }`、`{ "press": "Escape" }` |

`fill` 和 `check` 的值也可以来自快照：`"value_snapshot": "payment:data.result.0.deposit.value"`，加 `"negate": true` 取反。

## 检查（checks）

| 检查 | 写法 |
| --- | --- |
| 看得到 / 看不到 | `{ "visible": "文字" }`、`{ "visible": { "text": "…", "exact": false, "within": "…" } }`、`{ "gone": "…" }` |
| 某一行的值 | `{ "row": { "label": "Deposit is required", "value": "No" } }`：去掉 label 后剩下的文字要完全相等（`"contains": true` 改为包含）；label 在页面上必须只出现一次 |
| 输入框的值、勾选状态 | `{ "value": { "target": …, "equals": "1" } }`、`{ "checked": { "target": …, "equals": true } }` |
| 这一步发出的请求 | `{ "request": { "url": "add_update", "path": "deposit", "equals": { "value": 12.5, "value_type": "PERCENT" } } }`；`{ "no_request": { "url": "add_update" } }` |
| 重新调接口 | `{ "api": { "snapshot": "payment", "path": "data.result.0.deposit", "equals_snapshot": "payment:data.result.0.deposit" } }` |

比较方式：`equals`、`equals_snapshot`、`not_equals_snapshot`、`has`（数组里有一项包含这些字段）、`lacks`（数组里没有）。
期望值可以来自快照并转换成界面上的样子：`value_snapshot` 加 `negate`、`map`（如 `{"true": "Yes", "false": "No"}`）、`format`（如 `"{}%"`）。
不依赖环境里会变的值时，优先用快照引用，不写死。`request` 默认还要求返回状态 200、业务 `code` 为 0（`"any_status": true` 关掉）。
录制写错（没有定位方式、没有比较方式、快照路径不存在）一律判 `error`，宁可报错也不误判通过；`within` 的锚点不在页面上判 `miss`。

## 回放

```bash
python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/web/payment-settings            # 跑整个目录
python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/web/payment-settings --verify   # 连跑两遍，定型用
```

每条的结论（失败默认重跑一次）：

| 结论 | 意思 | 谁接手 |
| --- | --- | --- |
| `pass` | 通过 | — |
| `flaky` | 第一次没过、重跑通过 | AI 找到不稳的原因修录制：用 `wait` 等看得到的条件，不加 `sleep`，不放宽检查。修 3 次还不稳就删掉录制（用例留给 AI 执行），原因写成知识库的 `caution` 记录 |
| `fail` | 检查不过，重跑仍不过 | AI 按用例从失败那步执行一遍，确认是退化还是录制写错 |
| `miss` | 某一步找不到目标或不唯一 | AI 接手这一步：页面改了就更新录制，并写 procedure 记录替换旧的 |
| `stale` | 用例文件改过，录制作废 | AI 重新执行这条用例并重新录制 |
| `known-bug` | 失败在已知 bug 那一步 | 不用处理，结果里注明「已知 bug 仍在」 |
| `fixed?` | 标了已知 bug 却通过了 | AI 确认 bug 是否已修，修了就更新知识和用例标签 |
| `env` | 没登录、登错人（和 accounts.local.md 的邮箱对不上）、快照里没有要还原的数据 | 人先处理环境，再重跑 |
| `error` | 回放器出错、录制写错，或清理失败 | 清理失败时后面的录制不再跑，先人工核对环境 |

结果写进 `runs/<run-id>/run.json`（`mode: replay`）和 `timing.md`，每一步的截图、请求也在同一个目录。

## App 的录制（agent-device）

iOS 等设备上的用例，操作和检查用 agent-device 自己的脚本（`.ad`）存，JSON 只记它对应哪条用例、哪几步：

```text
replays/app/<功能>/01-xxx.json
replays/app/<功能>/01-xxx.ad
```

```json
{
  "case": "tests/app/settings-web/01-xxx.yaml",
  "case_hash": "replay.py --hash 生成",
  "recorded_from": "run 20261130-03-xt（AI 执行，核对通过）",
  "role": "tester",
  "driver": "agent-device",
  "script": "01-xxx.ad",
  "steps": [{ "id": "s1" }, { "id": "s2" }],
  "known_bug": { "step": "s2", "record": "app/…/bug-xxx.md", "detail_contains": "…" }
}
```

```sh
context platform=ios
# qa-step s1
open ${APP} --relaunch
press 'label="Open Web Page"'
wait 'label="Save Project"' 5000
# qa-step s2
fill 'label="Project Name"' "AI-QA ${RUN} demo"
press 'label="Save Project"'
wait text "Saved: AI-QA ${RUN} demo" 5000
close
```

- 用 `device.py promote --run <id> --test t1 --to replays/app/<功能>/<用例文件名>` 从 AI 执行时录下的 `runs/<id>/t1.ad` 生成：每一步开头标好 `# qa-step <步骤编号>`，打开 App 写成 `open ${APP}`，填进界面的运行编号换成 `${RUN}`（回放时 `replay.py` 传入这两个值）。`# agent-device:target-v1` 那几行是 agent-device 记的目标特征，留着，回放找不到目标时靠它给建议。
- 每一步都要有检查：优先 `wait text "…"`，也可以 `is …`、`get …`、`find …`，从核对通过的证据里提炼。只等时间的 `wait 1000` 不许用。
- 预期里引号中的文字（看得见的结果）没进这一步的检查、预期说到请求的，`cases.py lint` 提醒：前者在 `.ad` 补检查；后者回放核对不了，回放通过只说明看得见的部分没退化，请求要等 AI 执行时核对。
- 回放结论和网页一样：失败在 `wait` / `is` / `get` / `find` 行是 `fail`；`press`、`fill` 这类操作找不到目标是 `miss`；别的是 `error`。失败那一步留下结束时的截图和无障碍树，agent-device 的原始结果在 `<编号>.replay.json`。一条十几秒。
- 会造数据的 App 用例，清理照样跑 `data.py teardown`；回放还不自动跑它。
- 用例有 `mock`（或项目配了 `agent_device.proxy`）的，`replay.py` 每条录制前起代理、按用例现在的 `mock` 换假数据，回放完停掉；整条经过代理的请求存在 `<编号>-proxy.ndjson`。`mock` 和它的假数据文件算进 `case_hash`，改了录制就作废（`stale`）。设备不信任代理的根证书时判 `env`；回放通过但有假数据规则一次都没用到的，结论里会写出来（这次可能打的是真接口）。
- `cases.py lint` 查 `.ad` 存在、每一步都有 `# qa-step`、有检查、没有只等时间的 `wait`、预期里的文字有没有进检查，和上次提交比少了检查要写 `weaken_note`。

## ArcSite App 的录制（arcsite-mcp）

ArcSite 在 macOS、Windows、Android 上的用例，操作和每一步的预期变化用 ArcSite MCP 自己的 scenario 存，JSON 只记它对应哪条用例、哪几步（每一步是 scenario 的一段）：

```text
replays/app/<功能>/01-xxx.json             # case、case_hash、driver: "arcsite-mcp"、script、steps
replays/app/<功能>/01-xxx.scenario.yaml    # 步骤（一个工具调用一步），按段分：s1、s2 …
replays/app/<功能>/01-xxx.expected.json    # 每一步录制时改了什么（路由、弹窗、图纸元素），带步骤的指纹
```

- 用 `arcsite.py close` 存 scenario（按每一步 `begin` 的位置分段），`arcsite.py promote` 存成录制。名字里的 `yyMMdd-HHmmss` 存成 `${run.stamp}`，每次回放各用各的。
- 回放另起一个 MCP 服务跑 `scenario_run`：每一步和录制时比，图纸元素有容差。失败那一段报 `fail`，结论写预期什么、实际什么；App 没起来是 `env`。
- 步骤（工具和参数）改了，指纹对不上，scenario 跑不了：重录这一段。`intent`、`expect`、注释可以改。
- `cases.py lint` 查：`.scenario.yaml` 和 `.expected.json` 成对、段和 steps 对得上、没有 `untranslated` 的步骤，`fragile` 的步骤给提醒；和上次提交比步骤少了、`fragile` 多了要写 `weaken_note`。

## 接口的录制（hurl）

接口用例（`platform: api`）的请求和断言用 Hurl 的写法存在 `.hurl` 里，JSON 只记它对应哪条用例、哪几步：

```text
replays/api/<功能>/01-xxx.json     # case、case_hash、role、driver: "hurl"、script、steps
replays/api/<功能>/01-xxx.hurl
```

- 用 `api.py promote --run <id> --test t1 --to replays/api/<功能>/<用例文件名>` 从 AI 执行时的 `runs/<id>/t1.hurl` 生成：运行编号换成 `{{run}}`，每一步的预期和断言并排打出来。
- 回放在 ego 里按角色的 profile 发请求（`executors/http/runner.mjs`），每条前先核对各角色登录的是谁，登错就是 `env`。断言不过、取值取不到是 `fail`；请求没发出去、写法不支持是 `error`。失败那一步之后的不再跑，`# qa-cleanup` 后面的请求会跑（删这条用例建的数据），清理失败记进 `cleanup`，后面的录制不再跑。
- `cases.py lint` 查：`.hurl` 能解析、执行器支持、地址写 `{{base}}`、没写 `Cookie` / `Authorization`、`X-QA-Role` 的角色在账号表里、`# qa-step` 和 steps 对得上、`# qa-cleanup` 在最后；预期里引号中的值没进断言、改数据却没写清理的给提醒；和上次提交比少了断言要写 `weaken_note`。

## 录制什么时候算定型

新录制或改过的录制，先过 `python3 ~/.claude/skills/qa-agent/scripts/cases.py lint <录制>`，再用 `--verify` 连跑两遍都 `pass` 才算定型，中间不能改任何东西。没定型的不要交给别人用。

改录制不能为了让它通过而放宽：少了检查、`exact` 改成包含、加 `any_status` 或 `known_bug`，`cases.py lint` 都会拦下，要先给用户看，用户同意后在录制顶层写 `"weaken_note"`（原因和谁同意的）。
