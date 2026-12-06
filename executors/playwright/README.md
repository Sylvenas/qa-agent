# playwright（网页和手机网页 H5 的执行工具）

用 [Playwright](https://playwright.dev)（Apache-2.0）操作测试环境的网页：AI 按用例执行、每步取证，回放录制，造数、接口路线、自检也用它开浏览器。手机上看的网页（H5）用 Playwright 的设备模拟（屏幕尺寸、触摸、UA）。App 里用 WebView 打开的网页不在这条路线上，走 `executors/agent-device/`。

## 准备

- Node.js 18 以上。`python3 ~/.claude/skills/qa-agent/scripts/install.py` 会在本目录 `npm install` 并装 Chromium；手动装：`cd ~/.claude/skills/qa-agent/executors/playwright && npm install && npx playwright install chromium`。
- 项目 `config.yaml`：

  ```yaml
  executors:
    web: playwright            # 不写也是它
  env:
    web: https://test.example.com
    h5: https://m.test.example.com      # 有手机网页的再写
  targets:
    checkout:
      platform: web
      url: /checkout
    order-h5:                  # 不在 env.web 上的页面
      platform: web
      base: h5                 # env 里的 key，或完整网址
      device: "iPhone 13"      # Playwright 的设备名；不写是桌面 1440×900
      url: /order/
  playwright:                  # 可选
    helpers: executors/playwright/helpers.mjs   # 项目的辅助函数，见下
    settle_ms: 20000           # AI 执行时每一步最多等页面停下来多久（默认 10000），测试环境慢时调大
  ```

- 账号：`knowledge/accounts.local.md`，网页、App、接口三条路线共用。不用建浏览器 profile。

## 登录态

每个角色一个文件：`.qa-agent/.auth/<角色>.json`（Playwright 的 storageState：cookie 和 localStorage）。目录里自带 `.gitignore`，不进 git。

- 开浏览器前先调 `identity` 接口核对文件里登录的是不是这个角色；不是、没登录、过期了，按 `config.yaml` 的 `login` 用账号表里的密码登录，再存回文件。只在 `login.hosts` 的域名上登录；登录接口限频，失败了不要反复重试。
- 访客角色不带登录态（一个干净的浏览器上下文），不用先退出。
- 每个角色一个浏览器上下文，几个角色可以同时在线、互不影响。
- `python3 $E/scripts/web.py auth` 核对、刷新所有角色（`doctor.py --login` 也是它）。
- 账号表里不想写密码的账号（比如个人账号）：请用户跑 `python3 $E/scripts/web.py auth --role <角色> --manual`，在弹出的浏览器里登录一次，核对是这个人后存下登录态；过期了再登一次。
- 密码只在 `host.mjs` 的进程里用：不打印、不进作业文件；请求证据里密码字段换成 `***`。

## AI 执行一条用例

在项目的 `.qa-agent/` 目录下，运行编号用 `qa.py run-id` 领，`t1` 是这条用例在本次运行里的编号。

1. 开会话（后台一直开着的浏览器）：

   ```bash
   python3 $E/scripts/web.py open --run <id> --test t1 --role settings-user --target tax-rates
   ```

   打印登录的是谁（`who`）、打开的页面。起始页只等 DOM 加载完，超时（45 秒）自动再试一次；还是打不开会说明原因（测试环境慢或挂了），等一会儿再开。起始页默认是功能的 `url`，`--url` 可以换；域名和设备按功能的 `base`、`device`。要看着浏览器操作加 `--headed`。用例有 `mock` 的先 `mock.py rules <用例> --out runs/<id>/t1-mock.json`，再加 `--mock runs/<id>/t1-mock.json`。

2. 每一步写一个小脚本交给 `step`，它在同一个页面上接着执行，并且自动取证：

   ```bash
   python3 $E/scripts/web.py step --run <id> --test t1 s1 - <<'EOF'
   export default async ({ page }) => {
     await page.getByRole("button", { name: "New" }).click();
     const d = page.getByRole("dialog", { name: "Add Tax Rates Option" });
     await d.getByRole("button", { name: "Add", exact: true }).click();
   };
   EOF
   ```

   - 脚本 `export default async (ctx) => { … }`，不用 import 任何包。`ctx` 里有：`page`（Playwright 的 Page，另外有 `page.fetch(url, { method, headers, body })` 用这个页面的登录态调接口）、`context`、`h`（项目的辅助函数）、`data()`（造数，同 `executors/web/data.mjs` 的 `load`）、`name("…")`（「<前缀> <运行编号> …」，界面上填的名字用它，清理才认得出）、`run`、`usePage(p)`（切到新开的标签页）。
   - 按看得见的东西找元素：`getByRole`、`getByLabel`、`getByText`、`getByPlaceholder`，弹窗里的先 `getByRole("dialog", { name })` 再往里找。项目知识库 `knowledge/memory/web/` 里有这个页面怎么找元素的记录，先看。
   - 取证：操作前开始记请求和提示条，操作后等页面停下来（这一步的请求都返回、不转圈、文字不再变，最多 10 秒），留下 `t1-s1.png`、`t1-s1.network.json`（请求体和返回，含 env 里各域名的接口）、`t1-s1.state.json`（弹窗、表单字段的当前值、报错、提示条）；脚本有返回值或报错时还有 `t1-s1.extra.json`。打印的摘要里有这些的要点，核对看文件。
   - 打印里 `settled` 为 false：证据可能不全，不拿它判对错。**不要重做这一步**（会建数据的会再建一条），用 `web.py step --run <id> --test t1 s1 --again` 接着等（默认最多 30 秒，`--settle-ms` 可改）、重新取证：之前没返回的请求换成返回后的，之后才发出的（如保存后刷新列表）补进来，截图和页面状态重取。只能对刚做完的那一步用。测试环境一直慢的，在 `config.yaml` 写 `playwright: { settle_ms: 20000 }` 改每一步的默认等待。
   - 项目造数接口的类型写了 `created` / `deleted` 的，这一步里页面上建、删的数据会记进 `runs/<id>/data.json`（打印里有 `data`），报告的造数条数算上它们，`data.py teardown --run <id> --kinds <类型>` 按 id 删得掉（名字被改掉的也行）。
   - 「没发某个请求」：加 `--control '{"url": "/api/…/query/", "body": {}}'`（不改数据的查询，在页面里发），网络记录里有这个对照请求、没有那个保存请求，才算没发。
   - 只改共用设置（Org 级设置、模板）、不造数据的功能：开始前存快照，每条用例结束前写回原值，见 `docs/replays.md`「只改共用设置、不造数据的功能」。
   - 脚本报错（找不到元素等）时照样取证，`ok` 为 false、`error` 写原因。这一步的操作没做完：看截图和页面状态，改脚本重做这一步。
   - 每一步最后一次执行的脚本存在 `runs/<id>/t1.steps/s1.mjs`，存录制时用。

3. 只看不取证（打开前先只读看一遍页面、读数据）：`web.py run --run <id> --test t1 - <<'EOF' … EOF`，脚本的返回值打印出来。
4. 一条用例要两个角色同时在线（如销售端发出、客户在手机上打开）：再开一个会话，用 `--session` 区分：`web.py open --run <id> --test t1 --session t1-guest --role guest --target order-h5 --url <链接>`，`step` / `run` 也带 `--session t1-guest`。
5. 用完关掉：`web.py close --run <id> --test t1`（或 `--all`）。登录态存回 `.auth/`；开了 `--mock` 的，用到了哪些规则写进 `<会话>-mock-hits.json`；开了 `--trace` 的存 `<会话>.trace.zip`（`npx playwright show-trace` 打开）。`web.py status` 看还有哪些开着。

## 录制和回放

AI 执行并核对通过的用例存成录制：`replays/web/<功能>/<用例文件名>.json`（记用例、步骤、角色）+ 同名 `.spec.mjs`（Playwright 代码，每一步一个 `step("sN", …)`，先操作、再 `expect` 检查）。写法见 `docs/replays.md`「网页的录制（Playwright）」。

```bash
python3 $E/scripts/web.py promote --run <id> --test t1 --to replays/web/<功能>/<用例文件名>   # 用这次的步骤脚本生成草稿，检查要自己补
python3 $E/scripts/cases.py lint replays/web/<功能>/<用例文件名>.json
python3 $E/scripts/replay.py replays/web/<功能>/<用例文件名>.json --verify
```

回放用 Playwright Test 跑（`replay.spec.mjs`），每条一个新的浏览器上下文；失败时留截图、这一步的请求和 trace。旧的 JSON 动作录制（没有 `driver` 的）也照样在 Playwright 上跑，不用改；要改它的时候再换成 `.spec.mjs`。

## 项目的辅助函数（可选）

页面上反复用、又只能按 UI 库的写法操作的（比如某种下拉框要等动画再点选项），写成项目的 `helpers.mjs`，执行时的脚本和录制都用 `h.<名字>(…)` 调，不要每条录制各写一遍：

```js
// .qa-agent/executors/playwright/helpers.mjs
export default ({ page }) => ({
  async pick(dialog, label, option) {            // 下拉框选一项
    await dialog.getByRole("combobox", { name: label }).click();
    await page.getByRole("option", { name: option, exact: true }).click();
  },
});
```

引擎不放任何 UI 库的写法；类名、动画这类只写在项目里。

## 文件

| 文件 | 做什么 |
| --- | --- |
| `host.mjs` | 开浏览器、按角色的登录态开上下文、给页面加 `fetch` / `cdp` / `events`（和 `executors/web/` 的通用模块对上） |
| `session.mjs` | AI 执行时的浏览器会话（`web.py open` 起，`step` / `run` / `close` 发命令） |
| `job.mjs` | Python 脚本把作业交给 Playwright（回放旧录制、造数、接口路线） |
| `replay.spec.mjs`、`replay.config.mjs` | 回放 `.spec.mjs` 录制（`replay.py` 调） |
| `net.mjs` | 录制里的 `net`：记请求、等请求返回 |
| `auth.mjs` | 核对、刷新各角色的登录态 |
