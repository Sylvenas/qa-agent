# ego（Web 执行工具）

用 ego-browser 操作测试环境的网页。先运行 `ego-browser skill`，按它的用法写脚本。

- **一个角色一个 ego profile**：角色和 profile 的对应在 `knowledge/accounts.local.md`。一个角色开一个 TaskSpace；一条用例要两个角色时同时开两个。
- **打开前核对身份**：`evidence.mjs` 的 `whoami(page, 邮箱, env.identity)`，按项目 `config.yaml` 的 `identity` 调接口、取姓名、组织、权限。没登录或登错人就停下请用户在 ego 里重新登录。
- **定位元素**：先看项目 `knowledge/memory/web/global/` 里的记录。
- **证据**：AI 执行时用 `evidence.mjs`：`whoami` 核对身份；每步 `recorder().begin()` → 操作 → `end(步骤编号)`，先等这一步的请求都返回、页面停下来（最多 10 秒，没停下来会在 `state.settle` 里写明还差哪些请求），再留下截图、这一步的请求和返回、页面状态（弹窗、表单字段的当前值、提示和报错、标红的字段、几秒就消失的提示条）；「没发请求」用 `noRequest`，要带对照查询。用法写在文件开头。控制台要临时关闭反检测才读得到，默认不开。

- **造数和清理**：`data.mjs` 是通用部分（记账、命名、按运行编号清理、兜底清扫、只删前缀开头的）；每类数据怎么造、查、删由项目的 `data/adapter.mjs` 提供（`config.yaml` 的 `data.adapter`）。命令行入口是 `scripts/data.py`；每次造、删记在 `runs/<id>/data.json`。

- **接口假数据**：`mock.mjs` 用 Chrome 的请求拦截（CDP 的 Fetch）把指定接口的返回换成假数据，只测前端时用；规则由 `scripts/mock.py rules` 从用例生成。它和 `evidence.mjs` 共用一个浏览器事件分发（`eventBus`），开着拦截时不要自己调 `page.events()`。

- **回放运行时**：`replay-runtime.mjs` 是回放用的，由 `scripts/replay.py` 调用；它按可见文字找元素、执行、留证据、做确定的检查；等页面稳定（含等请求返回）和取请求用的是 `evidence.mjs` 里同一份代码。


