# Track 2 Spec：接入 `Pair-LLM-Provider` 与统一「设置 → 模型」闭环

所属总纲：[00-master-architecture-and-roadmap.md](00-master-architecture-and-roadmap.md)  
建议执行角色：**全栈模型网关与设置体验 Codex**  
执行波次：**Wave 1（可与 Track 1 并行开发）**

---

## 2026-12-12 本地 V3 进展

独立工作台 `/v3` 的连接测试、分类与分析已接入 PAIR 0.3.0-rc.6 的 OpenCode Go 与百炼适配器。当前仍使用 V3 本地设置窗和页面内存中的密钥。Azure API Key 走独立调用。统一 React 设置组件、Copilot 与 Azure 登录，以及云端联调不计入这次完成范围。[安装和调用边界](../deployment/program-v3.md)列出源码和便携版差异。以下为原始规格。

## 1. 背景与目标

当前 ReqPilotX 的模型配置处于严重分裂且不可用的状态：

- 后端存在三套互不相通的配置：`RuntimeSettings`（硬编码仅认 `opencode-go` 的单个 `deepseek-v4.1-flash` 模型或 `azure`）、旧 `processing_profile`（检查 `aliyun` + `Qdrant` 并在 `/api/runtime-readiness` 报错）、以及独立 `REQPILOT_READING_AI_PROVIDER`。
- 前端 `SettingsPanel.tsx` 只是一个只读报错看板：没有配置入口、没有模型选择、没有连通性测试，甚至存在双层“管理员设置”标题重叠、状态徽章三元表达式写反（永远返回 `"warning"`）、以及旧 Skill ID 硬编码展示等明显缺陷。

与此同时，兄弟仓库 `Pair-LLM-Provider`已经建立了面向企业合规的**四平台统一模型服务**（`github-copilot`、`azure-openai`、`qwen-bailian`、`opencode-go`）及标准「设置 → 模型」交互参考（`examples/frontend-reference/`），且正在完成面向复杂应用的多模态/结构化/长超时整改。

**本 Track 目标**：

1. 用一套统一的 **`LlmGatewayPort` + `Pair-LLM-Provider` 桥接服务** 全面接管 ReqPilotX 的文档提取、拆分、合规分析与 AI 阅读模型调用；
2. 将右上角「设置」重做为开箱即用的 **「模型与运行设置」** 面板：同事打开网页即可查看四平台状态、完成本机凭据配置/登录校验、点击「一键测试连接」收到真实模型短回复验证、并一键设为新任务默认模型。

---

## 2. 文件所有权边界（File Ownership）

### 允许创建/修改范围（Allowlist）

- `apps/server/src/reqpilotx_server/ports/llm_gateway.py`（新建统一端口契约）
- `apps/server/src/reqpilotx_server/adapters/models/`（新建 `pair_llm_provider_gateway.py` 及受管 Node 宿主进程管理器，清理旧零散单模型硬编码适配器）
- `apps/server/src/reqpilotx_server/application/model_settings.py`（新建模型目录、凭据安全存储、连通性测试与默认偏好用例）
- `apps/server/src/reqpilotx_server/api/routers/runtime.py`（挂载 `/api/runtime/model-settings/*` 同源接口，简化 `/api/runtime-readiness`）
- `packages/workbench-ui/src/features/settings/`（重写 `SettingsPanel.tsx` 与对应测试、样式）
- `packages/workbench-ui/src/shared/ui/Dialog.tsx`（仅限修复外层与内层标题重复渲染问题，若有必要）

### 严禁修改范围（Do-Not-Touch）

- `packages/engine/`
- `packages/workbench-ui/src/features/extraction/`、`matrix/`、`workspace/WorkspacePage.tsx`（归 Track 4）
- 外部仓库 `Pair-LLM-Provider` 的源码（只消费其打包产物/接口契约；若需联调桩，在 ReqPilotX 测试中使用标准契约 Mock）

---

