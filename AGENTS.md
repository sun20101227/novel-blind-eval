# 多对话协作规则（所有 Codex / Claude 对话必须遵守）

本仓库同时有多个 AI 对话在开发。为避免版本号冲突，**发版只由总控对话负责**。

## 功能对话可以做的

- 在自己的功能分支上开发、提交、推送，分支名用 `codex/<主题>` 或 `claude/<主题>`。
- 开始工作前和推送前，先 `git fetch origin` 并把 `origin/main` 合并进自己的分支。
- 完成后在 `docs/RELEASE_COORDINATION.md` 的「待合并」表里追加一行，写明分支名、改了什么、测试是否通过。

## 功能对话禁止做的

- 修改 `.novel-blind-eval-release.json` 的 `version`。
- 新增 `docs/releases/server-v*.md`。
- 创建或推送 `server-v*` 标签，或创建 GitHub Release。
- 直接推送到 `main`（`docs/RELEASE_COORDINATION.md` 的追加除外）。
- 删除或移动任何已有标签。

## 总控对话负责

- 把待合并分支合入 `main`，跑全部测试。
- 按 `RELEASE_RULES.md` 计算下一个版本号（以远端最新 `server-v*` 标签为准），更新元数据、写发布说明、打标签、发 Release。
- 在 `docs/RELEASE_COORDINATION.md` 中记录发版结果。

版本号规则见 `RELEASE_RULES.md`。
涉及提交、推送或版本时，先使用 multi-session-release skill。
