# Track 1 Spec：历史兼容层清退、单 SQLite 收敛与文档归档

所属总纲：[00-master-architecture-and-roadmap.md](00-master-architecture-and-roadmap.md)  
建议执行角色：**架构清理与存储工程 Codex**  
执行波次：**Wave 1（最优先合入，为后续 Track 扫清上下文噪音）**

---

## 1. 目标与衡量指标

在不破坏**现行唯一主干**（项目与文件上传 → `SourceIR/TableIR` 捕获 → `DocumentMap` → `SourceItem` 台账 → `Snn` 拆分 → 评估/人工响应 → 同版 Excel 导出 + 单文档 AI 阅读）的前提下，一次性拔除过去数月积累的第 1～4 代遗留管线、双数据库方言、冻结宿主壳与过期过程文档。

**硬性减重目标：**

- 非测试生产代码行数减少 **≥ 45%**（从 ~57.4 万行降至 ~28 万行以内）；
- FastAPI 注册的 OpenAPI 路径数从 **197 个降至 ≤ 55 个**；
- 数据库层仅保留 **SQLite（WAL 模式）** 单一方言，删除全部 PostgreSQL 专用适配与跨库迁移器；
- `docs/` 活跃区 Markdown 文件从 **180 个收敛至 ≤ 12 个权威活文档**，其余全部归入 `docs/archive/`。

---

## 2. 文件所有权边界（File Ownership）

### 允许修改/删除/归档范围（Allowlist）

- `apps/server/src/reqpilotx_server/db.py`、`infrastructure/`、`adapters/persistence/`、`migrations/`
- `apps/server/src/reqpilotx_server/api/routers/`（下线废弃路由模块）
- `apps/server/src/reqpilotx_server/application/extraction/`、`application/cutover/`、`services/`（删除第 1～4 代废弃模块）
- `apps/server/src/reqpilotx_server/application/agent_workflow/` 中带 `d1_`、`d2_`、`d3_` 前缀的旧 Agent-Kit 阶段器（核对无主干引用后移除）
- `agent-kit/`、`experiments/`、`integrations/openkb/`、`apps/desktop/`、`prototype/` 下废弃脚本与兼容转发壳
- `docs/`、`README.md`、`AGENTS.md`、`prototype/README.md`

### 严禁修改范围（Do-Not-Touch）

- `packages/engine/src/reqpilotx/adapters/documents/`（PDF/DOCX/XLSX 核心解析器，仅移除可选 XLSB 边缘分支）
- `packages/engine/src/reqpilotx/services/exporter.py` 与 `table_assets.py`（核心 Excel 与原表导出能力）
- `packages/engine/src/reqpilotx/application/agent_workflow/`（`SourceItem` 核心模型与编译器，归 Track 3）
- `packages/workbench-ui/src/features/settings/`（归 Track 2）
- `packages/workbench-ui/src/features/reading/`（有效单文档阅读器，归 Track 4 做抽屉化集成）

---

## 3. 具体实施步骤

### Step 1：建立安全回退快照

1. 若当前目录为 Git 仓库，先记录当前状态并创建归档标签或分支（如 `archive/pre-v3-pruning`）；若当前工作区为无 `.git` 的快照目录，先生成一份删除清单回执保存在 `docs/archive/2026-12-11-pruned-manifest.json`（记录被移除路径与行数），确保任何被删模块均可溯源。

### Step 2：下线后端第 1～4 代废弃提取管线与路由

核对调用图后，从 `apps/server` 与路由注册表 `apps/server/src/reqpilotx_server/api/routers/__init__.py` 中彻底下线并删除以下历史层：

1. **第 1 代规则/旧 Copilot 提取与旧评估**：
   - `apps/server/src/reqpilotx_server/services/ai_copilot.py`（8,402 行）
   - `apps/server/src/reqpilotx_server/services/extraction_preview.py`（6,017 行）
   - `apps/server/src/reqpilotx_server/services/extractor.py`（5,441 行）
   - `apps/server/src/reqpilotx_server/services/extraction_shadow_runs.py`、`llm_extraction_job_checkpoint.py`、`llm_extraction_result_cache.py`、`preview_cache.py`
