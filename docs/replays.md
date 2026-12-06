# replays：录制与回放

用例被 AI 执行、核对通过后，把每一步「做了什么、怎么判断对」存成一份录制。之后先用录制回放：不调模型，几秒到几十秒一条；
只有回放不过的，才交给 AI。用例（do / expect）是标准答案，录制是从它生成的、可以随时重新生成的缓存：用例一改，录制就作废（`stale`）。

| 路线 | 录制 | 回放用 |
| --- | --- | --- |
| 网页、手机网页（H5） | JSON + 同名 `.spec.mjs`（Playwright 代码），见下面「网页的录制（Playwright）」 | Playwright Test |
| App（含 App 里的网页） | JSON + 同名 `.ad`，见「App 的录制」 | agent-device |
| 接口 | JSON + 同名 `.hurl`，见「接口的录制」 | 浏览器里按角色发请求 |

网页还有一种旧的录制：整份 JSON 写动作和检查（下面「文件」到「检查」几节），0.7 之前用 ego 录的都是它。它照样能在 Playwright 上回放，不用改；新录制一律用 `.spec.mjs`，旧录制要改、或者 `stale` 了，就换成 `.spec.mjs`。

## 网页的录制（Playwright）

```text
replays/web/<功能>/02-xxx.json        # 用例、步骤、角色
replays/web/<功能>/02-xxx.spec.mjs    # 每一步的操作和检查
```

```json
{
  "case": "tests/web/tax-rates/02-group-lifecycle.yaml",
  "case_hash": "replay.py --hash 生成",
  "recorded_from": "run 20261205-04-xt（AI 执行）",
  "role": "settings-user",
  "driver": "playwright",
  "script": "02-group-lifecycle.spec.mjs",
  "url": "/admin/tax_rates",
  "steps": [{ "id": "s1", "do": "…" }, { "id": "s2", "do": "…" }],
  "snapshots": [ … ], "cleanup": [ … ], "known_bug": { … },
  "pending": [{ "step": "s4", "decision": "取消选 product 后单位要不要还原" }],
  "verified": { "run": "20261205-18-xt", "at": "2026-12-05", "sha": "replay.py --verify 写" }
}
```

```js
// replays/web/tax-rates/02-group-lifecycle.spec.mjs（不用 import 任何包）
export default async ({ page, step, expect, net, api, snap, name, run, h, cleanup, setup }) => {
  cleanup("删掉这条录制建的 tax group", async () => { /* 用 api() 查名字、删掉；不管成败都跑 */ });
  await step("s1", async () => {
    const m = net.mark();
    await page.getByRole("button", { name: "New" }).click();
    const d = page.getByRole("dialog", { name: "Add Tax Rates Option" });
    await d.getByLabel("Name").fill(name("Group"));
    await d.getByRole("button", { name: "Add", exact: true }).click();
    const [r] = await net.wait(m, { method: "POST", path: "/api/tax_group/add/" });
    expect(r.res.code).toBe(0);
    await expect(page.getByText("add tax success.")).toBeVisible();
  });
};
```

