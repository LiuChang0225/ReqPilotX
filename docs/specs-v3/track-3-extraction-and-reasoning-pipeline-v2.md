# Track 3 Spec：PDF 提取、混合归属与推理引擎深度加固（Pipeline V2）

所属总纲：[00-master-architecture-and-roadmap.md](00-master-architecture-and-roadmap.md)  
建议执行角色：**核心提取算法、编译器与推理管线 Codex**  
执行波次：**Wave 2（基于 Track 1 清理后的单主干与 Track 2 的 `LlmGatewayPort`）**

---

## 1. 现状病灶与加固目标

对现有 `source_document_loop_jobs.py`、`source_document_item_batches.py`、`source_document_reasoning.py` 与 `provider_structured_stage.py` 的逐行代码审计表明，虽然“后半程分批编译”方向正确，但在真实复杂汽车 SOR 文档上存在 **6 个高危脆弱点**：

1. **前半程（原文件 → `DocumentMap`）仍是慢速盲探循环**：后半程已批处理化，但冷启动建图仍靠多轮自由工具循环逐页摸索，一份几十页的 PDF 光建图就要耗费十几分钟。
2. **`owning_text_spans` 混合归属触发条件过脆**：`source_document_item_batches.py` 仅在 `table["source_content"] == text["source_content"]` **完全相等**时才注入 `source_content_from`；只要同节多一段独立说明或图注，模型认领表格前导句就会直接抛 `ValueError` 炸毁批次。
3. **未启用底层原生 JSON Schema 约束**：仅靠 Prompt 要求返回 JSON 并直接 `json.loads`，缺少原生 `json_schema` 约束与精准字段级纠错。
4. **超大表格 `.full.json` 撞死在 6 步上限**：单节点证据超过 `24,000` 字符时被移出首包，迫使模型调 `read_stage_file` 每次读 `32KB`，但 `_MAX_MODEL_STEPS = 6`，大 BOM 表或跨页 DVP 试验表必报 `PROVIDER_STAGE_STEP_LIMIT`。
5. **拆分与评估靠模型“手抄原文逐字匹配”，错一个标点整批崩死且纯串行**：`source_document_reasoning.py` 中 `bind_decomposition_quotes` 与证据引用一旦出现全半角/空白差异立即抛 `NonRetryableJobError`，无任何局部重试，且按 8 条纯串行请求模型。
6. **进程内自己防自己，CLI 子进程与三重重放开销巨大**：每批保存反复拉起外部 `reqpilot.py` 子进程，终态 `_verified_initial_inputs` 又在临时目录把 `capture`、`compile-map`、`review-open` 重跑一遍比对字节。

**本 Track 目标**：将整条后端处理链升级为 **进程内直调、三段式确定性混合管线（Pipeline V2）**，在严格守住 `文档结构与原文条目模型 V1` 与 `G01–G16` 颗粒度标准的前提下，把 20～50 页典型 SOR 的端到端处理时间压缩到 **1～3 分钟级**，单批异常局部自愈，不再整书崩盘。

---

## 2. 文件所有权边界（File Ownership）

### 允许创建/修改范围（Allowlist）

- `packages/engine/src/reqpilotx/`（重点：`source_requirement_baseline.py`、`source_item_decomposition.py`、`source_item_analysis.py`、`document_map_*.py`、`pdf_source_ir_adapter.py`）
- `apps/server/src/reqpilotx_server/application/agent_workflow/`（合并收敛为统一的 `document_pipeline_v2.py` 及清晰的阶段子模块，淘汰重叠的 4 套旧 `*_loop_jobs.py`）
- `apps/server/src/reqpilotx_server/api/routers/source_item_delivery.py`、`source_item_stream.py`、`agent_workflow.py`（提供总纲 `3.2` 的 `workbench-summary` 与简洁的任务启停/反馈接口）
- `agent-assets/current/`（精炼注入各阶段的颗粒度规则与 G01–G16 紧凑正反例卡片）

### 严禁修改范围（Do-Not-Touch）

- `packages/workbench-ui/`、`apps/web/`（归 Track 2 / Track 4）
- `apps/server/src/reqpilotx_server/ports/llm_gateway.py`（消费 Track 2 定义的接口，不私自另起一套 OpenAI/SDK 客户端）

---

## 3. 核心架构与分阶段加固规范

### 3.1 架构减负：统一进程内管线状态机（消灭 4 套重叠 Loop 与 CLI 子进程）

1. **去子进程化**：将原本通过 `_portable(root, operation, ...)` 拉起外部 CLI 的操作（`capture`、`compile-map`、`compile-items`、`compile-images`、`compile-decomposition`、`compile-assessments`、`export`）全部改为直接调用 `packages/engine/src/reqpilotx` 的 Python 函数接口。
2. **轻量确定性守恒校验替代三重重放**：移除 `_verified_initial_inputs` 中的临时目录重跑回放，保留**进程内不变量断言**：
   - `source_sha256` 一致性；
   - `SourceIR` 全部非装饰业务节点 100% 被 `DocumentMap` 覆盖或显式标为未决；
   - `DocumentMap` 全部文本/表格/独立图范围 100% 被 `SourceItem`（或显式 `structure_only_spans` / `table_owned_spans`）无重叠覆盖；
   - 导出的 Excel 快照哈希与数据库当前工作版严格一致。