2. **第 2 代 Shadow Silver 离线评测混入生产层的模块**：
   - `apps/server/src/reqpilotx_server/application/extraction/evaluate_pdf_shadow_silver.py`（5,890 行）
   - `apps/server/src/reqpilotx_server/application/extraction/build_shadow_preview.py`（3,826 行）
   - `apps/server/src/reqpilotx_server/application/extraction/build_llm_shadow_preview.py`（3,067 行）
   - `apps/server/src/reqpilotx_server/application/extraction/evaluate_llm_requirement_silver.py`（2,059 行）
   - `apps/server/src/reqpilotx_server/application/extraction/llm_semantics.py`、`llm_provision_batch.py`
3. **第 3 代旧 `RequirementSet` / `RequirementTree` / 旧原子化作用域写路径**：
   - 下线 `routers/extraction.py`、`routers/review.py`、`routers/assessment.py`、`routers/matrix.py`、`routers/openkb_evidence.py` 中仅服务于旧 `RequirementSet` 的路由；
   - 保留主干必须的路由：`projects.py`、`ingestion.py`、`knowledge.py`、`source_capture.py`、`source_item_delivery.py`、`source_item_stream.py`、`source_item_images.py`、`reading.py`、`runtime.py`、`export.py`（仅保留同版 `SourceItem` 工作版/交付版导出）。
   - 注意：若 `SourceItem` 主干工具函数（如原编号投影或表格预览辅助函数）曾从旧模块 import 单个纯函数，**先将该纯函数内聚迁入 `packages/engine/src/reqpilotx/` 对应领域模块**，再整文件删除旧巨石模块，严禁留半死不活的 6,000 行旧文件只为提供 1 个 30 行的 helper。
4. **第 4 代 `Agent-Kit D0–D6` 兼容包与多版本 `d2_*` 阶段器**：
   - 删除根目录 `agent-kit/`（0.16.0 冻结兼容包）及相关 `d1_evidence_mcp.py`、`d2_logical_structure.py`、`d2_logical_structure_v2.py`、`d2_decision_candidate.py`、`d2_decision_candidate_v3.py`、`d2_table_regions.py`、`d3_region_stage_input.py`。
   - 从 `runtime_settings.py` 移除 `structured_agent_kit_root` 与 `NativeCapabilityMode.REGISTERED_RELEASE` 强制外部 wheel 包门禁——本地服务在单仓运行时直接读取仓内 `agent-assets/current/` 与进程内 `reqpilotx` 引擎。

### Step 3：冻结/剥离非首发宿主与兼容空壳

1. **清理 `prototype/` 历史沉积**：
   - 删除 `prototype/app/` 下 447 个 `sys.modules` 兼容转发文件；将仍需保留的核心测试（`SourceIR`、`DocumentMap`、`SourceItem` 基线、混合归属、Excel 导出、SQLite 队列、Reading）更新为直接 `import reqpilotx` / `import reqpilotx_server`，删除仅测试已废弃第 1～4 代管线的旧单测文件；
   - 删除 `prototype/scripts/extraction_case_runner.py`（18,428 行）等一次性历史跑批脚本、`prototype/eval/`（统一用根目录 `evals/`）、`prototype/target_review/`、`prototype/type_review/`、`prototype/spikes/`、`prototype/frontend/` 转发壳；
   - 移除 `XLSB`（强绑定 macOS `/opt/homebrew/bin/soffice` + `sandbox-exec`）转换适配器与阿里云 OSS/SAE/RDS 专用部署分支。
2. **冻结外部宿主目录**：
   - 将 `integrations/openkb/`、`experiments/` 移出活跃构建；`integrations/pair/`、`apps/desktop/`、`plugins/reqpilot/` 标注为 `FROZEN (Post-Web-Trial)` 或移入 `archive-hosts/`，确保 `npm test` 与 `scripts/test_python.py` 默认主门禁不再为其阻塞。