- 用 `web.py promote --run <id> --test t1 --to replays/web/<功能>/<用例文件名>` 从 AI 执行时的步骤脚本（`runs/<id>/t1.steps/`）生成 JSON 和 `.spec.mjs` 草稿，再把每一步的检查补上：从核对通过的证据里提炼，写成 `expect`。去掉只为探索写的代码。
  - 用例有 `setup` 的：执行前 `data.py setup … --test t1` 存下的 `t1.setup.json` 里的 id、名字，在起始页和代码的字符串里自动换成引用（`{{p.id}}`、`setup.p.id`）；字符串里写死的「<前缀> <运行编号>」换成 `${name()}`。换不掉的（数字等）会列出来手改。
  - 核对通过的步骤，草稿里带「候选（自动）」检查，只生成请求这一类（宁可少、不要错）：
    - 看起来会改数据的接口，和预期里写到完整路径的接口：`net.wait` 按方法 + 完整路径等到（`{ method, path }`，不会认成同前缀的别的接口），核对状态、返回的 code；改数据的接口再比请求体，发了几次就等几次。路径里有页面上刚建的数据的 id（不是 setup 造的）就不生成，回放时对不上。
    - `--control` 的对照查询：照执行时的方法、原样的请求体再发一次并等到它，和预期里「没有 …」的请求。
    - 页面上看得到的（文字、弹窗、列表）不生成，按预期自己写；执行时 `returned` 的值放在一行注释里参考（写法和检查一样：setup 的值是引用、名字是 `name()`）。
    - setup 造的值换成引用，带运行编号的名字换成 `name()`，时间、uuid、长 id 换成正则。逐条对照用例的预期核对：对的删掉标记留下，不对的删掉；还有标记时 `cases.py lint` 报错。这次没过的步骤（待拍板、已知 bug）不生成，只留 TODO：照这次看到的值写就成了把现状当预期。
  - 待拍板的步骤：`--pending s4,s5` 指定这次没过的；不给就看 `run.json` 里这条用例的步骤结论；`run.json` 还没写时不猜，会提示用 `--pending`。
- `url`：开始前先打开的页面（相对功能的域名）；可以写 `{{<as>.<字段>}}` 引用 `setup` 造出来的数据，如 `/app/proposal/detail/v2/{{p.id}}`（回放先造数、再打开）；域名、设备按用例的 `target`（`config.yaml` 的 `base`、`device`），角色的登录态见 `executors/playwright/README.md`。
- 代码拿到的：
  - `page`：Playwright 的 Page。按角色、文字、label 找元素（`getByRole`、`getByLabel`、`getByText`），弹窗里的先找弹窗；不写 UI 库的类名，非用不可的放进项目的 `helpers.mjs`，用 `h.<名字>()` 调。
  - `step(编号, async () => {…})`：编号对上 JSON 的 `steps`。每一步至少一个 `expect`。
  - `expect`：Playwright 的 expect，看得见的用 `await expect(locator).toBeVisible()` / `toHaveText()` / `toHaveValue()` / `toBeChecked()`（会自己等），数据用 `expect(x).toBe()` / `toEqual()` / `toMatchObject()`。
  - `net`：`net.mark()` 记位置，`await net.wait(m, { method: "POST", path: "/…/add/" })` 等这之后这个请求返回（`{ count: 2 }` 等两个），`net.find(m, …)` 不等。请求按方法 + 完整路径（不含域名和 `?` 后面）精确对上；也可以写地址片段 `"/片段/"`，含这一段就算，会认成同前缀的别的接口（`/groups/` 也认 `/groups/add/`），只在「没发请求」这种越宽越严的检查里用。每项有 `body`（请求体）、`status`、`res`（返回），JSON 都解析好了。「没发请求」：`expect(net.find(m, "/save/")).toHaveLength(0)`，之前先 `await api(…)` 一个查询并 `net.wait` 到它当对照。
  - `api(url, body, method)`：用这个角色的登录态调接口，返回 JSON；查当前数据、做对照用。
  - `snap("名字:路径")`：JSON 里 `snapshots` 存的快照（同旧录制，同一次运行只取一次）；环境里会变的值用它，不写死。
  - `name("…")`：「<前缀> <运行编号> …」，界面上填的名字用它，每次回放不同，清理认得出。
  - `cleanup(说明, async () => {…})`：不管成败最后都跑，删掉这条录制建的、造数接口删不了的数据。`teardown`（用例里写的类型）和 JSON 的 `cleanup.restore` 也会跑。
  - `setup`：用例写了 `setup` 的，回放开始前照样按它造数（名字带这次回放的运行编号），造出来的按 `as` 放在这里，如 `setup.p1.name`、`setup.p1.id`；造不出来整条判 `env`。测完和界面上建的一起按 `teardown` 删。
