# ReqPilotX V3 产品收敛总蓝图与 Codex 团队调度总纲

更新日期：2026-12-11  
状态：**AUTHORITATIVE / ACTIVE SPEC SUITE**（优先于 `docs/` 下所有 2026-08 至 2026-12-10 的历史方案与交接记录）

---

## 1. 战略定位与“四个唯一”铁律

经过多轮演进，ReqPilotX 已沉淀出高价值的领域内核（汽车 SOR 原文保真捕获、递归章节与 `SRC/REQ` 台账、原表/主表双向同源 Excel 导出），但仓库同时堆积了 6 代提取管线、5 套宿主适配、双数据库方言与近万行的前端巨石组件（非测试代码达 ~57.4 万行，OpenAPI 达 197 个路径）。

本轮重构不是推倒重写，而是**外科手术式减法 + 核心链路加固**。所有参与执行的 Codex Agent 必须严格遵守以下**四个唯一铁律**：

1. **唯一首发宿主：独立 Web 应用（`apps/web` + `packages/workbench-ui` + `apps/server` + `packages/engine`）**
   - 面向同事试用的唯一交付物是本地/内网独立运行的 Web 工作台。
   - **冻结/剥离**：`integrations/pair`、`integrations/openkb`、`apps/desktop`、阿里云 SAE/RDS/OSS 脚本，以及跨三隔离环境重打 wheel 的便携插件发布门禁全部退出日常主干，任何新特性不再向这些目录同步适配。
2. **唯一业务数据模型：`SourceItem` 原生账本主干**
   - 全栈只保留一条业务主链：
     `原文件 (PDF 深度优先，保留 DOCX/XLSX 原生基础链路) → SourceIR / TableIR → DocumentMap → SourceItem (SRC/REQ) → 显式工程派生 (REQ-xxxx-Snn) → 冻结依据合规评估 & 工程师优先响应 → 同版本 Compliance Matrix Excel`。
   - **彻底清退**：旧 `RequirementSet` 确认清单、`Shadow Preview`、`evaluate_*_silver`、旧 `extractor.py`、`ai_copilot.py`、`Agent-Kit D0–D6` 阶段器及 `prototype/app` 447 个兼容转发壳。
   - 领域语义唯一权威文档保持不变：
     - [PRODUCT.md](../../PRODUCT.md)
     - [文档结构与原文条目模型 V1](../需求提取/文档结构与原文条目模型V1.md)
     - [分类与验证关联规则 V1](../需求提取/分类与验证关联规则V1.md)
     - [PDF 处理策略与粒度正反例（G01–G16）](../需求提取/PDF处理策略与粒度正反例.md)
3. **唯一存储方言：SQLite（WAL 模式）+ 本地对象存储**
   - 移除 PostgreSQL 连接池、38 个 PG 迁移文件及 `sqlite_to_postgres.py` 双写兼容包袱。
   - 统一使用开启 `PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;` 的单一 SQLite schema。
4. **唯一模型网关：`Pair-LLM-Provider`（整改升级版）**
   - 废除 ReqPilotX 内部割裂的三套旧 AI 配置（`runtime_settings` 硬编码 `opencode-go/azure`、旧 `processing_profile` 的 `aliyun/qdrant`、旧 Codex CLI runtime）。
   - 统一通过 `LlmGatewayPort` 对接兄弟仓库 `Pair-LLM-Provider`（覆盖 `github-copilot`、`azure-openai`、`qwen-bailian`、`opencode-go` 四平台），并在前端落地标准「设置 → 模型」配置与一键连通性测试闭环。

---

## 2. 目标系统架构（收敛后全景）

```mermaid
flowchart TB
  subgraph UI["独立 Web 前端 (apps/web + packages/workbench-ui)"]
    P1["1. 项目与资料库\n(客户SOR上传 + 内部知识登记)"]
    P2["2. 文档四阶段渐进工作台\n①文档结构 → ②原文条目 → ③需求清单 → ④AI需求分析"]
    D1["右侧按需抽屉\nAI辅助阅读问答 | Agent局部修订协作 | 原PDF联动对照"]
    P3["3. 版本与同源Excel导出"]
    S1["设置 → 模型\n(四平台状态 / 登录配置 / 一键测试 / 默认模型)"]
    P1 --> P2 --> P3
    P2 <--> D1
  end

  subgraph SERVER["轻量应用服务 (apps/server · FastAPI + In-Process/Local Worker + SQLite WAL)"]
    API["精简 REST API (~35 个端点)\nprojects | documents | workbench | tasks | reading | model-settings | exports"]
    PIPE["三段式确定性混合管线 (Pipeline V2)"]
    GW["LlmGatewayPort 适配层"]
  end

  subgraph ENGINE["纯 Python 核心引擎 (packages/engine · 进程内直接调用，零 CLI 子进程开销)"]
    CAP["确定性捕获\nPDF/DOCX/XLSX SourceIR + 表格还原 + 按需OCR"]
    COMP["确定性编译器\nMap 编译器 | SourceItem 守恒编译器(含混合归属) | 拆分/分析校验器"]
    XLSX["同版本 Excel 导出器\n主Matrix + 独立原表Sheet + 双向内链 + 图片锚定"]
  end

  subgraph LLM["统一企业模型层 (Pair-LLM-Provider 整改版)"]
    PROV["GitHub Copilot | Azure Entra SSO | 千问百炼 | OpenCode Go\n(支持结构化 JSON Schema / 多模态原页图像 / 长任务超时与取消)"]
  end

  UI <--> API
  API --> PIPE
  PIPE --> CAP & COMP & XLSX
  PIPE --> GW <--> PROV
```

