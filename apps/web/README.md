# Web shell

Owns page routing, DOM startup and Vite environment configuration. Business UI
comes from `@reqpilotx/workbench-ui`; no business source is copied here.

From the repository root: `npm ci`, `npm run dev`, `npm run build`.
`REQPILOT_API_ORIGIN` selects the development proxy. Production output is
`apps/web/dist`; pass its absolute path as `REQPILOT_FRONTEND_DIR` to the server.
Routes and source/work/revision semantics remain unchanged.

## 界面语言

工作台和产品说明页的顶栏提供中文与 English 切换。浏览器会记住选择，同源原文预览沿用当前语言。切换只改变应用界面，客户原文、项目名称、Agent 输出和既有版本按原样显示。
