# Issue tracker: GitHub

工程问题与规格工单保存在 LiuChang0225/ReqPilotX 的 GitHub Issues，
通过 `gh` CLI 操作。在仓库内执行，仓库身份由 Git remote 解析。

## 常用操作

- 创建：`gh issue create --title "<title>" --body-file <body-file>`
- 读取：`gh issue view <number> --json number,title,body,labels,comments`
- 列出：`gh issue list --state open --json number,title,labels`
- 更新正文：`gh issue edit <number> --body-file <body-file>`
- 评论：`gh issue comment <number> --body-file <body-file>`
- 添加标签：`gh issue edit <number> --add-label "<label>"`
- 移除标签：`gh issue edit <number> --remove-label "<label>"`
- 关闭：`gh issue close <number>`

多行正文先保存为 UTF-8 临时文件，使用 `--body-file` 传入，
操作完成后清理临时文件。

技能要求“发布到问题追踪器”时，创建 GitHub issue；
要求“获取相关工单”时，读取对应 issue。

## Pull requests as a triage surface

**PRs as a request surface: no.**

## 与项目记录的关系

`docs/issues/` 继续按其 README 保存可选的长期问题知识。
需要工单流转时使用 GitHub Issues，并按需引用本地记录。

当前任务可直接解决的问题无需先建工单。
实施顺序继续遵循根目录 AGENTS.md 指定的开发计划。
