# 定范围

测什么不由 AI 自己挑：先把「有什么」「要做什么」客观列出来，画成范围图给人确认，再写用例；测完画结果图，和报告一起交。

| 场景 | 清单从哪来 | 放在 |
| --- | --- | --- |
| 已有功能的回归 | 页面 + 代码：**字段地图** | `tests/<平台>/<功能>/字段地图.yaml` |
| 新需求 | PRD、Jira、Slack、对话：**需求清单**，和代码改动对账；再加上被改到的功能的字段地图 | `tests/需求/<名字>.yaml` |

功能地图（`功能地图.md`）管流程（用户能做的事），字段地图管页面上有什么，需求清单管这次要做什么。用例三边都标：`covers` 指流程，步骤的 `items` 指字段，`req` 指需求条目。

## 一次怎么走

1. 领运行编号：`python3 ~/.claude/skills/qa-agent/scripts/qa.py run-id`。
2. 列清单：回归按下面「字段地图怎么列」，新需求按「需求清单怎么列」。已经有的，对照页面和代码更新。
3. 检查：`python3 ~/.claude/skills/qa-agent/scripts/scope.py check <功能> [--req tests/需求/<名字>.yaml]`，改到没有错误。
4. 画范围图：`scope.py draw <功能> [--req …] --run <id>`，生成 `runs/<id>/范围图.html`，交给用户看。
   - 有蓝色实心的格子（要你判断）：在消息里逐条列出来问，一条一句，等用户答复；答复写回清单（改状态、补条件或原因），再画一次。
   - 没有：说一句「范围图在这，没有要你判断的」，接着写用例，不用等。
5. 写用例：每个蓝色虚线框（要补用例）写进用例，那一步标 `items` / `req`；不打算测的，在清单里写 `skip` 原因，并在交范围图时说明。
6. 执行、核对，按 `SKILL.md`。
7. 收尾：写好 `run.json` 后，跑 `scope.py draw <功能> [--req …] --run <id> --result`，生成 `runs/<id>/结果图.html`；再跑 `report.py`，报告开头会链到两张图。
   结果图按 `run.json` 的 `tests[].steps` 画：`id` 写 `s<第几步>`（用例里从 1 数的第几步），`verdict` 写 `pass` / `fail` / `blocked` / `untested`；没执行到的步骤不写也行，都算没测到。写错的值会提醒。

`check`、`draw` 只看给出的功能：别的功能里用例写错了，不挡这次。

## 字段地图怎么列（回归）

目标是页面上的每一样东西都在图上，要么有用例，要么写了为什么不测。

- **看页面**：用要测的角色只读走一遍（同 `docs/tests.md`「写用例的顺序」第 2 步）：
  - 每个标签页、分区、折叠区都展开；
  - 每个下拉都打开看选项；
  - 每个「Add」「+」「Edit」都点开，看子弹窗里的字段；
  - 列表看列和空状态。
  不保存，离开时点「Cancel」。字段的名字、值用 `web.py step` 留下的页面状态（`*.state.json`）取，截图存成 `look-*.png`。
- **读代码**：读 `config.yaml` 的 `code` 分支上的代码（测试环境部署的那个，和 `docs/tests.md` 定预期一样）。从页面入口组件往下读，记下四样：
  - 表单里的每个字段；
  - 有条件才出现的部分（某个选项、某个权限、某个开关才显示）；
  - 校验（必填、长度、范围、重名）；
  - 默认值。
  代码能找出页面上这次没出现的东西。
- **合并**：每项写 `seen`。
  - `两边`：页面上看到了、代码里也找到了。
  - `页面`：代码里没找到（可能是后端下发的，或者读错了地方），回去再找一遍。
  - `代码`：页面上没看到。写出 `when`（出现条件），按条件造出来再看一遍。造不出来的写 `skip` 原因；条件也看不出来的，会在范围图上标成要你判断。
  - 被用例步骤测到的项，执行时就看到了，不再算要你判断。
  - 这次没法看页面（页面没部署、执行工具用不了）：`looked` 写原因，项都写 `代码`；一直显示的写 `when: 一直显示`，有条件的写条件。
- **粒度**：
  - 一个字段一项。
  - 分区、弹窗、标签页是父项，里面的东西是子项。
  - 下拉的选项只在「选了它会让别的项出现、消失或变值」时才拆成子项，其余写进 `rule` 或 `note`。
  - 按钮只列会改数据或打开新东西的。
