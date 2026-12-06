# scripts

| 脚本 | 状态 | 做什么 |
| --- | --- | --- |
| `scope.py` | 可用 | 定范围：检查字段地图和需求清单、对账（`check`），画范围图、结果图（`draw`），用法见 `docs/scope.md` |
| `cases.py` | 可用 | 用例写入前检查（`lint`）、功能地图覆盖（`coverage`）、按代码改动挑用例（`scope`），用法见 `docs/tests.md` |
| `knowledge.py` | 可用 | 知识库的选取、按运行结果沉淀、人工确认、过期检测，用法见 `docs/knowledge.md` |
| `replay.py` | 可用 | 按录制回放，结果写进 `runs/<id>/run.json`（`mode: replay`），用法见 `docs/replays.md` |
| `device.py` | 可用 | App 用例用 agent-device 执行时：检查设备（`check`）、用测试账号登录 App（`login`）、开会话（`open`）、每步取证（`begin` / `end`）、关会话（`close`）、存成录制（`promote`），用法见 `executors/agent-device/README.md` |
| `web.py` | 可用 | 网页（含 H5）：AI 执行时开浏览器会话（`open`）、每步执行并取证（`step`）、只执行（`run`）、关会话（`close`）、核对登录态（`auth`）、从步骤脚本生成录制草稿（`promote`）；`replay.py` 用它回放 `.spec.mjs` 录制。用法见 `executors/playwright/README.md` |
| `api.py` | 可用 | 接口用例：`check`（doctor.py 也调）、`run`（按 `.hurl` 在浏览器里按角色发请求、每步留证据）、`promote`（存成录制）、`vars`（能用的变量）；用法见 `executors/http/README.md` |
| `accounts.py` | 可用 | 读测试账号表 `knowledge/accounts.local.md`：`list` 看每个角色的账号、能不能自动登录、用来做什么、限制（不打印密码）；`_secret` 只给登录脚本用 |
| `proxy.py` | 可用 | App 用例的请求代理（mitmproxy）：只代理 `agent_device.proxy.hosts`，留 WebView 请求的证据、换 App 用例的假数据。`device.py open` / `close` 和回放自动起停；手动只用 `status`（在不在跑、Mac 的代理设置）和 `stop`（中途崩了时还原） |
| `report.py` | 可用 | 从 `run.json` 生成给人看的 `runs/<id>/报告.md`；AI 要写进 run.json 的字段见 `docs/report-template.md` |

`cases.py`、`knowledge.py`、`replay.py` 需要 PyYAML（`python3 -m pip install pyyaml`）。

## run.json（草案）

```json
{
  "id": "20261129-01",
  "started": "2026-11-29T20:24:26+08:00",
  "finished": "2026-11-29T20:53:25+08:00",
  "env": "test",
  "deployed": { "web": "d39c30e811" },
  "tests": [
    {
      "id": "t2",
      "file": "tests/web/tax-rates/02-group-lifecycle.yaml",
      "role": "settings-user",
      "verdict": "pass | fail | blocked",
      "failure_class": "bug | test | env | flaky",
      "steps": [
        {
          "id": "s1",
          "do": "…",
          "expect": "…",
          "verdict": "pass",
          "evidence": ["t2-s1.png", "t2-s1.network.json"],
          "knowledge_used": ["web/global/div-as-button.md"],
          "note": "…"
        }
      ]
    }
  ],
  "knowledge": {
    "observations": [
      { "record": "web/global/div-as-button.md", "result": "confirmed", "step": "t2/s1", "note": "列表行点名字才打开", "evidence": "t2-s1.png" }
    ],
    "proposals": [
      {
        "path": "web/admin-tax_rates/open-group.md",
        "kind": "procedure",
        "body": "打开一个 tax group：点列表行里的名字文字。整行是 div，没有按钮身份。",
        "anchors": [{ "repo": "web", "path": "src/pages/tax-rates/" }],
        "supersedes": null,
        "step": "t2/s3",
        "note": "按 role 找不到，改点名字后成功"
      }
    ]
  },
  "cleanup": "删掉了哪些测试数据、改回了哪些设置"
}
```

- `deployed`：测试环境上各仓库的版本，知道就填（比如从 Jenkins 构建记录里查）；不填时 `apply` 用 `config.yaml` 里 `code` 分支的 `origin` 最新版本代替。
- `knowledge_used`：这一步用到了哪些记录，用来追溯。
- `observations`：用到的记录在这次运行里是成立（`confirmed`）还是被推翻（`contradicted`）。没用到的不写；只当线索、没法判断的也不写。
- `proposals`：这次运行学到的新知识。新建的一律是候选；`supersedes` 填被它替换的旧记录。
