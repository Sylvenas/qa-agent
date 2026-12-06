# 引擎的回归测试

改了引擎（`scripts/`、`executors/`）之后、交付之前跑一遍：

```bash
python3 tests/run.py            # 全部，约 40 秒；端到端回放和取证要引擎的 Playwright 已装好
python3 tests/run.py --quick    # 不开浏览器的那部分，几秒钟
```

测试只用临时目录和本地站点（`fixtures/site/server.mjs`），不碰任何真实项目和测试环境。

## 测了什么

| 文件 | 测什么 |
| --- | --- |
| `test_promote.py` | `web.py promote`：录制草稿、候选检查（请求、返回值、弹窗、对照查询）、setup 引用、`name()`、会变的值换正则、`return` 改掉、已有 `.spec.mjs` 不覆盖、生成的代码能通过 `node --check` |
| `test_lint.py` | `cases.py lint`：没删的候选标记、注释里的 `expect`、`pending` 的规则、`known_bug` 的 TODO、YAML 引号 |
| `test_report.py` | `report.py` 的回放报告：结论句、计数、「待拍板」一节 |
| `test_replay_logic.py` | `replay.py` 不用浏览器的判定：已知 bug 命中、要不要重跑、录制指纹和定型、用例指纹、会碰哪些数据 |
| `test_e2e_replay.py` | `replay.py` 在本地站点上回放一套录制：pass、fail、miss、pending、resolved?、known-bug、fixed?、expect.soft、少写一步、setup 造数和起始页、清理（界面上建的按 id 删）、清理失败只挡同目录、`--verify` 定型 |
| `js/data.test.mjs` | `data.mjs` 的账本：数字和字符串 id、界面上建的按 id 删、删不掉不记成已删、只删这条用例的、假数据和失败的请求不记 |
| `js/evidence.test.mjs` | 取证：提示条、弹窗、字段名、`role=alert` |

## 已知问题

还没修的问题也写成测试，Python 用 `@unittest.expectedFailure`，JS 用 `known(…)`（`js/known.mjs`）。它们照常跑，单独列出来，不算失败。
`--show-known` 把它们当普通测试跑，看每条为什么失败。修好之后 `run.py` 会报「已知问题好像修好了」，这时去掉标记，它就成了普通的回归测试。

## 真实证据检查

```bash
python3 tests/corpus.py <项目的 .qa-agent>     # 或 python3 tests/run.py --corpus <项目的 .qa-agent>
```

拿项目里以前 AI 执行留下的证据，在临时目录里重新跑 `web.py promote`，查两件事：候选检查放回生成它的那次证据上自己都不过（必定失败的候选），setup 造的 id 在候选里写死了。项目目录只读。详见 `corpus.py` 开头。

## 加测试

- 一个功能一条：先写测试复现，再改代码。还没修的先标成已知问题。
- 本地站点要新页面、新接口，加在 `fixtures/site/server.mjs`；端到端的用例和录制放在 `fixtures/project/`（录制的 `case_hash` 开跑时自动算）。
- 不写真实项目的名字、域名、账号和数据。