- **不测**：写 `skip: 原因`（要第二个 Org、要上传本机文件、要接口失败等）。父项写了 `skip`，子项都算不测。用例测了写了 `skip` 的项，`check` 会提醒：去掉 `skip`，或那一步不标它。
- **父项怎么算**：只是装子项的父项不单独算，图上只画框和名字；被步骤直接引用（比如测打开、关闭弹窗）或本身要你判断时，标题条按卡片的样式画，也算进计数。
- **页面改了**：下次看页面时对照更新。删掉的项从地图删掉，用例里还引用它的，`cases.py lint` 会报出来。

## 需求清单怎么列（新需求）

### 来源

| 来源 | 读什么 | 注意 |
| --- | --- | --- |
| PRD | 开发实际照着做的那一版（Jira 链接的，或用户指定的） | 探索稿、规划稿、竞品分析不算 |
| Jira | 描述、验收标准、评论里的结论 | |
| Slack、会议 | 谁、哪天、在哪条消息里说了什么 | 只读：不回复、不加表情、不发消息 |
| 对话 | 用户这次在对话里说的 | `from` 写 `对话` 加日期 |

- 明确拍了板的（Slack、会议里有人说「就这么定」）可以改掉 PRD 的说法：清单里写最后的说法，`was` 写原来的。
- 只是讨论、没有结论的，进待拍板。
- 读不到的来源（没授权、没链接）告诉用户缺哪个，不要凭印象补。

### 拆条目

- **一条一句能验证的话**：谁、在哪、做什么、看到什么。
- **原话放 `quote`**：保留原文，不翻译、不改写。一段原话里有几个能分开验证的点，就拆几条。
- **数值进预期**：`quote` 里的引号文字、金额、百分比、日期，`cases.py lint --from` 会查它们有没有进 `expect`。

### 状态

| status | 什么时候 | 还要写 |
| --- | --- | --- |
| `要测` | 说得清楚，代码改动里找到了对应的地方；需求里说保持不变的（「仍然…」「不改」）也是要测 | `quote`、`code`（写了 `diff` 时必填；保持不变的写现在实现它的代码，不在改动里也行） |
| `问开发` | 改动里找不到对应代码：没做、在别的分支，还是做在别处 | `ask`：要问开发的一句话 |
| `待拍板` | 来源之间说法不一样，或讨论没有结论 | `conflict`：两边原话和出处 |
| `不可测` | 说不清楚怎样算做到（「更直观」「体验更好」） | `ask`：请 PM 补成具体说法的问题。AI 不自己猜预期 |

### 对账（写了 `diff` 时）

每个改动文件必须二选一：要么写进某条的 `code`，要么写进 `unmatched`。`code` 可以写目录。

- **用户能感知、需求没提的**：`unmatched` 写 `status: 待拍板`，`note` 写改了什么。它所在的功能加进需求清单的 `targets`，按上一节列字段地图，测回归。功能不在 `config.yaml` 的 `targets` 里的，先加进去；加不了的（还没有页面、要别的端）在交范围图时说明。
- **纯重构、样式、测试文件**：写 `status: 不用测`，`note` 写原因。

### 被改到的页面

- 被改到的功能要有字段地图：没有就按上一节列一份，有就对照更新。
- 需求条目用 `fields` 连到地图里的项。
- 和需求连着的项所在的分区、弹窗，里面的其余项也要有用例：已有录制的回放，没有的补写。

### 页面还没部署时

按 PRD 和代码先写用例。后端还没好的，用接口假数据先测前端，做法见 `docs/tests.md`「只测前端：接口用假数据」。

## 格式

例子里的仓库名写的是 `web`，实际写项目 `config.yaml` 的 `code` 里的名字。

### 字段地图

`tests/<平台>/<功能>/字段地图.yaml`：

```yaml
page: Create Product                 # 界面上的名字，图的标题
looked: 20261130-03-xt               # 哪次运行只读看过页面（look- 截图在那次的 run 目录）
roles: [admin]                       # 看页面用的角色
code:                                # 读过的代码，仓库:路径（仓库是 config.yaml 的 code 里的名字）
  - web:src/pages/products/ProductForm.tsx
items:
  - id: basic                        # 小写英文、数字、点、横线；整份地图里唯一，用例按它引用，一经使用不改
    name: Create Product             # 界面原文
    kind: 弹窗                        # 页面 / 标签页 / 分区 / 弹窗 / 字段 / 选项 / 按钮 / 列 / 状态
    seen: 两边                        # 两边 / 页面 / 代码
    items:
      - { id: name, name: Name, kind: 字段, seen: 两边, rule: 必填；最长 255；不能重名 }
      - id: type
        name: Product Type
        kind: 字段
        seen: 两边
        items:
          - { id: type.physical, name: Physical, kind: 选项, seen: 两边, note: 选了才出现 Weight }
  - id: variants
    name: Variants
    kind: 分区
    seen: 两边
    items:
      - { id: variants.add, name: Add Variant, kind: 按钮, seen: 两边 }
  - { id: weight, name: Weight, kind: 字段, seen: 代码, when: Product Type 选了 Physical }
  - { id: media, name: Media, kind: 分区, seen: 两边, skip: 上传要选本机文件，执行工具还不支持 }
```