---

## 3. 全局跨模块接口契约（各 Track 必须对齐的接缝）

为保证多个 Codex Agent 并行开发时不发生接口错位，以下三项跨层契约作为全局冻结基线：

### 3.1 `LlmGatewayPort`（Track 2 实现，Track 3 与 AI 阅读消费）

Python 服务端内部统一通过 `apps/server/src/reqpilotx_server/ports/llm_gateway.py` 调用模型，业务代码严禁直接 `import openai` 或拼装特定平台 Header：

```python
@dataclass(frozen=True, slots=True)
class ImagePart:
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    data_base64: str
    page_number: int | None = None
    sha256: str = ""

@dataclass(frozen=True, slots=True)
class LlmStructuredRequest:
    task_session_id: str                 # 稳定业务会话标识（供 opencode-go 等生成幂等 session header）
    system_prompt: str
    user_payload: str                    # 紧凑 JSON 字符串或文本
    images: tuple[ImagePart, ...] = ()   # 按需附带的 PDF 原页或局部裁剪图
    json_schema: Mapping[str, Any] | None = None  # 原生 Structured Output Schema；None 表示纯文本流
    platform_override: str | None = None # 默认为系统当前设定的新会话默认平台
    model_override: str | None = None    # 默认为系统当前设定的新会话默认模型
    timeout_seconds: float = 120.0
    max_output_tokens: int = 4096

@dataclass(frozen=True, slots=True)
class LlmStructuredResponse:
    platform: str
    model: str
    raw_text: str
    parsed_json: dict[str, Any] | None
    finish_reason: Literal["stop", "length"]
    latency_ms: int
```

### 3.2 文档统一工作台状态接口（Track 3 产出，Track 4 消费）

单个文档工作台通过 **1 个聚合只读接口** 获取当前头部状态，取代原先前端同时轮询 6 个新旧接口的做法：

`GET /api/projects/{project_id}/sor-documents/{document_id}/workbench-summary`

返回结构必须明确区分**阶段保存进度**与**当前后台任务状态**：

```json
{
  "project_id": "proj_...",
  "document_id": "doc_...",
  "source_sha256": "64hex...",
  "file_name": "Customer_SOR.pdf",
  "page_count": 42,
  "active_revision": {
    "baseline_revision": 3,
    "map_sha256": "...",
    "baseline_sha256": "...",
    "decomposition_sha256": "...",
    "assessment_sha256": "..."
  },
  "stages": {
    "structure": { "state": "SAVED", "node_count": 38, "findings_count": 1 },
    "source_items": { "state": "SAVED", "total_src": 124, "processed_scopes": 38, "total_scopes": 38 },
    "requirements": { "state": "SAVED", "req_count": 86, "derived_snn_count": 14, "undecided_parents": 0 },
    "analysis": { "state": "SKIPPED_NO_EVIDENCE", "analyzed_units": 0, "total_units": 92, "human_responded_units": 12 }
  },
  "active_task": {
    "task_id": "task_...",
    "status": "IDLE",
    "phase": "COMPLETED",
    "message": "已完成原文提取与拆分，可审阅或导出 Excel。",
    "can_cancel": false,
    "can_resume": false
  }
}
```

### 3.3 进程内引擎调用契约（Track 1 & Track 3 共同遵守）

- `apps/server` 直接以 Python 库函数方式调用 `packages/engine/src/reqpilotx` 中的捕获器、Map 编译器、`SourceItem` 基线编译器、拆分/评估校验器与 Excel 导出器。
- **废除**本地 Worker 每步通过 `subprocess` 调 `plugins/reqpilot/scripts/reqpilot.py` 的绕路架构，**废除**本地自有任务发布时在临时目录重跑全套 `capture` / `compile-map` / `review-open` 的三重回放验签（仅保留轻量 SHA-256 与覆盖率不变量校验）。

---

## 4. 五大并行 Codex 任务包（物理文件隔离矩阵）

为了让你手头的多个 Codex Agent 能够并行施工、互不踩踏文件，全部改造按目录所有权切分为 **5 个独立 Track**：

