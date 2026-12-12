# Track 4 Spec：极简四阶段渐进式工作台重构与万行组件拆解

所属总纲：[00-master-architecture-and-roadmap.md](00-master-architecture-and-roadmap.md)  
建议执行角色：**前端架构与工程软件交互设计 Codex**  
执行波次：**Wave 2（消费 Track 1/2/3 收敛后的精简 API）**

---

## 1. 现状痛点与产品重构目标

从真实系统工程师视角与前端代码审计来看，当前前端存在两大核心顽疾：

1. **界面心智割裂且暴露内部过渡态**：左侧 6 个一级菜单把本应在同一棵原文树上连续完成的 `需求提取`、`需求分析`、`AI 辅助阅读` 拆得七零八落；页面上同时残留着旧 `RequirementSet`、插件外部会话切换器、`organize/review` 模式等开发者概念；未选文档时后台每 5 秒死循环请求 `/api/projects//sor-documents//...` 刷出 `404`。
2. **万行巨石组件导致难以维护**：`RequirementTreePanel.tsx` 单文件 **9,892 行**、`NativeStructureReferenceDock.tsx` **5,804 行**、`RequirementMatrixWorkbench.tsx` **5,402 行**、`index.css` **19,644 行**；`WorkspacePage.tsx` 用 **28 个手写 `useRef` 世代计数器**硬扛竞态。

**本 Track 目标**：
一步到位落地用户早已明确的 **「极简渐进式工作台」**，砍掉全部旧 `RequirementSet` 分支，引入 `@tanstack/react-query` 统一管理服务端状态，并将任何单个 `.tsx` / `.css` 文件严格拆解控制在 **`< 600` 行**以内。

---

## 2. 文件所有权边界（File Ownership）

### 允许创建/修改范围（Allowlist）

- `package.json`（引入 `@tanstack/react-query`）
- `apps/web/`
- `packages/workbench-ui/src/` 下除 `features/settings/` 以外的全部目录（重点重构 `workspace/`、`projects/`、`extraction/`、`reading/`、`exports/`、`shared/api/`、`styles/`；移除仅服务旧 `RequirementSet` 的死组件）

### 严禁修改范围（Do-Not-Touch）

- `packages/engine/`、`apps/server/`（若发现缺失字段，通过契约文档与 Track 3 对齐，不在前端硬拼正则猜业务数据）
- `packages/workbench-ui/src/features/settings/SettingsPanel.tsx`（由 Track 2 负责实现四平台模型配置面板，本 Track 仅负责在顶栏“设置”弹窗中挂载它并确保无重复 Dialog 标题）

---

## 3. 全新产品信息架构与交互规范

### 3.1 全局导航：从“6 栏跳转”收敛为“两级直达”

