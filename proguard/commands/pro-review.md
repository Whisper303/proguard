---
description: Ask ProGuard's budgeted read-only advisor to review the current changes.
---

用 `proguard:advisor` 审查当前改动。按下面做，不要一次性贴整段对话：

1. 用 3-5 句话概括任务目标和改了什么。
2. 收集相关 diff/hunk；如果项目不是 git 仓库，就引用改动文件里改动前后的关键片段和行号。
3. 如果是 UI/布局任务，附上 `%TEMP%\claude-shots\` 下最终截图的绝对路径（只附最关键的 1 张）。
4. 调用子代理 `proguard:advisor`，要求 ≤5 条按 P0/P1/P2 排序的发现，带证据和具体修法。
5. 修完 P0/P1 后重新跑实际验证，并报告：是否用了顾问、发现了什么、最终验证结果。

注意：这是手动触发；每会话的自动 pro 额度仍然生效，额度不足时代理会降级为 flash，不要反复重试。