- 清理认得出名字被改掉的数据：项目造数接口的类型写了 `created(r)` / `deleted(r)`（见 `executors/web/data.mjs` 开头）的，回放里页面发出的「建了 / 删了」请求会按 id 记进账本，`teardown` 时除了按名字前缀找，还按这些 id 删。名字被产品 bug 改掉（不再以前缀开头）的也删得掉。
- 待拍板的步骤：用例里写了 `conflict`、没写 `bug` 的步骤（预期按需求或通用规则写，代码现在另有做法，等人拍板），在 JSON 的 `pending` 里标出来，这条用例照样能录。这一步的检查照样按用例的预期写，不要改成现状。回放时：
  - 这一步有检查没过（`expect` 不过；找不到元素不算）：这一步记「待拍板仍在」，**接着跑后面的步骤**（写了 `"stop": true` 的才停，用在失败后页面没法接着操作的步骤）；别的步骤都过，整条判 `pending`。
  - 写了 `detail_contains` 的，失败信息里要有这一段才算待拍板，对不上照常判 `fail`。一般不写：同一步里还有别的检查、只想让其中一条算待拍板时才写。
  - 这一步反而过了：整条判 `resolved?`，可能已经按预期改了，AI 确认后告诉用户去掉待拍板。
  - 拍板之后：确认是 bug 的，用例那一步写 `bug`，录制的 `pending` 换成 `known_bug`；确认不是 bug 的，改用例的预期（录制作废，重新录）。
- 已知 bug 的步骤（录制 JSON 的 `known_bug`）回放时和待拍板一样：这一步检查没过，记下来，**接着跑后面的步骤**。后面都过，整条判 `known-bug`；后面还有步骤没过，是新问题，整条判 `fail`，不会被已知 bug 盖住。bug 触发后页面没法接着操作的，在 `known_bug` 里写 `"stop": true`，到这一步就停。
  - `decision` 写待拍板的问题一句话（必填）；要写 `detail_contains` 的，先回放一遍看失败信息再写，或者在检查里写自定义的失败信息（`expect(x, "…").toBe(…)`）直接用它。`web.py promote` 会把这次执行没过的 `conflict` 步骤列进 `pending`（见上）。
- 只改共用设置、不造数据的功能（Org 级设置、邮件模板这类，大家共用、测完要和开始前一模一样）：造数接口管不了，用快照和还原。
  - AI 执行时：
    - 开始前用 `web.py run` 调查询接口存快照：脚本 `export default async ({ page }) => JSON.parse((await page.fetch("/api/…/query/")).body)`，把打印出来的 `result` 存成 `runs/<id>/snapshot-<名字>.json`。
    - 每条用例改过的设置，在这条用例的最后一步写回快照里的原值（`page.fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(…) })`）。不要拖到整次运行最后：中途停下时，别人用到的就是改过的。
    - 整次运行最后再查一次，和快照逐项比，结果写进报告的「测试数据」。
  - 录制里：JSON 写 `snapshots`（开始前存一份，同一次运行只取一次），然后按保存接口的写法二选一：
    - 保存接口收的正好是快照里某一段的原样（整个设置对象）：写 `cleanup.restore`，回放不管成败都会比对、不一样就写回（见下面「旧的网页录制」的 `snapshots`、`cleanup`）。
    - 收的是另一种结构（如只收 `{ type, content }`）：在 `.spec.mjs` 里写 `cleanup("还原 …", async () => { const old = snap("templates:data.2"); await api("/…/update/", { type: old.type, content: old.content }); })`，最后再查一次，和快照不一样就 `return false`（记成清理失败，同目录后面的录制不跑）。
    - 检查里要比原值的，用 `snap("名字:路径")`，不要把这次看到的内容写死：同事改了设置，回放就会误判失败。`web.py promote` 生成的请求体检查里，长文本（超过 80 个字或带换行）不整段写，带运行编号的只查填进去的那段在。
