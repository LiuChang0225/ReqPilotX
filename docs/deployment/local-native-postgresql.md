# 本地运行：SQLite、可选 PostgreSQL

ReqPilotX 单机版默认用 SQLite 和本地对象存储。共享部署使用 PostgreSQL。

## 一次性准备

1. 按[运行环境与依赖](../../requirements.md#单机版)选定 Node.js 和包含 SQLite WAL 修复的 Python 3.13。
2. 在 `prototype/` 下创建虚拟环境并安装依赖：

   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```

3. 运行 `./start.sh`。启动程序校验并应用 SQLite 迁移，数据库位于 `${REQPILOT_STORAGE_DIR}/app.db`，开发默认目录为 `prototype/storage`。单机默认一个 worker，文档内仍可并行执行两个条目批次。

如果已有 PostgreSQL 项目，先保留原数据库与对象目录。要继续使用它，设置有效的 `REQPILOT_DATABASE_URL`；迁移 SQLite 时使用新应用目录，并在核对原件、任务状态及已交付 Excel 后切换入口。

```bash
export REQPILOT_DATABASE_URL='postgresql://127.0.0.1/reqpilotx'
export REQPILOT_OBJECT_ROOT='/absolute/private/path/reqpilotx-runtime'
export REQPILOT_SCRATCH_ROOT='/absolute/private/path/reqpilotx-runtime'
```

## 复制已有 PostgreSQL 本地工作台

先暂停或完成后台任务，停止源工作台的 API 和 worker，保留 PostgreSQL 服务供只读复制。命令接收现有配置中的数据库地址，并把记录和文件写到全新的目录。

```bash
python -m reqpilotx_server.tools.sqlite_local_copy \
  --source-url-env REQPILOT_DATABASE_URL \
  --source-root /absolute/current/storage \
  --destination-root /absolute/new/sqlite-storage
```

复制校验原件摘要、数据库关系和任务状态。遇到活动任务、缺失文件或 SQLite 无法保存的字段时，目标目录不会发布。核对工作台能打开原件、保存的阶段成果和同版 Excel 后，将 `REQPILOT_STORAGE_DIR` 与 `REQPILOT_OBJECT_ROOT` 都指向新目录，使用 `REQPILOT_DATABASE_BACKEND=sqlite-local` 启动。旧 PostgreSQL 数据与源对象目录可用于回退。

## 启动

项目创建/来源导入的源码候选使用增量迁移 `0038_entry_command_receipts.sql`。服务端应用迁移后再更新对应客户端；不对旧项目/文档推断或回填命令。保存结果不明时先按原命令查询/重放，禁止手工删除共享来源对象。失败上传及显式移除文档后的原始对象保留，后者仍移除文档绑定及派生缓存；持久删除栅栏/孤立对象 GC 尚未实现。接口与当前单 owner 边界见[入口命令合同](../architecture/project-source-entry-commands.md)。本轮只验证临时测试实例，未迁移业务数据库或部署。

### LangChain 与 LangGraph 文档 Agent

本地应用的整文提取、原文条目复核和分窗结构化阶段由 LangGraph 安排模型调用、工具执行及终止。API 和 worker 使用同一组 OpenCode Go 或 Azure OpenAI 配置。

整文 PDF 任务保存可用的 Document Map 后，worker 按现有条目工件的覆盖范围组织下一批。正文和所属逻辑表同批，最多并行判断两批独立范围，按原文顺序编译和保存。大范围可按块读，疑点可查原页。恢复按已提交工件接续，并复用与当前来源、Map、模型和反馈仍一致的未提交候选。用户要求先确认对应版本的 Map 时等待确认。能够从原页证明的重复正文与表格捕获保留证据关联和一份提取范围。

整文 PDF 达到来源覆盖后，worker 使用保存的工件推进 KEEP／SPLIT、冻结项目依据的符合性判断和同版 Excel 登记。已有完整工作基线可直接接续这些阶段。工作簿与原文、条目版本及交付快照绑定。缺少依据时保留跳过原因或待证据状态。选定条目的反馈使用局部范围，沿用已有编译器保留与新版本仍匹配的派生和证据。

```bash
export REQPILOT_AGENT_RUNTIME=provider-tool-loop
export REQPILOT_AGENT_PROVIDER=opencode-go
export REQPILOT_AGENT_CUSTOMER_DATA_ENABLED=1
```

OpenCode Go 使用 `deepseek-v4.1-flash`。通过本机密钥配置注入 `REQPILOT_OPENCODE_GO_API_KEY`。应用调用官方 `https://opencode.ai/inference/go/openai/v1`，为每个模型会话发送稳定的 `x-opencode-session`。Azure 仍可通过 `REQPILOT_AGENT_PROVIDER=azure` 和已配置的部署选用。分窗阶段可配置 `REQPILOT_STRUCTURED_AGENT_KIT_ROOT`。首次整文任务和局部复核使用[能力包登记](native-loop-capabilities.md)。`GET /api/runtime/agent-readiness` 返回编排引擎、供应商和模型。

切到 OpenCode Go 后，只有已有已核对 SourceIR、尚未发布结构、旧模型轮次已结束且没有未执行工具调用的百炼整文任务，可以原地从已校验工件建立新会话。旧对话留在任务历史，复用原件、工具工件和版本检查。已经保存工作版的文档可从当前工作版发起 Go 复核。

任务沿用现有会话、工具回执、业务校验和版本发布。进程中断后从同一任务状态接续，已保存的工具结果可复用，结果不明的调用停在原回执处。运行图关闭 LangSmith 追踪。旧 Codex App Server 会话停止续跑。已有成果的文档可以从工作版本发起新的局部复核，尚未形成成果的文档可以从原文发起新任务。已保存的原件、工件和人工决定保存在原存储。

模型网络异常、请求超时或指定网关错误可重试一次，遵守取消状态和整个任务的时限。工具回执不因模型请求重试而重放。运行回执记录错误类型与 HTTP 状态，省略供应商错误正文。收到限流或请求无效时保留当前任务供查看和接续。

已核对 SourceIR 且结构尚未发布的整文任务，遇到可识别的模型传输故障后可从已保存工件恢复。只有没有待执行工具调用时才清理发给模型的旧上下文。原任务、会话记录和来源回执保持可核对。

### 命令行和读取状态

独立文档 Agent 通过工作台的「Agent 提取与分析」入口，或调用 `POST /api/projects/{project_id}/sor-documents/{document_id}/agent-structure/delivery/extraction-loop`。提交 `command_id`、`expected_source_sha256` 和 `goal`。API 排队后由 worker 执行，已保存的结果和事件从同一任务读回。兼容能力包的分窗接口仍供现有 Document Map 按来源范围处理表格和正文。

从仓库根可用同一业务入口。

```bash
prototype/.venv/bin/python prototype/scripts/agent_workflow.py doctor
prototype/.venv/bin/python prototype/scripts/agent_workflow.py start \
  --project-id PROJECT --document-id DOCUMENT --source-sha256 SOURCE_SHA \
  --command-id COMMAND --goal '完整阅读原文并保存核对后的草稿'
prototype/.venv/bin/python prototype/scripts/agent_workflow.py run-job --job-id JOB
```

### 历史 PUBLISHING 空租约恢复

`0020_requirement_set_publication_leases.sql` 之前遗留的 `PUBLISHING` 行没有
可信时间戳，普通请求会 fail closed，不会按创建时间猜测为过期。只有确认具体
Requirement Set 是历史半成品时，才允许显式恢复。先用 `./stop.sh` 停止 API
和 worker，并确认 `./status.sh` 中两者均未运行；随后传入精确的项目、文档、
Requirement Set 和 publication key：

```bash
.venv/bin/python scripts/runtime_admin.py recover-historical-publication \
  --project-id '<project-id>' \
  --document-id '<document-id>' \
  --requirement-set-id '<requirement-set-id>' \
  --publication-key '<64位小写sha256>' \
  --confirm RECOVER_HISTORICAL_EMPTY_PUBLICATION_LEASE
```

该命令只把精确匹配的历史空租约转换为完整但已过期的 fence，不直接取得发布
所有权，也不删除部分行。重新 `./start.sh` 后，下一次相同内容的普通发布请求会
在同一 Requirement Set、版本和 publication key 上通过正常 CAS 接管并重放；
活动、已完成、已挂树或已有租约的行不会被该命令修改。

## 旧数据一次性迁移

已有 PostgreSQL 环境不要重复从 SQLite 覆盖。以下命令只用于确实持有历史 SQLite 输入、且目标为空的新环境首次迁移。

先停止旧进程，并在仓库和运行目录之外创建容量充足的备份：

```bash
.venv/bin/python scripts/storage_backup.py backup \
  --storage '/absolute/path/to/legacy-storage' \
  --output '/absolute/path/to/backups/reqpilotx-cutover-YYYYMMDD-HHMMSS'
```

只读预演：

```bash
.venv/bin/python scripts/sqlite_to_postgres.py \
  --source '/absolute/path/to/legacy-storage/app.db'
```

备份完成并停止旧进程后，通过 SQLite 自身完成 checkpoint 和日志模式切换；
不得手工删除 WAL/SHM：

```bash
sqlite3 '/absolute/path/to/legacy-storage/app.db' \
  'PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode=DELETE;'
```

确认 `quick_check=ok`、0 个外键违规、源库没有 WAL/SHM、目标 PostgreSQL
为空且备份验证通过后，才执行：

```bash
.venv/bin/python scripts/sqlite_to_postgres.py \
  --source '/absolute/path/to/legacy-storage/app.db' \
  --apply
```

迁移是单向硬切，不做双写。新库开始写入后，不得再启动旧 SQLite 路径。

当前正式入口是 `http://127.0.0.1:8000`。`/api/runtime-readiness` 只以
已选数据库、LocalObjectStore 和应用启动状态判断基础运行是否可用；未配置的
可选 AI/Qdrant profile 会显示能力受限，但不会阻断本地项目、工作台、审阅
和导出。

本地 PostgreSQL 需要和保存其原件的对象目录配套使用。历史记录仍在且原件缺失时，
工作台保留条目和已保存成果的查看入口，并显示原件不可用。原件预览或下载返回
`SOR_SOURCE_NOT_FOUND`。恢复时以登记的对象键和 SHA-256 核对原件。

核心运行仍不依赖 Docker。macOS/Linux 启用 Qdrant profile 并显式配置
loopback URL 后，`start.sh` 会复用健康的本地实例，或从显式路径、随包路径、
`PATH`、用户本地安装和 Homebrew 中解析 Qdrant 二进制并自动启动；不会自动
创建容器或访问云端。子进程只绑定 `127.0.0.1`，使用独立数据目录且不继承
数据库与云端凭据。`stop.sh` 只停止带有 ReqPilotX 所有权回执的进程；8000
与 8010 并行时，停止任一实例都会保留仍被另一实例共享的 Qdrant。

Windows 暂不启用 Python 自动二进制生命周期，因为当前缺少与 Unix `lsof/ps`
等价的可靠监听和进程所有权证明；该路径会在启动子进程前明确拒绝。Windows
使用 `start.ps1 -WithQdrant`，由现有 PowerShell 合同显式创建并核验仅绑定
loopback 的 Docker 容器。

### Agent 与可选处理能力

独立 AI 阅读默认采用 `REQPILOT_AGENT_PROVIDER`，可用 `REQPILOT_READING_AI_PROVIDER` 单独配置。OpenCode Go 阅读使用相同模型和密钥。阅读发送选定文档的来源片段并校验引用。

知识文件可以先保存。检索未配置时，依赖检索的分析仍需要补齐内部依据。其他配置见 [prototype/.env.example](../../prototype/.env.example)。

### Codex直接修订既有来源版本

已有Document Map/SourceItem的分类重核及原图释读可由当前Codex任务直接完成，无需伪造App Server回执或再次模型调用。使用同一持久化队列和对象存储保存后继工作版本：

```bash
prototype/.venv/bin/python prototype/scripts/agent_workflow.py direct-revision-start \
  --project-id PROJECT --document-id DOCUMENT --input '<private-direct-revision.json>'
prototype/.venv/bin/python prototype/scripts/agent_workflow.py run-job --job-id JOB
```

输入合同为`source-item-direct-revision/v1`：固定source/Map/前版SHA、明确classification decisions、预期候选SHA、可选已验证decomposition、同源visual_readings和base_annotations，以及真实`CODEX_APP_DIRECT`provenance（动作记录、时间、模型、用户授权范围）。导入重新编译与核对，不运行LLM。指定job只处理该任务；成功后主工作台读取新版本，旧版对象及前驱指针保留，未创建人工接受或符合性结论。供应商任务的执行回执及直接修订的来源凭证分别记录。

`source-item-visual-readings/v1`将图片解释关联到已有文字/表格SRC；校验source SHA、Map、原条目绑定、image anchor与版本。解释通过`record.visual_interpretation`和delivery的`node.source_item.visual_interpretation`提供，始终与客户原文分开，`related_images`/`figure_refs`保留原图。后续拆分与分析可读取direct工作版本中的同源派生，不把纯图片说明创建为新REQ。

### 按实际 Agent 运行时读取就绪诊断

`GET /api/runtime/agent-readiness` 根据已组合的
`container.settings.agent_runtime_backend` 返回实际运行时、供应商和模型身份，
不按项目历史 profile 或后来变化的 shell 环境猜测运行时。设置页使用此入口。

`provider-tool-loop` 复用执行驱动的供应商配置解析器，显示 OpenCode Go 或 Azure 模型配置
中实际选定的 chat deployment／model。
此诊断不创建 SDK client、不发模型请求，`ready`／`configured` 只表示配置检查通过，
`readiness_scope=configuration`、`authentication_verified=false` 明确表示尚未验证
在线认证、模型权限、工具／视觉支持或服务可用性。缺 profile、供应商或已配置模型
时返回 `PROVIDER_CONFIGURATION_UNAVAILABLE`；未选择或不支持的运行时分别返回
`AGENT_RUNTIME_NOT_CONFIGURED`／`AGENT_RUNTIME_UNSUPPORTED`，由设置页显示。

`GET /api/runtime/agent-workflow-readiness` 仍检查数据库、对象存储、当前 durable
worker 与不可变来源 reader。
供应商模式的 worker 还必须覆盖实际自主任务 `agent.source-item.extract-loop` 与
`agent.source-item.loop`，不能仅凭旧 D2/D3 job kinds 的可用槽位判定就绪。
运行检查改为 `provider_configuration` 与 `customer_data_authorization`，后者要求
`REQPILOT_AGENT_CUSTOMER_DATA_ENABLED=1`。供应商模式即使报告配置与基础运行就绪，
仍返回 `readiness_scope=configuration_and_core`、`authentication_verified=false`，
不构成在线供应商运行或每个业务入口均已支持该运行时的证明。

### PDF 能力与固定依赖

原生 PDF 新任务同时校验 vendored PDF skill/provenance 与 `REQPILOTX_OPENAI_PRIMARY_RUNTIME_ROOT` 指向的实际运行库。仅更新 Codex 协议锁不能解决 `PRIMARY_RUNTIME_VERSION_MISMATCH`。新任务的 PDF 能力当前使用 `26.1026.10807`，既有 Agent Kit 和旧快照继续保留自己的身份。

运行库应安装或独立复制到私有版本目录，并通过环境变量显式绑定，避免长期指向会自动更新的 `~/.cache/codex-runtimes/codex-primary-runtime`。macOS 同卷可用 `cp -cR SOURCE VERSIONED_DESTINATION` 作独立写时复制；不要用指向可变缓存的符号链接代替固定依赖，也不要手改 `runtime.json` 伪造版本。升级时先用 `prototype/scripts/package_native_pdf_capability.py` 在新候选目录生成并验证能力；新建 vendor release，通过 `agent-assets/scripts/asset_registry.py` 更新当前投影，保留旧 release 和旧任务绑定。随后验证 PDF Python/Poppler、动态工具、新任务保存与同版导出，再切换服务。

本次恢复证据与尚未完成的批量/撤销边界见 [2026-10-31 验证记录](../validation/codex-runtime-recovery-20261031.md)。
