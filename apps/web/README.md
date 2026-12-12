# Web shell

Owns page routing, DOM startup and Vite environment configuration. Business UI
comes from `@reqpilotx/workbench-ui`; no business source is copied here.

From the repository root: `npm ci`, `npm run dev`, `npm run build`.
`REQPILOT_API_ORIGIN` selects the development proxy. Production output is
`apps/web/dist`; pass its absolute path as `REQPILOT_FRONTEND_DIR` to the server.
Routes and source/work/revision semantics remain unchanged.

## 界面语言

工作台和产品说明页的顶栏提供中文与 English 切换。浏览器会记住选择，同源原文预览沿用当前语言。切换只改变应用界面，客户原文、项目名称、Agent 输出和既有版本按原样显示。

## 文档处理

提取和需求分析共用同一个三栏工作台。左侧用可展开的需求表按原文顺序显示章节、条目与符合性，中间显示本条正文、表格和图像，右侧显示对应 PDF 原页。右上角进入需求分析后，选中条目和原页定位保持连续，中栏原文下方显示分析结论、可打开的证据引用和工程师响应。已有同版分析草稿时，分析页可以先核对草稿。结构草稿通过任务详情打开，明确要求确认结构的任务会进入结构核对。核对后可以返回需求表。开始、续跑共用表格上方的主操作。阶段草稿与完成版共用原文台账、SourceIR 证据和 PDF 查看器。点击条目会在原页高亮对应范围；原文件和快速读取集中在原文工具中。只有存在其他成果工作时显示切换入口。