- 不用 `page.waitForTimeout` 等时间：等一个看得见的条件或一个请求。
- 结论：`expect` 不过是 `fail`（`expect.soft` 不过也算）；打不开起始页是 `env`；找不到元素、点不了（等超时、不唯一）是 `miss`；别的错（代码写错）是 `error`；失败那步之后的不再跑（待拍板的步骤除外，见上）。失败的一步留 `<编号>-<步骤>-failed.png`、`<编号>-<步骤>.network.json` 和整条的 `<编号>.trace.zip`（`npx playwright show-trace` 打开，能看每个操作前后的页面）。
- `cases.py lint` 查：`.spec.mjs` 存在、每一步都有 `step()` 和 `expect`、没有 `waitForTimeout`；`pending` 只能标用例里写了 `conflict`、没写 `bug` 的步骤，`decision` 要写，`detail_contains` 写了就不能还是 TODO；用了 `force: true`、UI 库类名的提醒；预期里引号中的文字没进这一步的代码（`{{run}}` 和 `name()` 对得上的不算）、预期说到请求却没看请求的提醒；和上次提交比少了 `expect`、多了 `toContainText` / `expect.soft`、加了 `known_bug` 或 `pending` 要写 `weaken_note`。

## 旧的网页录制（JSON 动作，0.7 之前）

### 文件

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
- `known_bug`：只给带 `known-bug` 标签的用例写，`step` 是核对已知问题的那一步，这一步检查没过就算「已知 bug 仍在」。`detail_contains` 可选：同一步里还有别的检查、只想让其中一条算已知 bug 时，写预期失败信息里的一段，对不上仍判 `fail`。
  - bug 记录是这次运行刚发现的（还在 run.json 的 `knowledge.proposals` 里，收尾 `knowledge.py apply` 才建）：用例照样写 `bug`，`cases.py lint` 加 `--run <运行编号>` 就先认，只提醒，不用为了录制提前收尾。
- `snapshots`：开始前调接口存一份原始数据（存进 run 目录），检查和清理都可以引用它，写法 `名字:路径`，如 `payment:data.result.0.deposit`。路径按接口原样返回的结构写（通常有一层 `data`）。同一条录制在一次运行里只取一次，重跑和 `--verify` 第二轮都用第一次的，不会把改了一半的数据当成原始数据。
- `cleanup`：目前只支持 `restore`，不管成功失败都会执行：先比对当前数据和快照，不一样才把快照原样写回。快照里没有要还原的路径时，这条录制不跑（`env`）。回放进程超时被结束时，`replay.py` 会单独补做还原，并关掉留下的 TaskSpace。

### 找元素（target）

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

### 动作（actions）

| 动作 | 写法 |
| --- | --- |
| 点击 | `{ "click": target }` |
| 输入（输入后回读，不一致重试一次） | `{ "fill": { "target": target, "value": "12.5" } }` |
| 勾选到指定状态（已是就不点） | `{ "check": { "target": { "label": "…" }, "value": false } }` |
| 下拉选一项 | `{ "pick": { "target": { "label": "Ratio", "kind": "combobox" }, "option": "Percentage (eg. 50%)" } }` |
| 等出现 / 消失 | `{ "wait": { "text": "…" } }`、`{ "wait": { "text": "…", "gone": true } }` |
| 刷新、跳转、按键 | `{ "reload": {} }`、`{ "goto": "/admin/payment" }`、`{ "press": "Escape" }` |

`fill` 和 `check` 的值也可以来自快照：`"value_snapshot": "payment:data.result.0.deposit.value"`，加 `"negate": true` 取反。