3. **单一任务状态机**：将原 `source_document_loop_jobs.py`、`source_item_loop_jobs.py`、`source_item_agent_jobs.py`、`source_requirement_jobs.py` 收敛为一套清晰的文档任务编排器，仅包含两类作业：
   - `document.process_full`：支持一键跑完（或从任意已保存阶段断点秒级续接）`CAPTURE → MAP → SOURCE_ITEMS → DECOMPOSITION → ASSESSMENT → EXCEL_READY`；
   - `document.revise_scope`：接收工程师针对特定章节/`SRC` 条目的自然语言反馈或人工分类/边界修正，**仅重算受影响的节点范围与关联下游单元**，保留无关条目版本与已有人工响应。

---

### 3.2 Stage 1 提速：确定性骨架候选 + 轻量校准建图（`原文件 → SourceIR → DocumentMap`）

1. **确定性预处理与按需视觉补全（纯代码 + 局部 OCR）**：
   - 调用 `inspect_source_parser` 与快速 `SourceIR` 捕获（复用 `fast_source_capture` 能力），秒级生成全书页面类型分布（`NATIVE_TEXT` / `SCAN` / `MIXED` / `DRAWING`）、原生文本块、逻辑表候选（含跨页续表特征）与内嵌图像清单。
   - **仅对检出为 `SCAN` / `MIXED` / 缺字矢量的风险页**自动触发 OCR 或通过 `LlmGatewayPort`（视觉模型）补全页面文本/表格观察并投影进 `SourceIR`，原生清晰文本页零额外开销。
   - **精确去重**：同一页、同一几何区域且文本一致的正文流与表格单元格在建图阶段即标记同源映射，防止后续双倍生成 `SRC`。
2. **结构化大纲编译（告别整本盲目多轮 Tool Loop）**：
   - 程序从 `SourceIR` 提取紧凑的**全书候选大纲索引**（页码、块 ID、字号/缩进层级特征、候选编号文本、表格/图片位置摘要，剔除重复页眉页脚候选）。
   - 按窗口调用 `LlmGatewayPort.invoke_structured` 进行结构核对与归属裁定：
     - 识别主文档与独立附件边界（不把独立试验大纲塞进虚构章节）；
     - 将封面、目录、修订记录整体标为导航/文控结构块（遵守 **G15/G16**：完整保留可读，不逐行发 `SRC`，但若同页含独立保密/适用义务则单独切出正文范围）；
     - 确认跨页表格续接（遵守 **G13**：列义延续合为一张逻辑表，另起新表则断开）；
   - 通过 `compile-map` 落地 `DocumentMap` 并立即触发 `source-findings/v1` 同级编号扫描（如 `2.6 → 2.10` 跳号提醒，状态标为“待回查原件”，不补造条号）。

---

### 3.3 Stage 2 深度加固：原文条目编译、混合归属与大表分窗（`DocumentMap → SourceItem`）

针对 `source_document_item_batches.py` 与 `source_requirement_baseline.py` 实施四项关键升级：

1. **修牢“前导正文 + 表格”混合归属（解决 `owning_text_spans` 脆弱报错）**：
   - **解除全等限制**：在构造节点批次包 `_node_packet` 时，只要同一结构节点（或紧邻父节点直属导语）同时存在 `text_scope` 与 `table_scope`，无论两者 `source_content` 数组是否逐字全等，统一为 `table_scope` 提供可引用的 `governing_text_Pool`（列出该节点每个文本块的 `text_scope_id + content_ref + 预览文本`）。
   - **单侧声明、宿主自动配对校验**：模型只需在表格记录上声明 `owning_text_spans: [{ "text_scope_id": "...", "content_ref": 0, ... }]`（如“表 1 所列零件构成总成供货范围：”归属下方 BOM 整表条目），宿主自动在对应 `text_scope` 生成镜像 `table_owned_spans`，并在编译器中验证：**每个文本跨度至多被唯一一条记录（文本条目或表格记录）直接拥有；若多张表共享同一前提条件，则自动转为 `shared_source_content_ids`（共享上下文引用）而非互斥争抢所有权**。
2. **超大逻辑表“带表头行窗口分片”（根治 `.full.json` 6 步死锁）**：
   - 废除将 `>24KB` 节点藏在 `.full.json` 里逼模型在 6 步内调工具分页读的做法！
   - 当一张逻辑表超过单批字符预算（如 `> 18,000` 字符或 `> 40` 行）时，由 Python 程序**按合并单元格安全边界（绝不切断跨行合并格）将其切分为多个连续行窗口（Row-Group Windows）**，每个窗口自动携带：
     - 完整逻辑表多级表头（遵守 **G12**）；
     - 前一窗口末尾 2 行摘要（用于判断同一试验/同一 BOM 分支是否跨窗口延续，遵守 **G03/G04/G05/G06**）；
     - 当前窗口精确行坐标的数据单元格与内嵌图标记（遵守 **G08**：单元格附图保留在表格条目内，不篡改主类型为独立图片）。
   - 窗口结果返回后，程序自动缝合跨窗口延续的同一试验/BOM 分支，再统一交编译器生成稳定 `SRC/REQ`。