废除原先让人迷失的 6 栏全局侧导与面向开发者的 `/home` 宣传页（访问 `/` 直接进入工作区）：

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ [Logo] ReqPilotX   /  项目下拉切换：[XX客户电驱SOR项目 ▾]  文档：[SOR_v2.pdf ▾] │
│                                                  [模型状态绿点 · 设置] [主题] │
└──────────────────────────────────────────────────────────────────────────────┘
```

整个应用只有 **2 个顶层场景**：

1. **场景 A：项目与资料库（未选定具体 SOR 文档，或点击“返回项目资料库”时展示）**
   - 合并原 `项目管理` + `领域知识库`！
   - 左侧紧凑项目列表（新建/选择项目）；主区上下或左右双栏清晰呈现项目的**仅有两个文件入口**：
     - **客户需求文档（SOR）**：上传队列（保留字节进度与取消）、文档台账列表（直接显示每份文档当前的阶段进度徽章，点击某份文档即刻进入场景 B 工作台；若尚未处理，列表行直接提供主按钮 **`一键提取与分析`**）。
     - **项目内部依据（Knowledge）**：在同页 Tab 或副栏直接上传管理产品规范、试验报告等内部依据文件，明确展示哪些文件将参与本项目的合规分析，无需再跳去单独的“领域知识库”一级页面。

2. **场景 B：单文档四阶段渐进工作台（选定任意客户 SOR 文档后的唯一主舞台）**
   - 顶部紧凑单行控制栏（高度 `≤ 52px`）：
     - 左侧：**四阶段渐进导航轨**（既是进度指示器，也是视图切换器，每个阶段显示真实数量与状态徽章）：
       `① 文档结构 (38节)` ──▶ `② 原文条目 (124 SRC)` ──▶ `③ 需求清单 (86 REQ)` ──▶ `④ AI 分析与响应 (12/92)`
     - 中间：单行实时进度/状态说明（处理中显示当前批次进度与 **`停止`** 按钮；未开始显示主按钮 **`开始智能提取`**；中断显示 **`继续处理`**；绝不阻塞用户查阅已生成的阶段成果）。
     - 右侧三个高价值开关按钮：
       - **`原件对照`**（按需展开/收起右侧同步定位 PDF 阅读器，记住用户分栏宽度）；
       - **`AI 阅读 / 协作`**（按需滑出右侧抽屉，内含两个轻量 Tab：`问文档 AI` 与 `提交修订反馈`）；
       - **`版本与导出`**（下拉或滑出面板：切换历史工作版 `v1/v2/v3`、一键下载同版本 **Compliance Matrix Excel**）。

---

### 3.2 四阶段视图精确职责（共享同一棵原文层级树，零数据分叉）

桌面主体固定为 **左侧：原文递归层级树** + **中间：当前阶段主视图** + **右侧（按需展开）：原 PDF 精确定位器 或 AI 阅读/协作抽屉**：

| 阶段视图 | 默认展示内容与核心列 | 工程师在此阶段的核心动作 |
| --- | --- | --- |
| **① 文档结构** | 展示主文档与独立附件、章节/子章节缩进层级、客户原编号、原文标题、来源页码范围，以及置顶温和提示条（如 `发现 1 处原件跳号 2.6 → 2.10 · 点击两端定位回查`） | 10 秒扫视全书骨架是否漏章、错挂附件、误吞目录；点击任意节点右侧 PDF 跳到对应页框标 |
| **② 原文条目** | 同一层级下的全量有序原文台账（含需求与保留的非需求/文控块）。列：`客户原编号`、`系统号(SRC)`、`完整原文 / 结构化原表 / 内嵌图`、`判定(需求/非需求角色)` | 核对条目切分边界与混合归属（如引导段+BOM表是否完整保留在一起）；对切错的条目一键点“提修改意见”局部重修 |
| **③ 需求清单** | 自动过滤出判为“需求”的子集（保留章节路径上下文与显式派生子项 `REQ-xxxx-Snn`）。列：`原编号`、`REQ号`、`需求正文/表分支`、`需求类别(系统·功能/质量/约束、项目、过程)`、`重点提示(参数/试验)` | 集中审阅需求分类与 `KEEP/SPLIT` 拆分粒度；支持按类别/主题/关键词秒级组合筛选 |
| **④ AI 分析与响应** | 面向最终报价澄清交付的在线 Compliance Matrix！列：`原编号/REQ`、`分析单元内容`、`AI 建议与冻结内部证据引用`、**`工程师正式响应（符合 / 部分符合 / 偏离 / 待澄清 + 说明）`** | 逐条或批量录入/确认工程师响应（人工决定置顶优先，明确区分 `AI 建议` 与 `人工确认`）；完成后右上角一键导出同版 Excel |

**关键交互不变量**：

- 在 ①②③④ 任意阶段之间切换，**100% 保留当前选中的章节/条目焦点、左树展开状态、PDF 页码以及未提交的本机反馈/响应草稿**。
- 选中任何表格或表格子条目时，中间详情严格渲染真实结构化表格（继承表头、合并单元格、单元格内嵌图），严禁回退为 Markdown 管道文本。
- 右侧抽屉切到 `问文档 AI` 时，直接复用现有的单文档阅读问答与 PDF 划词提问能力（引用点击即跳右侧原 PDF 高亮），且明确标识“阅读对话仅供理解，不会自动改写正式需求台账”。

---

### 3.3 前端工程重构硬性要求（彻底告别巨石与死循环）

1. **引入 `@tanstack/react-query` 替代手写轮询与 28 个防竞态 `useRef`**：
   - 所有依赖 `projectId` 或 `documentId` 的 Query 必须声明 `enabled: Boolean(projectId && documentId)`——**从根源上消灭未选项目/文档时的 `/api/projects//sor-documents//...` 5 秒 404 轮询 Bug**！
   - 轮询仅挂载在统一的 `useWorkbenchSummaryQuery` 上：`refetchInterval: (query) => isTaskRunning(query.state.data) ? 2500 : false`；任务静止时后台零轮询请求！当检测到 `active_revision` 变化时，精准 `invalidateQueries` 刷新台账数据（若用户正在阅读旧版本则弹出温和提示条“新成果已就绪，点击切换查看”，不强行打断当前输入焦点）。
