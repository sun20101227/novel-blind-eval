---
name: multi-session-release
description: 在多个 AI 对话并行开发同一仓库时管理发版协作与版本号冲突。开始任何开发任务、准备提交或推送、准备修改 .novel-blind-eval-release.json 或 docs/releases/、准备操作 server-v* 标签或 GitHub Release，或用户提到“发版”“版本号”“打标签”“release”时使用。
---

# 多对话发版协作检查清单

## 先判断角色

- 先读取仓库根目录 `AGENTS.md`、`RELEASE_RULES.md` 和 `docs/RELEASE_COORDINATION.md`。
- 以 `docs/RELEASE_COORDINATION.md` 明确记录的总控对话为准。当前记录的总控是 Claude 的“Codex 版本号混乱问题”会话；只有总控可以发版，其他对话均为功能对话。
- 不要依据聊天标题、分支名称或自己的判断擅自把自己当作总控。

## 功能对话开始和推送前

- 开始任何开发任务前执行 `git fetch origin --tags`，检查工作区状态和当前分支。
- 每次提交前、每次推送前再次执行 `git fetch origin --tags`，并把最新 `origin/main` 合并进自己的分支；处理冲突时保留总控规则和已有用户改动。
- 只能在 `codex/<主题>` 分支上提交和推送，不直接推送 `main`。

## 功能对话禁止事项

- 禁止修改 `.novel-blind-eval-release.json` 的 `version`。
- 禁止新增 `docs/releases/server-v*.md`。
- 禁止创建、推送、删除或移动任何 `server-v*` 标签。
- 禁止创建 GitHub Release。
- 禁止直接推送 `main`。唯一例外是按用户明确授权，只提交 `docs/RELEASE_COORDINATION.md` 中“待合并”表的追加行；不得把功能代码或版本文件带入该例外提交。

## 功能完成时

- 在 `docs/RELEASE_COORDINATION.md` 的“待合并”表追加一行，写明分支名、改动内容、测试结果和提交者。
- 向用户报告分支名、改了什么、测试是否通过，以及是否误改版本号。
- 没有明确发布授权时，只提交并推送功能分支，不创建标签或 Release。

## 发现版本改动时

- 如果自己之前已经修改版本号但尚未推送：撤回 `.novel-blind-eval-release.json` 的版本改动，删除自己新增的 `docs/releases/server-v*.md`，撤销本地标签操作，只保留功能代码。
- 如果版本改动或标签已经推送：不要自行重写、删除或移动远端历史；立即告知用户，由总控处理。
- 提交前用 `git diff -- .novel-blind-eval-release.json docs/releases` 和 `git status --short` 检查，确认没有越权版本变更。

## 总控发版流程

总控发版必须按 `RELEASE_RULES.md` 执行：

- 执行 `git fetch origin --tags`，从远端所有 `server-v*` 标签中按数字比较，取数字最大的标签作为当前版本；不以最近创建的标签为准。
- `server-v2.5.003` 是误编号，忽略它；今后一律使用不补零的版本号。
- 补丁优先递增：`2.6.1 → 2.6.2 → … → 2.6.99 → 2.7.0`。实际起始版本和下一版本必须从远端标签及协调板读取，skill 不预设当前版本。
- 更新版本元数据、发布说明、标签和 GitHub Release 时，四处版本号必须完全一致。
- 发版前跑完 Python 测试和页面测试。
- 发版后在 `docs/RELEASE_COORDINATION.md` 的“发版记录”表登记版本、提交、包含分支和日期。

## 规则冲突

规则冲突时，以仓库根目录的 `AGENTS.md`、`RELEASE_RULES.md` 和 `docs/RELEASE_COORDINATION.md` 为准；skill 只提供执行顺序和检查清单，不覆盖仓库文件中的最新规定。
