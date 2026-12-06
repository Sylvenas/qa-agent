# http（接口路线）

直接测测试环境的接口：请求和断言用 [Hurl](https://hurl.dev) 的写法写在 `.hurl` 里，在浏览器里按角色的登录态发（Playwright，`page.fetch`；旧做法是 ego 的 profile）；断言、取值由 `runner.mjs` 判。和 Web、App 是三条独立的路线，不混用：接口用例只测接口本身，不经过页面。

为什么不直接用 Hurl 跑：登录态由引擎按角色管（自动登录、核对是谁、几个角色同时在线），请求要带上它；所以只借 Hurl 的写法（社区通用、AI 好读好写、`hurlfmt` 能解析），执行器在浏览器里实现常用的部分。

## 准备

- 装 Hurl（要它的 `hurlfmt` 解析 `.hurl`）：`brew install hurl`。还要 Playwright（`install.py` 装，见 `executors/playwright/README.md`）。
- 项目 `config.yaml`：

  ```yaml
  executors:
    api: http
  api:                         # 可选
    base: https://api.example.com   # 接口地址，默认 env.web；要和 home 同源（浏览器的跨域限制照样有）
    home: /app                 # 每个角色的 profile 先打开的页面，默认 env.home
  targets:
    orders-api:
      platform: api
  ```

- 账号：用例的 `role` 和请求里 `X-QA-Role` 的角色，都按 `knowledge/accounts.local.md` 找账号，用这个角色的登录态（`.auth/<角色>.json`），跑之前用 `identity` 核对登录的是谁；配了 `login` 的，没登录、登错人时自动登录或切换，还不行才停（`env`）。几个角色各开一个浏览器上下文，可以同时在线。权限测试要按「角色 × 接口」准备齐账号：拥有者、同 Org 没权限的成员、别的 Org 的人；不登录写 `none`，不用账号。
- `doctor.py` 会查 Hurl、Playwright、接口地址（`api.py check`）。

## 写用例

用例放在 `tests/api/<功能>/`，格式和别的用例一样（`docs/tests.md`），`platform: api`。`do` 写调哪个接口做什么，`expect` 写返回里要看到什么：状态码、哪个字段等于什么、列表里有没有、错误码和提示。先定范围：功能地图写这个功能有哪些接口、参数、权限、会触发的状态变化，必测项按 `tests/checklists/接口.md`（通用检查和权限矩阵）。

- 接口用例不写 `mock`（测的就是真接口），不用 `setup`：前置数据在 `.hurl` 里用接口建、用 `[Captures]` 取 id。
- 会建数据的：名字用 `{{prefix}} {{run}} …`（用例里写成「<前缀> <运行编号> …」）；`.hurl` 里自己删，再写 `# qa-cleanup` 兜底（见下），用例写 `teardown: []`；或者 `teardown` 写类型，用完跑 `data.py teardown`。

## AI 执行一条用例

在项目的 `.qa-agent/` 目录下。运行编号用 `qa.py run-id` 领，`t1` 是这条用例在本次运行里的编号。

1. 按用例写 `runs/<id>/t1.hurl`（写法见下），每一步一个 `# qa-step`，断言照 `expect` 写。
2. 跑：

   ```bash
   python3 ~/.claude/skills/qa-agent/scripts/api.py run runs/<id>/t1.hurl --case tests/api/<功能>/01-xxx.yaml --run <id> --test t1
   ```

   默认前面失败了也接着跑完，好留全证据（`--stop-on-fail` 遇到失败就停）。写错了（地址、字段名）改 `.hurl` 重跑，证据会覆盖。不确定返回长什么样时，先只写 `HTTP` 和宽松的断言跑一遍，看证据再写实。
3. 证据（`runs/<id>/`）：
   - `t1-s1.network.json`：这一步的请求，一个请求一条：`url`、`method`、`postData`、`status`、`body`、`role`、`line`（`.hurl` 的行号）、`asserts`（每个断言的行号、原文、过没过、实际值）、`captures`、`error`。字段和 Web 的 `network.json` 兼容，`mock.py save` / `check` 能直接用。
   - `t1.api.json`：每一步过没过、失败的断言、各角色登录的是谁、清理的结果。
4. 核对：另起 agent 按用例的 `expect` 看 `network.json`，不只看断言过没过：断言是 AI 写的，可能写松了。
5. 核对通过后存成录制：

   ```bash
   python3 ~/.claude/skills/qa-agent/scripts/api.py promote --run <id> --test t1 --to replays/api/<功能>/01-xxx
   ```

   会把运行编号换回 `{{run}}`，并把每一步的预期和断言并排打出来，预期里引号中的值没进断言的会提醒。再 `cases.py lint`、`replay.py … --verify` 连跑两遍。

## .hurl 的写法

```hurl
# qa-step s1
POST {{base}}/api/orders/create
{"name": "{{prefix}} {{run}} 订单", "amount": 100}
HTTP 200
[Captures]
order_id: jsonpath "$.data.id"
[Asserts]
jsonpath "$.code" == 0
jsonpath "$.data.name" == "{{prefix}} {{run}} 订单"

# qa-step s2
POST {{base}}/api/orders/delete
X-QA-Role: other-org-user
{"id": {{order_id}}}
HTTP 200
[Asserts]
jsonpath "$.code" != 0

# qa-cleanup
POST {{base}}/api/orders/delete
{"id": {{order_id}}}
HTTP *
```

- **约定**：地址写 `{{base}}/…`；不写 `Cookie`、`Authorization`（登录态由 profile 带）；换角色用请求头 `X-QA-Role: <角色>`，不登录写 `X-QA-Role: none`，不写就是用例的 `role`（这个头发之前会去掉）。`cases.py lint` 查这几条。
- **变量**：`{{base}}`、`{{run}}`、`{{prefix}}`（`api.py vars` 打印），`[Captures]` 取到的值，`api.py run --var k=v` 传进来的（值能按 JSON 读的按原类型，比如数字；`promote` 会把它们存进录制，回放时照样传）。JSON 请求体里，引号外的 `{{x}}` 按原类型插（数字还是数字），引号里的按字符串插。
- **类型是严格比的**：`jsonpath "$.amount" == 100` 遇到返回 `"100"` 算不过（接口把数字改成字符串就是回归）；只有预期整个是一个 `{{变量}}` 时，数字和字符串按字面比。取不到值时，除了 `exists`，别的断言（包括 `!=`、`not …`）都算不过，所以「被拒」写 `jsonpath "$.code" != 0` 时，返回里没有 `code` 也会报出来。
- **`# qa-cleanup`**：写在最后，它后面的请求只在前面有请求失败时才跑，用来删这条用例建的数据（回放失败会停在那一步，后面的删除跑不到）。它可能删已经删过的数据，所以写 `HTTP *`、不写断言：请求发出去了就算清理过；没发出去记 `FAILED` 进结论的 `cleanup`，回放就停下，免得环境没还原。
- **执行器支持的**（不支持的 lint 报错）：
  - 请求：方法、地址、请求头、`[QueryStringParams]`、`[FormParams]`、JSON 和文本请求体、`[Options]` 里的 `delay`、`retry`、`retry-interval`（轮询异步结果用；写死数字，可以带 `ms`、`s`、`m`）。
  - 响应：`HTTP` 行只写状态码（`HTTP 200`、`HTTP *`）；Hurl 允许在 `HTTP` 行下面直接写响应头、响应体当断言，执行器不支持，都写进 `[Asserts]`。
  - 查询：`status`、`header`、`jsonpath`、`body`、`regex`、`url`、`duration`、`variable`。不支持 `cookie`（浏览器里读不到 HttpOnly）、`xpath`、`certificate` 这类。
  - JSONPath：`$.a.b`、`['a']`、`[0]`、`[-1]`、`[*]`、`.*`、`..a`、`[?(@.a.b == 'x')]`（`== != < <= > >=`，也可以只写 `[?(@.a)]`）。
  - 过滤：`count`、`nth`、`first`、`last`、`toInt`、`toFloat`、`toString`、`regex`、`split`、`replace`。
  - 断言：`==`、`!=`、`>`、`>=`、`<`、`<=`、`startsWith`、`endsWith`、`contains`、`includes`、`matches`、`exists`、`isEmpty`、`isBoolean`、`isCollection`、`isNumber`、`isInteger`、`isFloat`、`isString`、`isIsoDate`，前面可以加 `not`。
- 浏览器的跨域限制照样有：只能测和 `home` 同源（或允许跨域）的接口。

## 回放

`replay.py replays/api/<功能>` 和别的录制一起跑，不调模型，一条几秒到十几秒。

| 结论 | 什么时候 |
| --- | --- |
| `pass` | 全部断言通过 |
| `fail` | 断言不过、或取值取不到（返回结构变了）：疑似回归，交给 AI 核实 |
| `error` | 请求没发出去、写法执行器不支持（JSONPath 写错也算这里） |
| `env` | 角色的 profile 没登录、登错人、账号表里没有这个角色 |
| `flaky` | 第一次没过、重跑过了 |

失败那一步之后的不再跑（标 `untested`），`# qa-cleanup` 会跑。录制格式见 `docs/replays.md`「接口的录制」。

## 通用检查和权限矩阵

社区的做法（Schemathesis 的通用检查、OWASP 的越权测试）落到这里，是 `tests/checklists/接口.md` 的必测项，每个被测接口都过一遍：

- 不登录要被拒；别的 Org、没权限的角色要被拒，被拒后拥有者再查，数据不变。
- 缺字段、类型错、超长、负数、空字符串：被拒，有明确的错误码和提示，不能 5xx。
- 建了能查到、改了查到新值、删了查不到；不允许的状态变化被拒。
- 重复提交不能建出两条。

权限矩阵：每个改数据的接口 × 每个角色（拥有者、同 Org 没权限的、别的 Org 的、不登录）写成一张表，每格一条请求（`X-QA-Role`），预期是允许还是被拒。缺账号的格子写进「没测完」，不要拿别的账号顶。
