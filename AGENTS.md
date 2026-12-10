# ReqPilotX Agent Guide

## 项目身份

- 本仓库只属于 **ReqPilotX**。
- 以当前 Git 仓库根为工作目录；独立同步候选仍属于本项目，不依赖某台机器的绝对路径。
- GitHub 仓库是 `https://github.com/LiuChang0225/ReqPilotX.git`。
- `ReqPilotX`、`ReqPilotNext`、`ReqPilot` 是三个不同项目。除非用户明确要求跨项目操作，否则不要读取、复制或修改另外两个项目的代码、规则、技能、文档、数据或历史工件。

## 开发约定

- 原生文档 Agent 使用 LangGraph，可配置 OpenCode Go 或 Azure。应用与可移植插件共用业务核心。当前实施范围以 `docs/需求提取/开发计划.md` 为准。
- 文档组织、原文条目及派生/引用关系以 `docs/需求提取/文档结构与原文条目模型V1.md` 为当前产品定义；提取、UI和导出共用，不把阅读标签作为第二套业务模型。
- 已有反馈与粒度原则直接用于 Agent 自查、局部修订和回归；不把逐条人工确认或全文完美当成闭环开发前置。真实案例、技能沉淀与应用接入持续交叠。
- 工作过程记录实际行动、证据、失败、反馈、工件和下一步；不补造轨迹，不记录隐藏思维链。
- 直接围绕用户目标开发；不要求先创建 track、工作包、worktree、writer claim、checkpoint 或控制塔记录。
- 开始修改前查看 Git 状态，保留用户已有改动，不覆盖无关工作。
- 代码和测试定义实际运行行为。代码改变时，在同一轮更新直接受影响的产品说明、架构说明、接口说明、部署说明或验证说明；不要为了形式批量改动无关文档。
- 测试范围与风险相称：优先跑聚焦测试，高风险或跨模块变更再扩大回归范围。说明未能执行的验证，不伪造通过结果。
- 运行数据、构建产物、客户文档、密钥和本地环境文件不得提交。发现凭据时停止扩散并明确提示。
- 完成用户要求的变更后，清理临时文件并让工作区保持可解释；用户要求“仓库干净”时，以一个连贯的本地提交收口。未经用户明确要求不要推送到远端。

## 文档与辅助数据

- [README.md](README.md) 是项目入口；[docs/项目.md](docs/项目.md) 描述当前产品状态；[docs/开发执行清单.md](docs/开发执行清单.md) 记录可选的下一步；[docs/active-context.md](docs/active-context.md) 只保存当前接续信息。
- `prototype/eval/progress/program_registry.json` 仅是进度看板的兼容数据，不决定开发顺序，不约束 Agent 行为，也不是开工前置条件。
- 当前业务技能与第三方能力的维护源在 `agent-assets/`；`.agents/skills`、`plugins/reqpilot/skills` 及 vendor 宿主路径是受校验的发现/发行投影。`agent-kit/` 是有独立版本锁和现役消费者的兼容能力组，不随当前技能自动改写。
- `docs/issues/` 用于可选的长期问题记录；发现问题可以直接修复，不必先登记。
- `docs/参考资料索引.md` 区分保留的访谈/案例与历史执行资料；归档文本不拥有当前开发顺序或运行状态。
- CodeGraph 可用于符号、调用链和影响范围查询；普通文本、配置值和历史路径仍可使用文本搜索。工具选择不构成开发门禁。

## Agent skills

### Issue tracker

创建、读取或更新工程问题时，使用 GitHub Issues；
先读 `docs/agents/issue-tracker.md`。

### Domain docs

采用 single-context。探索业务代码或讨论领域术语、架构决策前，
先读 `docs/agents/domain.md`。