## 3. 详细技术设计

### 3.1 后端受管 `Pair-LLM-Provider` 宿主与安全凭据管理

1. **同机受管边车（Managed Loopback Sidecar）**：
   - ReqPilotX Python 服务启动时（或首次请求模型服务时），由 `PairLlmProviderManager` 在后台拉起受管的 Node `Pair-LLM-Provider` 本地回环服务（绑定 `127.0.0.1:0` 动态端口），并在内存中生成每次进程生命周期随机的 256-bit `PAIR_CALLER_TOKEN`，服务退出时自动回收子进程。
   - **密钥绝不下发浏览器**：百炼 API Key、OpenCode Go API Key、Azure 批准租户/部署配置、GitHub Copilot 授权 Profile 路径保存在服务端私有数据目录权限受控文件（如 `<storage_dir>/secrets/model-providers.json`，POSIX `0600` / Windows 当前用户 ACL），前端接口只返回脱敏状态（`ready` | `signin-required` | `unconfigured` | `unreachable`），绝不回显明文密钥。
2. **对齐整改后的 `Pair-LLM-Provider` 推理能力**：
   - 实现总纲 `3.1` 定义的 `LlmGatewayPort`：
     - `list_platforms_and_models()` → 映射四平台（`github-copilot`、`azure-openai`、`qwen-bailian`、`opencode-go`）状态、可用模型列表与当前 `newSessionDefault`；
     - `test_connection(platform, model)` → 发送标准探针请求（15s 超时），只有真实收到完整回复且 `reason == "stop"` 才返回 `state: "connected"` 与实测首字/总耗时；
     - `invoke_structured(request: LlmStructuredRequest)` → 调用整改后的 `Pair-LLM-Provider` 接口传递 `system_prompt`、`user_payload`、可选 `images`（PDF 原页/局部裁切图）与 `json_schema`（原生 Structured Output）。
     - **防御性兼容兜底**：若当前选中的某个具体模型不支持原生 `response_format: json_schema` 或多模态图像，`LlmGatewayPort` 明确暴露 `supports_vision: bool` 与 `supports_structured_output: bool` 能力位；对不支持原生 Schema 的模型自动启用内置的严格 JSON 提取与一次 Schema 校验修正，对纯文本模型在遇到扫描/图纸页时明确提示用户切换支持视觉的模型或使用本地 OCR 结果，绝不静默吞错。
     - **解除旧硬编码限制**：移除原 `opencode_go.py` 中“只许用 `deepseek-v4.1-flash` 否则抛 `ValueError`”的硬编码，以 `Pair-LLM-Provider` 实际返回的授权模型目录为准；移除 `REQPILOT_AGENT_CUSTOMER_DATA_ENABLED` 环境变量手配门槛，改为在 UI 首次启用外部模型时提供清晰的企業合规确认说明。

### 3.2 同源设置 REST API（挂载于 `/api/runtime/model-settings`）

| 方法与路径 | 请求体 | 响应语义 |
| --- | --- | --- |
| `GET /api/runtime/model-settings` | 无 | 返回 `providers`（四平台 ID、名称、认证方式、状态 `ready/signin-required/unconfigured/unreachable`、获准 `models` 列表及 `supports_vision` 标记）、`default_selection: { platform, model } \| null`、以及本地 `worker_status`（健康槽位数） |
| `PUT /api/runtime/model-settings/providers/{platform}` | 平台专属非明文回显配置（如百炼/Go 的 `api_key` 更新或清除、Azure 租户/资源 URL/部署名、Copilot 登录检测触发） | 服务端安全落盘并立即刷新适配器状态，返回更新后的平台视图（不含任何密钥回显） |
| `POST /api/runtime/model-settings/test` | `{ "platform": "...", "model": "..." }` | 真实调用一次短推理验证端到端可用性，返回 `{ "state": "connected" \| "signin-required" \| "unreachable" \| "model-unavailable" \| "connection-failed", "latency_ms": 420, "detail": "..." }`，**不修改当前默认模型** |
| `PUT /api/runtime/model-settings/default` | `{ "platform": "...", "model": "..." }` | 校验模型在该平台可用列表中后持久化为**新任务/新阅读会话默认模型**；正在运行的历史任务保持原有绑定不变 |