可选字段：`when`（出现条件）、`rule`（校验、限制、默认值）、`note`、`skip`（不测的原因）。

### 需求清单

`tests/需求/<名字>.yaml`，名字用 Jira 号或需求的短名：

```yaml
key: VR                              # 1–8 位大写字母开头的短名，条目编号是 <key>-01；所有需求清单里不重复
title: Product 支持多个规格（variant）
targets: [product-create]            # 涉及的功能（config.yaml 的 targets）
sources:                             # 读过的来源；条目的 from 以这里的简称开头
  prd: { kind: PRD, ref: <链接或文件>, version: 2026-11-20 定稿 }
  jira: { kind: Jira, ref: WEB-1234 }
  s1: { kind: Slack, ref: <讨论串链接> }
diff: [web=origin/main..origin/feature/variants]   # 可选：代码改动，写法同 cases.py scope --diff
items:
  - id: VR-01
    text: 新建 product 时可以加多个 variant，列表下面显示库存合计
    quote: "Users can add multiple variants; the total stock shows below the list"
    from: prd §3.2
    status: 要测
    code: [web:src/pages/products/Variants.tsx]
    fields: [variants.add]        # 可选：连到字段地图的哪几项；涉及多个功能时写 功能:id
  - id: VR-02
    text: variant 最多 10 个
    quote: "先限制 10 个"
    from: s1 PM 2026-11-22
    was: PRD §3.2 写不设上限        # 拍板改掉了原来的说法时写
    status: 要测
    code: [web:src/pages/products/Variants.tsx]
  - id: VR-03
    text: 编辑体验更直观
    quote: "make editing more intuitive"
    from: prd §1
    status: 不可测
    ask: 「更直观」具体指什么：少几步点击，还是某个区默认展开？
unmatched:                           # 代码改了、需求没提的
  - code: web:src/pages/products/ProductForm.tsx
    note: Description 的长度上限从 1024 改成 500
    status: 待拍板                    # 待拍板 / 不用测
```

### 用例里怎么标

```yaml
steps:
  - do: 在「Variants」点「Add Variant」两次，各填一条，点「Create」
    expect: 列表下面显示「Total stock」…
    basis: [需求]
    items: [variants.add]      # 这一步测了字段地图里的哪几项（本功能的）
    req: [VR-01]               # 这一步验证了哪条需求；basis 要有 需求
```

- 父项（弹窗、分区）可以直接被引用，比如测打开和关闭。
- 一项被不止一步引用没关系；结果图上有一步失败就算失败。

## 范围图和结果图

| 图上 | 范围图 | 结果图 |
| --- | --- | --- |
| 灰卡 + 绿 ✓ | — | 通过 |
| 灰卡 + 灰 ● | 已有用例 | — |
| 蓝色虚线框 ○ | 要补用例 | 没测到（没有用例，或这次没执行到） |
| 蓝色实心 ? | 要你判断：代码里有页面上没看到、问开发、待拍板、不可测、代码改了需求没提 | 待拍板、行为变了、要你判断（还没判断的） |
| 红框 ✕ | — | 失败；已知问题也是红框 |
| 灰色点线框 ◌ | 不测（写了原因） | 不测 |

- 图例只列这张图上出现的状态。
- 需求卡片里要你判断的排在前面；字段地图按页面上的结构排。
- 连着需求的字段，右上角标需求编号。
- 鼠标停在卡片上，显示是哪条用例的哪一步测的。

## 检查（scope.py check）

| 检查 | 拦什么 |
| --- | --- |
| 字段地图写法 | 缺 `id`、`name`、`kind`、`seen`；`id` 重复或含大写、中文；`kind`、`seen` 的取值不对；`skip` 没写原因；`code` 不是 仓库:路径。没写 `looked`、`code` 给提醒 |
| 需求清单写法 | `key`、编号格式；`from` 不以来源简称开头；要测的没有 `quote`；问开发、不可测没写 `ask`；待拍板没写 `conflict`；`fields` 在字段地图里找不到 |
| 对账 | 写了 `diff` 时：改动文件既不在任何条目的 `code` 里，也不在 `unmatched` 里；要测的条目没写 `code` |
| 用例引用 | 步骤的 `items` 不在本功能的字段地图里、`req` 不在任何需求清单里（`cases.py lint` 也查，并要求写了 `req` 的步骤 `basis` 有 需求） |

`check` 还会列出要你判断的和要补用例的，这些不算错误。有错误时 `draw` 不画。