| Track | Spec 文件 | 核心目标 | 独占修改目录（Allowlist） | 严禁触碰目录 |
| --- | --- | --- | --- | --- |
| **Track 1 · 瘦身清退与单 SQLite 收敛** | [track-1-legacy-pruning-and-sqlite-consolidation.md](track-1-legacy-pruning-and-sqlite-consolidation.md) | 砍掉前 4 代旧管线、PG 双套 SQL、`prototype/app` 转发壳，归档 150+ 历史文档，代码减重 ~50% | `apps/server/.../infrastructure/`(DB部分)、`apps/server/.../extraction/`(删旧)、`apps/server/.../services/`(删旧)、`agent-kit/`、`prototype/`(清旧)、`docs/`(归档) | `packages/workbench-ui/src/features/reading/`、`Pair-LLM-Provider` |
| **Track 2 · Pair-LLM-Provider 接入与模型设置** | [track-2-pair-llm-provider-and-model-settings.md](track-2-pair-llm-provider-and-model-settings.md) | 实现 `LlmGatewayPort` 对接整改后的 `Pair-LLM-Provider`，重做「设置 → 模型」四平台 UI 与一键测通 | `apps/server/.../ports/llm_gateway.py`、`apps/server/.../adapters/models/`、`apps/server/.../api/routers/runtime.py`、`packages/workbench-ui/src/features/settings/` | `packages/engine/`、`packages/workbench-ui/src/features/extraction/` |
| **Track 3 · 提取、混合归属与推理管线 V2** | [track-3-extraction-and-reasoning-pipeline-v2.md](track-3-extraction-and-reasoning-pipeline-v2.md) | 快速建图 + 修牢 `owning_text_spans` 混合归属 + 原生 JSON Schema + 大表分窗 + 锚点式防崩拆分评估 + 去子进程化 | `packages/engine/src/reqpilotx/`、`apps/server/.../application/agent_workflow/`、`apps/server/.../api/routers/source_item_*.py` | `packages/workbench-ui/` |
| **Track 4 · 极简四阶段渐进式工作台重构** | [track-4-progressive-workbench-ui.md](track-4-progressive-workbench-ui.md) | 落地三步导航 + 文档内四阶段视图 + 右侧阅读/协作抽屉；引入 React Query 根治 404 轮询；拆解万行组件与 CSS | `apps/web/`、`packages/workbench-ui/`（除 `settings/` 由 Track 2 负责组件实现外） | `packages/engine/`、`apps/server/`（仅消费约定的 API） |
| **Track 5 · 黄金微测集与端到端质量门禁** | [track-5-golden-eval-and-smoke-gate.md](track-5-golden-eval-and-smoke-gate.md) | 建立 G01–G16 颗粒度微测集、30 秒确定性全链冒烟脚本与真实长文档基准计分卡 | `evals/`、`scripts/`、新增聚焦测试 `tests/v3_gate/` | 生产业务代码（发现 Bug 提精准修复单给 Track 2/3/4） |

---

## 5. 推荐波次调度顺序（Wave Execution Plan）

虽然 5 个 Track 目录物理隔离，但为避免删除旧代码时产生短暂 import 冲突，建议按 **两波（2 Waves）** 派发给 Codex 团队：

### Wave 1：清场立基（先跑 Track 1，同时启动 Track 2 与 Track 5 数据准备）

- **Codex A 执行 Track 1（约 1～2 轮）**：打备份归档基线 → 删掉所有旧管线/PG/转发壳 → 跑通干净的单 SQLite 空库启动与保留接口测试。**这一步完成后，仓库体积减半，后续所有 Codex 的上下文检索噪音降低 70%。**
- **Codex B 并行执行 Track 2**：对接你正在整改的 `Pair-LLM-Provider`，打通后端 `LlmGatewayPort` 与前端 `SettingsPanel` 四平台「设置 → 模型」及一键测试。
- **Codex C 并行执行 Track 5（前半部分）**：搭建 G01–G16 合成多页测试 PDF 生成器与黄金断言集。

### Wave 2：核心升级与界面收口（并行跑 Track 3 + Track 4，随后 Track 5 总验）

- **Codex A / D 执行 Track 3**：在干净的引擎与 `LlmGatewayPort` 之上，完成快速建图、`owning_text_spans` 混合归属加固、大表分窗、锚点式并发拆分/评估与进程内直调。
- **Codex E 执行 Track 4**：拆解万行前端组件，接入 `@tanstack/react-query`，落地「项目与资料库 + 四阶段渐进工作台 + 同页 AI 阅读/协作抽屉」。
- **Codex C 执行 Track 5（后半部分）**：在完整集成环境上跑通 **30 秒全链冒烟门禁** 与 **真实 SOR 样本集端到端测速/测准报告**，达到同事开箱即用准入线。

---

## 6. 给每个 Codex 会话的标准启动指令模板

派发任务时，可直接复制以下指令给对应领域的 Codex：

```text
请先完整阅读：
1. docs/specs-v3/00-master-architecture-and-roadmap.md
2. docs/specs-v3/<你负责的 track-X 文件>.md

严格在 Spec 规定的「独占修改目录（Allowlist）」内直接实施代码与测试改造：
- 遵守“四个唯一”铁律，不要为已宣布废弃的旧 RequirementSet、PostgreSQL、Pair DSH 或便携 CLI 增加任何兼容包装层；
- 不要触碰「严禁触碰目录」以避免与其他并行 Codex 冲突；
- 完成全部实现步骤后，逐条执行 Spec 末尾的「可机验完成判据（Completion Criteria）」，确保所有检查真实通过并汇报实测证据。
```