同时简化 `GET /api/runtime-readiness`：移除全部旧 `aliyun Qdrant POC is disabled` 错误告警，真实反映 SQLite、本地存储、Worker 与 `default_selection` 是否就绪。

### 3.3 前端「设置 → 模型与运行环境」重构（对齐 `Pair-LLM-Provider` 参考交互）

严格参照 `Pair-LLM-Provider/examples/frontend-reference/index.html` 的四平台清晰交互，融合 ReqPilotX 的工程视觉规范重写 `SettingsPanel.tsx`：

1. **修复现有 3 个 UI Bug**：
   - 消除 `Dialog` 外层标题与面板内层标题的重复，整个弹窗只保留单一清爽顶栏；
   - 修复原第 171 行 `agentLoading || (agentReadiness?.ready) ? "warning" : ...` 的逻辑笔误；
   - 修复后台槽位列表 Key 冲突，后台执行器状态折叠到底部一行极简健康摘要（如 `本地后台执行器：就绪 · SQLite WAL 本地存储正常`），正常时不再刷屏占满半页。
2. **主体布局（左选平台 · 右配连接与模型）**：
   - 顶部横幅显示 **`新任务默认模型：<平台名> · <模型名>`**（注明“仅作用于新建提取任务与新阅读对话，已运行任务保持不变”）；
   - 左侧导航列固定展示 4 个平台（带对应官方品牌图标与状态徽章 `可用 / 未配置 / 需登录 / 连接失败`）：
     1. **GitHub Copilot**（GitHub 企业账号）
     2. **Azure OpenAI**（公司 Entra SSO）
     3. **千问 AI 平台 / 百炼**（API Key）
     4. **OpenCode Go**（API Key）
   - 右侧详情区：
     - **连接区**：显示认证方式说明、`配置 / 更换凭据` 弹窗或内联表单（密码框输入，保存后绝不回显）、以及主操作按钮 **`一键测试连接`**（点击后内联展示实时测试结果与耗时）；
     - **可用模型列表**：每一行展示模型名称、`model_id`、能力标签（如 `支持原页视觉`），右侧提供 **`设为默认`** 按钮（当前默认项显示 `当前默认` 禁用态）。
3. **移除全部过期技术噪音**：彻底删除原界面上的 5 个旧 Skill ID 列表（`reqpilotx-pdf-understanding` 等）和让人困惑的“当前项目自动方案 vs 服务配置”双轨说明。**整个系统（提取、拆分、分析、AI 阅读）默认共享同一个「新任务默认模型」**，同时允许在发起文档提取时按需临时切换其他已就绪模型。

---

## 4. 可机验完成判据（Completion Criteria）

1. **单元与契约测试**：
   - 使用离线合成 `Pair-LLM-Provider` 上游验证四平台状态流转（`unconfigured` → 配置后 `ready` → 密钥失效 `signin-required` → 一键测试 `connected` → 设为默认持久化）；
   - 验证任何 API 响应体、日志与前端 `localStorage` 中均不包含已保存的 API Key 或 Bearer Token 明文；
   - 验证 `LlmGatewayPort.invoke_structured` 在正常 JSON、包裹 Markdown 代码块 JSON、超长截断（`length`）及请求取消（Abort）下的精确错误处理。
2. **前端组件与无障碍测试**：
   - `SettingsPanel.test.tsx` 覆盖四平台切换、配置保存、一键测试成功/失败反馈、默认模型切换；
   - 浏览器实测打开设置弹窗：**零控制台 Warning/Error**（无重复 Key、无双标题栏、无 Qdrant 报错文案）。
