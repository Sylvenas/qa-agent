# .qa-agent（{name}）

本项目给 qa-agent 用的东西。方法和工具在引擎里（`~/.claude/skills/qa-agent`，说明见它的 `README.md`），这里只放本项目的：

| 路径 | 放什么 | 进 git |
| --- | --- | --- |
| `config.yaml` | 测试环境、登录核对、被测功能（targets）、造数配置、代码仓库；`format` 是格式版本 | 是 |
| `knowledge/` | 规则（`policies/`）、账号和常备数据（`*.local.md`）、从运行里学到的记录（`memory/`） | 是，`*.local.md` 除外 |
| `tests/` | 用例、功能地图和字段地图（`<平台>/<功能>/`）、需求清单（`需求/`）、必测清单（`checklists/`）、假数据（`<功能>/mocks/`） | 是 |
| `replays/` | 定型的录制 | 是 |
| `data/adapter.mjs` | 本项目每类数据怎么造、查、删 | 是 |
| `runs/` | 每次运行的证据和报告 | 否 |

项目特有的说明（特殊页面怎么测、还没整理进知识库的资料）写在这里下面。