### 检查（checks）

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
python3 ~/.claude/skills/qa-agent/scripts/replay.py replays/web/product-group-create/06-double-submit.json --no-retry   # 修完只复测这一条
```

每条的结论（失败默认重跑一次区分 `flaky`；命中已知 bug 的不重跑，`--no-retry` 都不重跑）：

| 结论 | 意思 | 谁接手 |
| --- | --- | --- |
| `pass` | 通过 | — |
| `flaky` | 第一次没过、重跑通过 | AI 找到不稳的原因修录制：用 `wait` 等看得到的条件，不加 `sleep`，不放宽检查。修 3 次还不稳就删掉录制（用例留给 AI 执行），原因写成知识库的 `caution` 记录 |
| `fail` | 检查不过，重跑仍不过 | AI 按用例从失败那步执行一遍，确认是退化还是录制写错 |
| `miss` | 某一步找不到目标或不唯一 | AI 接手这一步：页面改了就更新录制，并写 procedure 记录替换旧的 |
| `stale` | 用例文件改过，录制作废 | AI 重新执行这条用例并重新录制 |
| `known-bug` | 没过的只有已知 bug 那一步（网页录制会接着跑完后面的步骤，后面都过） | 不用处理，结果里注明「已知 bug 仍在」 |
| `fixed?` | 标了已知 bug 却通过了 | AI 确认 bug 是否已修，修了就更新知识和用例标签 |
| `pending` | 只在待拍板的步骤上失败，别的步骤都过 | 不用处理，等人拍板 |
| `resolved?` | 待拍板的步骤通过了 | AI 确认是不是已经按预期改了，告诉用户可以去掉待拍板 |
| `env` | 没登录、登错人（和 accounts.local.md 的邮箱对不上），且自动登录不了（没配 `login`、没写密码、登录失败）；快照里没有要还原的数据；`setup` 造数失败；前面同类数据清理失败、这条没跑 | 人先处理环境，再重跑 |
| `error` | 回放器出错、录制写错，或清理失败 | 清理失败时，同一功能目录、用到同类数据的录制不再跑，别的照跑；最后打印要人工核对的 |

没定型的录制（没跑过 `--verify`，或定型后改过 JSON、`.spec.mjs`）回放时在结论后标「（录制没定型）」。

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
  "known_bug": { "step": "s2", "record": "app/…/bug-xxx.md" }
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

## 接口的录制（hurl）

接口用例（`platform: api`）的请求和断言用 Hurl 的写法存在 `.hurl` 里，JSON 只记它对应哪条用例、哪几步：

```text
replays/api/<功能>/01-xxx.json     # case、case_hash、role、driver: "hurl"、script、steps
replays/api/<功能>/01-xxx.hurl
```

- 用 `api.py promote --run <id> --test t1 --to replays/api/<功能>/<用例文件名>` 从 AI 执行时的 `runs/<id>/t1.hurl` 生成：运行编号换成 `{{run}}`，每一步的预期和断言并排打出来。
- 回放在浏览器里按角色的登录态发请求（`executors/http/runner.mjs`），每条前先核对各角色登录的是谁，登错就是 `env`。断言不过、取值取不到是 `fail`；请求没发出去、写法不支持是 `error`。失败那一步之后的不再跑，`# qa-cleanup` 后面的请求会跑（删这条用例建的数据），清理失败记进 `cleanup`，后面的录制不再跑。
- `cases.py lint` 查：`.hurl` 能解析、执行器支持、地址写 `{{base}}`、没写 `Cookie` / `Authorization`、`X-QA-Role` 的角色在账号表里、`# qa-step` 和 steps 对得上、`# qa-cleanup` 在最后；预期里引号中的值没进断言、改数据却没写清理的给提醒；和上次提交比少了断言要写 `weaken_note`。

## 录制什么时候算定型

新录制或改过的录制，先过 `python3 ~/.claude/skills/qa-agent/scripts/cases.py lint <录制>`，再用 `--verify` 连跑两遍，中间不能改任何东西。每条录制各自判定：两遍都是 `pass`、都是 `known-bug` 或都是 `pending` 的定型，`replay.py` 在它的 JSON 里写 `verified`（录制的指纹）；别的不定型（去掉 `verified`），修好后单独对它再跑 `--verify`。一批里有一条不稳，不影响别的定型。没定型的不要交给别人用。

能存录制的用例：整条通过的；只在已知 bug（用例写了 `bug`）或待拍板（写了 `conflict`、没写 `bug`）的步骤上失败的。在别的步骤上失败的，先查清楚（修用例、记 bug 或进待拍板）再录。

改录制不能为了让它通过而放宽：少了检查、`exact` 改成包含、加 `any_status` 或 `known_bug`，`cases.py lint` 都会拦下，要先给用户看，用户同意后在录制顶层写 `"weaken_note"`（原因和谁同意的）。