### Step 4：数据库收敛为单一 SQLite（WAL 模式）

1. **移除 PostgreSQL 双栈**：
   - 删除 `apps/server/src/reqpilotx_server/infrastructure/postgres.py`、`postgres_compat.py`、`adapters/persistence/postgres_jobs.py`、`application/cutover/sqlite_to_postgres.py`（3,116 行）及 38 个 PostgreSQL 专用 `.sql` 迁移文件。
2. **收敛 `db.py` 与 SQLite 初始化**：
   - 在 `SQLiteDatabase` 连接创建处统一执行：
     - `PRAGMA journal_mode = WAL;`
     - `PRAGMA synchronous = NORMAL;`
     - `PRAGMA foreign_keys = ON;`
     - `PRAGMA busy_timeout = 5000;`
   - 清理 `apps/server/src/reqpilotx_server/db.py`（原 8,406 行）中所有旧 `RequirementSet` 租约锁（`RequirementSetMutationBlocked`、`HISTORICAL_PUBLICATION_RECOVERY_CONFIRMATION` 等）与 PG 占位符转换代码，只保留服务于项目、文档、知识文件、后台任务队列（`sqlite_jobs.py`）、`SourceItem` 账本/版本/反馈/响应与 AI 阅读会话的简洁仓储函数，目标将 `db.py` 压缩至 **< 1,500 行**。
3. **修复后台 Worker 槽位僵尸心跳问题**：
   - 在 Worker 启动与 `/api/runtime/workers` 查询时，自动清理或合并同一 `slot + claim_profile` 下已过期的旧进程僵尸记录，根治前端设置页同时出现两个 `1:general` 槽位导致 React Key 冲突的问题。

### Step 5：文档大扫除（消除 Codex 上下文污染）

1. 将 `docs/需求提取/` 下所有带日期的过程审计、复测记录、旧阶段讨论（约 115+ 篇）以及 `docs/仓库同步检查20260919.md`、`docs/基线清理记录.md`、`docs/next-agent-handoff-prompt.md` 等统一迁入 `docs/archive/2026-pre-v3/`。
2. **活跃文档区只保留以下权威入口**并同步更新其路径描述：
   - 根目录：[README.md](../../README.md)、[AGENTS.md](../../AGENTS.md)、[PRODUCT.md](../../PRODUCT.md)、[DESIGN.md](../../DESIGN.md)
   - `docs/specs-v3/`（本套 V3 执行规范，作为当前唯一开发指令源）
   - `docs/需求提取/` 仅保留 4 份领域定义：
     1. `文档结构与原文条目模型V1.md`
     2. `分类与验证关联规则V1.md`
     3. `PDF处理策略与粒度正反例.md`
     4. `SRC与REQ编号及显示顺序.md`
3. 更新根目录 `AGENTS.md`，将当前实施基准指向 `docs/specs-v3/00-master-architecture-and-roadmap.md`。

---

## 4. 可机验完成判据（Completion Criteria）

1. **零遗留引用检查**：全局搜索 `postgres_compat`、`sqlite_to_postgres`、`evaluate_pdf_shadow_silver`、`build_shadow_preview`、`structured_agent_kit_root`，生产源码中匹配数为 `0`。
2. **启动与健康检查**：在干净临时数据目录下启动 FastAPI 与本地 SQLite Worker（无需任何 PG、Qdrant、预打包 wheel 或外部环境变量），`GET /api/health` 与 `GET /api/runtime-readiness` 返回 `200 OK`，`database_backend == "sqlite-local"`。
3. **API 与代码体量核验**：
   - 访问 `/openapi.json`，路径总数 **≤ 55**；
   - 统计非测试 `.py` 生产代码总行数较清理前下降 **≥ 45%**；`db.py` 行数 **< 1,500**。
4. **核心回归全绿**：保留的项目创建、PDF/DOCX/XLSX 上传、`SourceIR` 捕获、`SourceItem` 编译、同版 Excel 导出与 SQLite 队列聚焦测试 `100%` 通过。