3. **原生 JSON Schema 强约束 + 精简正反例注入**：
   - 每次调用 `LlmGatewayPort.invoke_structured` 显式传入精简后的批次 `json_schema`；
   - 将 `G01–G16` 提炼为 `< 1,200 tokens` 的高密度判据速查表随批次指令注入（重点锚定：**有序号正文默认递归拆至最低层；完整 BOM / 单一完整试验步骤保留整体并写明成组理由；性能数值归系统·质量而非约束；项目里程碑归项目要求**）。
   - 若编译器校验失败（如漏覆盖某个 `content_ref`），将**精确到具体 `scope_id` 和缺失索引的结构化诊断**回喂重试该单批（最多 2 次），绝不影响其他已过批次。
4. **并发度可配与有序增量落盘**：
   - 默认支持 `2～4` 并发批次请求模型（适配不同平台的速率限制），按原文章节顺序串行增量提交至数据库，前端实时看到条目数增长。

---

### 3.4 Stage 3 深度加固：零手抄防崩拆分与并发合规评估（`SourceItem → Snn & Assessment → Excel`）

针对 `source_document_reasoning.py` 实施三项关键升级：

1. **拆分阶段（`KEEP / SPLIT`）废除脆弱的长句逐字手抄匹配**：
   - **现状问题**：模型稍微改写标点或漏一个空格，`bind_decomposition_quotes` 即抛不可恢复异常。
   - **V2 方案**：输入给模型的父条目原文预先由 Python 切好带编号的细粒度定位锚点（`segment_id` + 句/子句级 `span_id` 或表格 `row_index`）。模型决定 `SPLIT` 时，只需输出：
     - 规范化单一需求表述 `derived_statement`（允许补全主语与共享条件，注明来源）；
     - **结构化来源锚点数组 `source_span_refs: ["seg0:span1", "seg0:span3"]`**（而非手抄整段原文字符串）！
   - Python 编译器直接按锚点索引无损提取精确原文片段与 PDF 坐标，**从根源上 100% 消灭“手抄引号不匹配”报错**。若模型输出的索引越界，支持单批回喂纠错重试 1 次。
2. **评估阶段（`Assessment`）同样采用事实 ID + 锚点引用，并改为受控并发**：
   - 无项目内部知识文件时：零模型调用，直接秒级标记策略 `SKIPPED_NO_EVIDENCE` 并生成同版可交付草稿 Excel。
   - 有项目内部知识文件时：Python 先批量完成冻结目录检索，将有命中证据的分析单元按每批 8 条分组，以 `2～3` 并发调用 `LlmGatewayPort.invoke_structured`；证据引用按 `fact_id` 绑定服务端权威原文（可选窄范围偏移），模型无需手抄大段依据；单条校验不过仅将该条降级标记为 `PENDING_EVIDENCE`（附待核对提示），**绝不因单条引用瑕疵炸掉整本 SOR 的评估结果**。
3. **自动就绪同版 Excel**：
   - 阶段收敛后立即在进程内调用 `exporter.py` 生成同版 Compliance Matrix Excel（含主表层级、客户原编号、`SRC/REQ/Snn`、需求大类/子类型/主题、独立原表 Sheet 双向跳转与内嵌图锚定），立即可供前端一键下载。

---

## 4. 可机验完成判据（Completion Criteria）

1. **零子进程回归**：在 `run_durable_source_document_loop`（或重构后的 `document_pipeline_v2`）执行整文流程时，断言 `subprocess.Popen / subprocess.run` 对 `reqpilot.py` 的调用次数为 **`0`**（外部 OCR 二进制如 `tesseract` 除外）。
2. **六大脆弱点专项单测全过**：
   - **混合归属测试**：同一章节含 3 段文字 + 1 张 BOM 表（其中仅第 2 段是 BOM 引导句，第 1、3 段为独立条款），验证 `text_content != table_content` 时仍能准确将第 2 段与 BOM 表合为 1 条混合 `SRC/REQ`，第 1、3 段各自独立成条，100% 覆盖无报错；
   - **超大跨页表分窗测试**：构造 120 行（`> 50,000` 字符，含跨行合并格）的试验矩阵输入，验证自动按合并格安全边界分窗且不触发 `STEP_LIMIT`，跨窗口同一试验正确合并；
   - **零手抄拆分测试**：对含 `a) / b)` 多分支义务的复合条款执行 `SPLIT`，验证通过 `source_span_refs` 索引精确回绑原文与坐标，不因标点差异崩溃；
   - **评估容错测试**：当某条评估引用无效时，仅该单元安全降级为 `PENDING_EVIDENCE`，其余有效评估与同版 Excel 正常产出；
   - **局部反馈修订测试**：对已完成的 20 条台账中某 1 条提交反馈（如“将此 BOM 拆分为左/右两个总成分支”），验证仅重算该章节范围，其余章节 `SRC/REQ` ID 与已有人工响应 100% 保持不变。