2. **删除全部遗留前端代码（预计核减 > 35,000 行 TS/TSX + CSS）**：
   - 删除 `RequirementTreePanel.tsx`（9,892 行）中所有服务于旧 `RequirementSet`、`ParseDiagnosisLens` 旧流水线门禁、`BoundaryCalibrationWorkbench`、`AtomizationScopeInspector`、`PluginWorkbench` 外部插件会话选择器、`CandidateReviewWorkspace` 的代码分支；
   - 删除旧独立 `RequirementMatrixWorkbench.tsx`（5,402 行）与旧 `ExportsPanel` 的 `RequirementSet` 分支，将在线工程师响应编辑能力干净整合进第 ④ 阶段视图。
3. **模块化文件大小红线（Single-File Cap）**：
   - 新工作台拆分为职责单一的目录结构 `packages/workbench-ui/src/features/document-workbench/`：
     - `DocumentWorkbenchPage.tsx`（顶层壳与分栏布局，`< 350` 行）
     - `StageHeaderBar.tsx`（四阶段进度轨、任务启停、导出与抽屉开关，`< 300` 行）
     - `SourceHierarchyTree.tsx`（左侧递归原文树、章节真实子树计数与编号发现定位，`< 500` 行）
     - `stages/StructureStageView.tsx`、`SourceItemsStageView.tsx`、`RequirementsStageView.tsx`、`AnalysisMatrixStageView.tsx`（各 `< 550` 行）
     - `inspector/SourceItemDetailPane.tsx`（完整原文、结构化表格放大、派生依据、工程师响应表单，`< 600` 行）
     - `drawers/CompanionDrawer.tsx`（集成 `ReadingChatTab` 与 `RevisionFeedbackTab`，`< 500` 行）
   - 将 `styles/index.css`（19,644 行）清理掉已删组件的孤儿样式后，按组件拆分为共用的 `tokens.css` + 各功能域独立 CSS 文件，单 CSS 文件不超过 `800` 行。

---

## 4. 可机验完成判据（Completion Criteria）

1. **零控制台报错与零空轮询**：
   - 启动前端打开空库首页 → 切换项目页 → 打开设置 → 上传 PDF → 切换 ①②③④ 四个阶段 → 打开 AI 阅读与协作抽屉 → 窄屏（`1024px`）与宽屏（`1440px+`）切换：浏览器 Console **`error` 与 React `warning` 数量均为 `0`**，Network 面板无任何 `//` 空参数请求，无任务运行时静止 15 秒内后台轮询请求数为 **`0`**。
2. **代码健康度硬指标**：
   - `npm run typecheck`、`npm test`、`npm run build` 全部 `0` 错误通过；
   - `packages/workbench-ui/src/` 下**不存在任何超过 `800` 行的 `.ts/.tsx` 文件**（原先的 9,892 行与 5,804 行巨石彻底清零）。
3. **端到端交互闭环**：
   - 实测同一条目在 ①文档结构 → ②原文条目 → ③需求清单 → ④AI分析与响应 之间切换，选中焦点、客户原编号、`SRC/REQ` 身份、原 PDF 页码框标与未发送草稿 100% 保持一致；录入一条工程师响应后导出的 Excel 包含该条精确响应。
