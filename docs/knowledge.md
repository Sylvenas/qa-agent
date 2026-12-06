# QA 知识库

QA agent 测试时用的知识：规则、测试账号、常备测试数据、从运行里学到的记录。
参考 agent-qa 的 memidex 思路自己实现：知识是仓库里能审阅的文件；每条记录带一份验证记录，状态由验证记录推出来；
跑一次测试就验证或推翻一次用到的知识，界面变了，旧的操作步骤会被推翻、被新的替换，用例因此能跟上界面变化。
业务规则（计价、状态机这类）仍在 `cookbook/`，这里只放「测试时怎么做」的知识。

## 目录

| 路径 | 放什么 | 谁写 |
| --- | --- | --- |
| `policies/` | 测试规则，每次运行全部带上；和用例冲突时以规则为准 | 人写 |
| `accounts.local.md` | 角色 → 账号（含测试环境的密码）→ 用来做什么 → Org → 权限；网页、App、接口共用。不进 git；AI 用 `accounts.py list` 看，不直接读。模板 `accounts.example.md` | 人写，AI 回填「最近核对」 |
| `data.local.md` | 常备测试数据：AI 造不了、又常用的数据。模板 `data.example.md` | 人写，AI 回填「最近核对」 |
| `memory/<平台>/<范围>/<名字>.md` | 从运行里学到的记录，一条一个文件 | 只通过 `scripts/knowledge.py` 改 |

`<平台>` 是 `web`、`app`、`api`；`<范围>` 是 `global`（整个平台通用），或页面路径去掉开头的 `/`、`/` 换成 `-`（`/admin/tax_rates` → `admin-tax_rates`）。

## 记录格式

```markdown
---
kind: caution                 # fact | procedure | caution | unknown
status: candidate             # 缓存，由验证记录推出来，不要手改
anchors:                      # 这条知识依赖的代码，过期检测用；通用经验可以留空
- repo: web
  path: src/pages/tax-rates/
confirmed: 1                  # 缓存：验证记录里 confirmed 的条数
contradicted: 0               # 缓存：验证记录里 contradicted 的条数
source: run 20261129-01 步骤 t2/s1
updated: 2026-11-29
superseded_by: null           # 被替换时指向新记录
---
一两句话写事实，再写测试时怎么用。

## 验证记录

- 2026-11-29 · confirmed · run=20261129-01 · code=web@d39c30e811 · 步骤 t2/s1 列表行点名字才打开 · 证据 runs/20261129-01/t2-s1.png
```

- `fact`：页面或环境确实如此的事。`procedure`：完成一件事的步骤。`caution`：踩过的坑和避法。`unknown`：还没查清的问题，写清去哪查。
- 验证记录一行一条，只追加、不改旧行。结果有：`proposed`（新建）、`confirmed`（运行中验证成立）、`contradicted`（运行中被推翻）、`approved` / `rejected`（人工确认 / 否决）、`rechecked`（待复核后重读代码仍成立）、`superseded`（被新记录替换）。
- `code=` 是当时测试环境上代码的版本，过期检测以它为基准。

## 状态怎么来

状态只由验证记录推出来，按顺序判断：

1. 有 `superseded` → **superseded**。
2. 最后一次人工结论是 `rejected` → **deprecated**。
3. 最后一次 `confirmed` / `approved` 之后又被推翻 2 次（从没验证过就从头数）→ **deprecated**。
4. `unknown` 永远是 **candidate**：查清后写成 `fact`，用新记录替换它。
5. 最后一次人工结论是 `approved` → **active**。
6. `confirmed` 满 2 次 → **active**。
7. 其余 → **candidate**。

读的时候另外标两种「待复核」：

- 最后一次验证之后被推翻过 1 次：再验证一次或 `approve` 才消除。
- `anchors` 里的代码在 `code=` 那个版本之后改过（分支见 `config.yaml` 的 `code`）：重读代码仍成立就 `recheck`，或者再验证一次。

其他约定：

- 同一次运行里，同一条记录的同一种结果只记一次（几步的说明合并成一行）；同一个 `run.json` 重复 `apply` 不会重复计数。
- 已作废、已替换的记录不再接受验证。作废的要恢复就 `approve`；界面变了就写新记录替换它。

## 怎么用（`python3 ~/.claude/skills/qa-agent/scripts/knowledge.py`）

| 时机 | 命令 | 做什么 |
| --- | --- | --- |
| 运行前 | `select --platform web --page /admin/tax_rates [--fetch]` | 输出要带上的规则和记录：已生效的、候选的、待复核的 |
| 运行后 | `apply runs/<id>/run.json [--dry-run]` | 按运行记录追加验证或推翻、新建候选、替换旧记录，重算状态，列出变化 |
| 人工确认 | `approve <记录> [--note]` / `reject <记录> --note` | 追加人工结论 |
| 待复核时 | `recheck <记录> --note` | 重读代码后仍成立：更新过期检测的基准版本，不算验证 |
| 维护 | `status [--stale]`、`lint`、`refresh` | 看全部记录；检查格式和一致性；按验证记录重算 |

`<记录>` 写 `memory/` 下的相对路径，如 `web/global/div-as-button.md`。运行记录里怎么写知识的验证和新发现，见 `scripts/README.md`。

## 读和写的规矩

- 已生效的可以当依据；候选和待复核的只当线索，用到时要在运行记录里写验证或推翻。
- 不手改记录：正文要改就新建一条、用 `supersedes` 替换旧的；状态和计数只由脚本写。
- 记录里只写测试时有用的事。读代码就能马上知道的不写；某次运行的界面现状不写。
- 知识的变化一律交给用户审：`apply` 打印的变化清单，加上 `git diff .qa-agent/knowledge`。
