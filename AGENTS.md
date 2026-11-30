# 给 agent：怎么装 qa-agent

用户把这个仓库的地址给你、让你装好时，照下面做，做完按最后的格式告诉用户。每一步都在本机执行，不用让用户自己敲命令。

## 装

1. **下载**：`git clone https://github.com/Sylvenas/qa-agent.git ~/Developer/qa-agent`（用户给的地址不一样就用用户给的）。已经有这个目录就 `git -C ~/Developer/qa-agent pull`。用户指定了别的位置就用那里，下面的路径跟着换。
2. **装依赖、挂 skill**：`python3 ~/Developer/qa-agent/scripts/install.py`。看它最后一行 `QA_INSTALL_RESULT`：
   - `fail` 不为空：逐条处理（按提示装、或者问用户），处理完再跑一遍。
   - `warn` 是可以先不管的，比如没装 ego：只有网页测试要用，告诉用户以后要做网页测试时去 https://lite.ego.app/ 下载 ego lite 就行，不要现在逼他装。
3. **少弹确认**：问用户「要不要把 qa-agent 的脚本和 ego-browser 加进 Claude Code 的允许列表？不加的话，跑一次测试会弹很多次确认。」同意就跑 `python3 ~/Developer/qa-agent/scripts/install.py --allow-permissions`（会先备份 `~/.claude/settings.json`）。
4. **自检**：在用户当前的项目目录里跑 `python3 ~/.claude/skills/qa-agent/scripts/doctor.py`。

## 告诉用户（照这个格式，按实际情况删减）

> qa-agent 装好了（版本 x.y.z，在 ~/Developer/qa-agent，已挂成 Claude Code 的 skill）。
> - 可选的没装：ego lite（只有做网页测试才要，到时候去 https://lite.ego.app/ 下载）。
> - 当前项目：已经有测试目录，能直接用 ／ 还没有测试目录，第一次用时我会先帮你建（会问你测试环境的网址）。
> - 还差：测试账号（第一次测之前，我会问你每个角色的测试账号和密码，并请你在 ego 里建好对应的 profile）。
> - 怎么用：在项目里说「用 qa-agent 测一下 <功能>」或「帮我测一下这个需求」。

新挂的 skill 在当前会话里没出现的话，请用户开一个新会话。

## 更新

`git -C ~/Developer/qa-agent pull`，然后跑 `doctor.py`。`CHANGELOG.md` 里写了「要升级项目格式」的，在项目里跑 `python3 ~/.claude/skills/qa-agent/scripts/init.py --upgrade`。

## 之后在项目里第一次用

按 `SKILL.md` 的「第一次在项目里用」：先跑 `doctor.py`，按 ❌ 逐项补齐（建测试目录、登录核对、测试账号、ego），全绿或只剩 ⚠️ 再开始测。
