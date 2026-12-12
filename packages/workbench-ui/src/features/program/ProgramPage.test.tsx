import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ProgramPage } from "./ProgramPage";

beforeEach(() => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.setAttribute("open", ""); } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.removeAttribute("open"); } },
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const tasks = "/api/v3/tasks";
const id = "a".repeat(32);
const base = tasks + "/" + id;
const v1 = "1".repeat(32);
const v2 = "2".repeat(32);
const ready = {
  id, name: "source.pdf", phase: "ready", message: "拆解完成", knowledge: [],
  version: v1, versions: [v1], pages: 2, items: 2, warnings: 0, done: 1, total: 1,
};
const primary = { id: "SRC-00001", page: 1, kind: "表", method: "PDF", section: "输入", text: "最大电压" };
const continuation = {
  ...primary, id: "SRC-00002", page: 2, text: "24 V", continuation_of: primary.id,
};
const original = { items: [primary, continuation], results: {}, warnings: [], meta: {} };
const button = (name: string) => screen.getByRole("button", { name });

it("uploads locally, links the physical page, and publishes a master review to the matching Excel version", async () => {
  const user = userEvent.setup();
  let uploaded = false;
  let saved = false;
  const assessment = { decision: "待澄清", note: "核对 24 V 的适用范围" };
  const reviewed = { ...original, version: v2, reviews: { [primary.id]: assessment } };
  const request = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === tasks && init?.method === "POST") {
      uploaded = true;
      return Response.json(ready);
    }
    if (path === tasks) return Response.json(!uploaded ? [] : [
      saved ? { ...ready, versions: [v1, v2], version: v2 } : ready,
    ]);
    if (path === base + "/items?version=" + v1) return Response.json(original);
    if (path === base + "/items?version=" + v2) return Response.json(reviewed);
    if (path === base + "/review") {
      saved = true;
      return Response.json(reviewed);
    }
    throw new Error(path);
  });
  vi.stubGlobal("fetch", request);
  render(<ProgramPage />);
  await user.click(await screen.findByRole("button", { name: "上传 PDF" }));
  await user.upload(screen.getByLabelText("客户 PDF"), new File(["%PDF-"], "source.pdf", { type: "application/pdf" }));
  await user.click(button("开始拆解"));
  await screen.findByText("最大电压");
  const upload = request.mock.calls.find(([path, init]) => path === tasks && init?.method === "POST");
  expect(((upload?.[1]?.body as FormData).get("pdf") as File).name).toBe("source.pdf");
  expect(button("未分类 1")).toBeEnabled();
  await user.click(screen.getByText("24 V"));
  expect(screen.getByRole("img", { hidden: true })).toHaveAttribute("src", base + "/page/2?item=SRC-00002");
  await user.click(button("人工复核"));
  const editor = within(screen.getByRole("dialog", { name: "人工复核" }));
  await user.selectOptions(editor.getByLabelText("工程师决定"), assessment.decision);
  await user.type(editor.getByLabelText("复核备注"), assessment.note);
  await user.click(editor.getByRole("button", { name: "保存复核" }));
  await screen.findByText("已保存复核 · V2");
  const submission = request.mock.calls.find(([path]) => path === base + "/review");
  expect(JSON.parse(String(submission?.[1]?.body))).toEqual({ version: v1, id: primary.id, ...assessment });
  expect(screen.getAllByText(assessment.note)).toHaveLength(2);
  expect(screen.getByRole("img", { hidden: true })).toHaveAttribute("src", base + "/page/2?item=SRC-00002");
  expect(screen.getByRole("link", { name: "导出 Excel" })).toHaveAttribute("href", base + "/excel?version=" + v2);
  await user.selectOptions(screen.getByLabelText("交付版本"), v1);
  await screen.findByText("历史版本只读");
  expect(screen.queryByRole("button", { name: "人工复核" })).not.toBeInTheDocument();
  expect(screen.queryByText(assessment.note)).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "导出 Excel" })).toHaveAttribute("href", base + "/excel?version=" + v1);
  expect(request.mock.calls.some(([path]) => path.endsWith("/run") || path.endsWith("/test"))).toBe(false);
});

it("waits for online confirmation, keeps the key in memory and filters insufficient evidence by primary item", async () => {
  const user = userEvent.setup();
  const job = { ...ready, knowledge: [{ name: "data.txt" }] };
  let confirmed = false;
  const request = vi.fn(async (path: string) => {
    if (path === tasks) return Response.json([confirmed ? { ...job, phase: "done", version: v2, versions: [v1, v2] } : job]);
    if (path === base + "/items?version=" + v1) return Response.json(original);
    if (path === base + "/run") {
      confirmed = true;
      return Response.json({ ...job, phase: "queued" });
    }
    if (path === base + "/items?version=" + v2) return Response.json({
      ...original, meta: { model: "m1", analysis_model: "m2" },
      results: { [primary.id]: { category: "质量", classification: "性能", status: "证据不足", analysis: "未找到适用条款" } },
    });
    throw new Error(path);
  });
  vi.stubGlobal("fetch", request);
  render(<ProgramPage />);
  await user.click(await screen.findByRole("button", { name: "分类与分析" }));
  await user.type(screen.getByLabelText("API Key"), "memory-only-test");
  await user.click(button("保存并继续"));
  expect(screen.getByRole("dialog", { name: "确认在线处理" })).toHaveTextContent("data.txt");
  expect(confirmed).toBe(false);
  expect(localStorage.getItem("reqpilotx-v3-model")).not.toContain("memory-only-test");
  await user.click(button("确认运行"));
  await user.click(await screen.findByRole("button", { name: "证据不足 1" }));
  expect(screen.getByLabelText("筛选条目")).toHaveValue("证据不足");
  expect(screen.getAllByText("未找到适用条款")).toHaveLength(2);
  expect(screen.getByRole("link", { name: "导出 Excel" })).toHaveAttribute("href", base + "/excel?version=" + v2);
});

it("keeps the review draft after a save conflict and continues to export the old version", async () => {
  const user = userEvent.setup();
  vi.stubGlobal("fetch", async (path: string) => {
    if (path === tasks) return Response.json([ready]);
    if (path === base + "/items?version=" + v1) return Response.json(original);
    if (path === base + "/review") return Response.json({ detail: "版本已改变" }, { status: 409 });
    throw new Error(path);
  });
  render(<ProgramPage />);
  await user.click(await screen.findByRole("button", { name: "人工复核" }));
  await user.type(screen.getByLabelText("复核备注"), "保留这条意见");
  await user.click(button("保存复核"));
  expect(await screen.findByRole("alert")).toHaveTextContent("版本已改变");
  expect(screen.getByLabelText("复核备注")).toHaveValue("保留这条意见");
  await user.click(button("关闭"));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(screen.getByRole("link", { name: "导出 Excel" })).toHaveAttribute("href", base + "/excel?version=" + v1);
});

it("pauses a local extraction and resumes it without any model credentials", async () => {
  const user = userEvent.setup();
  let phase = "extracting";
  const inProgress = () => ({
    id, name: ready.name, phase, knowledge: [], done: 1, total: 2,
    message: phase === "paused" ? "已停止" : "原文捕获 · 1/2",
  });
  const request = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === tasks) return Response.json([phase === "ready" ? ready : inProgress()]);
    if (path === base + "/stop" && init?.method === "POST") {
      phase = "paused";
      return Response.json({ ok: true });
    }
    if (path === base + "/run" && init?.method === "POST") {
      phase = "ready";
      return Response.json(ready);
    }
    if (path === base + "/items?version=" + v1) return Response.json(original);
    throw new Error(path);
  });
  vi.stubGlobal("fetch", request);
  render(<ProgramPage />);
  await user.click(await screen.findByRole("button", { name: "暂停任务" }));
  await user.click(await screen.findByRole("button", { name: "继续拆解" }));
  await screen.findByText("最大电压");
  const resume = request.mock.calls.find(([path]) => path === base + "/run");
  expect(JSON.parse(String(resume?.[1]?.body))).toEqual({});
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("loads the original grid on demand, restores merged cells and leaves the selected row in place", async () => {
  const user = userEvent.setup();
  const table = "T-001";
  const request = vi.fn(async (path: string) => {
    if (path === tasks) return Response.json([ready]);
    if (path === base + "/items?version=" + v1) return Response.json({
      ...original, items: [primary, { ...continuation, table, rows: [3, 3] }],
    });
    if (path === base + "/tables/" + table) return Response.json({
      page: 2, rows: 3, cols: 3, continues: true,
      cells: [
        { row: 0, col: 0, rs: 1, cs: 3, text: "工作条件" },
        { row: 1, col: 0, rs: 2, cs: 1, text: "温度" },
        { row: 1, col: 1, rs: 1, cs: 2, text: "储存" },
        { row: 2, col: 2, rs: 1, cs: 1, text: "运行" },
      ],
    });
    throw new Error(path);
  });
  vi.stubGlobal("fetch", request);
  render(<ProgramPage />);
  const open = await screen.findByRole("button", { name: "原表 · 第 2 页" });
  expect(request.mock.calls.some(([path]) => path.includes("/tables/"))).toBe(false);
  await user.click(open);
  await user.click(await screen.findByRole("button", { name: "查看原表" }));
  const grid = await screen.findByRole("table", { name: "第 2 页原表" });
  expect(within(grid).getByText("工作条件")).toHaveAttribute("colspan", "3");
  expect(within(grid).getByText("温度")).toHaveAttribute("rowspan", "2");
  const selected = within(grid).getByText("运行").closest("tr")!;
  expect(selected).toHaveAttribute("aria-current", "true");
  expect(selected.children[1].textContent).toBe("");
  await user.click(button("关闭原表"));
  expect(button("原表 · 第 2 页")).toHaveAttribute("aria-pressed", "true");
  expect(request.mock.calls.filter(([path]) => path.includes("/tables/"))).toHaveLength(1);
  expect(screen.getByRole("img", { hidden: true })).toHaveAttribute("src", base + "/page/2?item=SRC-00002");
});

const firstTitle = "1 安装";
const childTitle = "1.1 支架";
function source(id: string, kind: string, text: string, page: number, section_path: string[] = []) {
  return { id, kind, text, page, section_path, section: section_path.join(" / "), method: "PDF" };
}
const sample = [
  source("front", "封面", "工程样件", 1),
  source("stamp", "封面", "内部评审稿", 1),
  source("index", "目录", "章节索引", 2),
  source("start", "章节", firstTitle, 3, [firstTitle]),
  source("child", "章节", childTitle, 3, [firstTitle, childTitle]),
  {
    ...source("target", "正文", "支架示意详见图一。", 3, [firstTitle, childTitle]),
    references: [
      { kind: "图", id: "drawing", page: 4, label: "图一" },
      { kind: "表", id: "", page: null, label: "表十" },
    ],
  },
  { ...source("drawing", "图", "尺寸标注", 4, [firstTitle, childTitle]), caption: "图一　装配示意" },
  {
    ...source("load", "表", "压力 | 载荷", 5, [firstTitle, childTitle]),
    table: "gridA", logical_table: "gridA", table_caption: "表一 载荷条件", rows: [2, 2],
  },
  {
    ...source("stress", "表", "静载 | 动载", 6, [firstTitle, childTitle]),
    table: "gridB", logical_table: "gridA", table_caption: "表一 载荷条件", rows: [1, 1],
    previous_table: "gridA", header_from: "gridA", header_rows: [1, 1], shared_context: "室温下读取",
    shared_notes: [{ id: "note", text: "两次读数取均值", page: 6, rows: [2, 2], table: "gridB" }],
  },
  source("note", "表注", "两次读数取均值", 6, [firstTitle, childTitle]),
];
function setupDocument(classified = false) {
  const request = vi.fn(async (path: string) => {
    if (path === tasks) return Response.json([{ ...ready, pages: 7, items: sample.length }]);
    if (path === base + "/items?version=" + v1) return Response.json({
      items: sample, warnings: [[6, "gridB · 复核载荷"]], excluded: [[7, "空白页"]],
      meta: classified ? { model: "first", analysis_model: "second" } : {},
      results: classified ? {
        child: { category: "非需求", classification: "标题" },
        target: { category: "约束", classification: "明确限制", status: "证据不足", analysis: "资料未覆盖" },
      } : {},
    });
    if (path === base + "/tables/gridA") return Response.json({
      page: 5, rows: 2, cols: 2, header_rows: [1, 1],
      cells: [
        { row: 0, col: 0, rs: 1, cs: 1, text: "名称" },
        { row: 0, col: 1, rs: 1, cs: 1, text: "量值" },
        { row: 1, col: 0, rs: 1, cs: 1, text: "压力" },
      ],
    });
    if (path === base + "/tables/gridB") return Response.json({
      page: 6, rows: 1, cols: 2, header_from: "gridA", continues: true,
      cells: [
        { row: 0, col: 0, rs: 1, cs: 1, text: "Fmax", script: { kind: "subscript", start: 1, end: 4 } },
        { row: 0, col: 1, rs: 1, cs: 1, text: "12 N" },
      ],
    });
    throw new Error(path);
  });
  vi.stubGlobal("fetch", request);
  render(<ProgramPage />);
  return request;
}

it("separates cover and contents, navigates saved sections and never starts a model while reading", async () => {
  const user = userEvent.setup();
  const request = setupDocument();
  const tree = within(await screen.findByRole("complementary", { name: "原文导航" }));
  expect(button("需求清单")).toBeDisabled();
  expect(button("知识分析")).toBeDisabled();
  expect(screen.getByLabelText("跳转页码")).toHaveValue("3");
  await user.click(tree.getByText("封面"));
  expect(screen.getByLabelText("跳转页码")).toHaveValue("1");
  expect(screen.getByText("内部评审稿")).toBeVisible();
  expect(screen.queryByText("章节索引")).not.toBeInTheDocument();
  await user.click(tree.getByText("目录"));
  expect(screen.getByLabelText("跳转页码")).toHaveValue("2");
  expect(screen.getByText("章节索引")).toBeVisible();
  await user.click(button("收起 " + firstTitle));
  expect(tree.queryByText(childTitle)).not.toBeInTheDocument();
  await user.click(button("展开 " + firstTitle));
  await user.click(tree.getByText(childTitle));
  await user.click(button("文档结构"));
  expect(screen.getByRole("region", { name: "文档结构概览" })).toHaveTextContent(childTitle);
  await user.click(button("原文条目"));
  await user.click(button("图一 · 第 4 页"));
  expect(screen.getByLabelText("跳转页码")).toHaveValue("4");
  expect(screen.getByAltText("图 · 第 4 页")).toHaveAttribute("src", base + "/crop/drawing");
  await user.click(button("返回"));
  expect(screen.getByAltText("PDF 第 3 页")).toHaveAttribute("src", base + "/page/3?item=target");
  expect(screen.getByText("表十 · 待定位")).toBeVisible();
  const page = screen.getByLabelText("跳转页码");
  await user.clear(page);
  await user.type(page, "7{Enter}");
  expect(screen.getByAltText("PDF 第 7 页")).toHaveAttribute("src", base + "/page/7");
  await user.click(button("文档任务"));
  expect(screen.getByRole("dialog", { name: "文档任务" })).toBeVisible();
  await user.click(button("关闭"));
  await user.click(button("收起导航"));
  await user.click(button("原件对照"));
  expect(screen.queryByLabelText("跳转页码")).not.toBeInTheDocument();
  await user.click(button("原件对照"));
  expect(screen.getByLabelText("跳转页码")).toHaveValue("7");
  expect(request.mock.calls.some(([path]) => path.endsWith("/run") || path.endsWith("/test"))).toBe(false);
});

it("groups physical grids, restores explicit column headers and renders shared conditions and scripts", async () => {
  const user = userEvent.setup();
  setupDocument();
  await user.click(await screen.findByRole("button", { name: "图表 2" }));
  const tree = within(screen.getByRole("complementary", { name: "原文导航" }));
  expect(tree.getAllByText("表一 载荷条件")).toHaveLength(1);
  await user.click(tree.getByRole("button", { name: "第 6 页" }));
  const preview = await screen.findByRole("table", { name: "第 6 页原表预览" });
  expect(preview).toHaveTextContent("量值");
  expect(screen.getByText("沿用第 5 页表头")).toBeVisible();
  expect(preview.querySelector('tr[aria-current="true"]')).not.toHaveAttribute("data-header");
  expect(preview.querySelector("sub")).toHaveTextContent("max");
  expect(screen.getByText(/室温下读取/)).toBeVisible();
  expect(screen.queryByText(/静载 \| 动载/)).not.toBeInTheDocument();
  expect(screen.queryByText(/gridA|gridB/)).not.toBeInTheDocument();
  await user.click(screen.getByText("第 6 页表注"));
  expect(screen.getByAltText("PDF 第 6 页")).toHaveAttribute("src", base + "/page/6?item=note");
  await user.click(button("复核提示 1"));
  await user.click(screen.getByText(/复核载荷/));
  expect(screen.getByAltText("PDF 第 6 页")).toHaveAttribute("src", base + "/page/6?item=stress");
});

it("keeps the true requirement and PDF focus across all four views, excluding undecided rows", async () => {
  const user = userEvent.setup();
  setupDocument(true);
  await user.click(await screen.findByText("支架示意详见图一。"));
  for (const stage of ["文档结构", "原文条目", "需求清单", "知识分析"]) {
    await user.click(button(stage));
    expect(screen.getByAltText("PDF 第 3 页")).toHaveAttribute("src", base + "/page/3?item=target");
  }
  expect(screen.getByText("资料未覆盖")).toBeVisible();
  expect(screen.queryByText("内部评审稿")).not.toBeInTheDocument();
  expect(screen.queryByText("两次读数取均值")).not.toBeInTheDocument();
});

it("presents full-width section headings, clauses, original figures and independent headers in their source table", async () => {
  const user = userEvent.setup();
  const row = (id: string, text: string, number: number, table_role: string) => ({
    ...source(id, "表", text, 1, ["安装条件"]), table_role, table: "grid", rows: [number, number],
    table_caption: "试验核对表",
  });
  const parts = [
    row("head", "固定方式", 1, "section"),
    row("body", "逐次记录紧固位置。", 2, "section_content"),
    row("sketch", "", 3, "section_figure"),
    row("header", "参考点 | 偏差", 4, "header"),
  ];
  const request = vi.fn(async (path: string) => {
    if (path === tasks) return Response.json([ready]);
    if (path === base + "/items?version=" + v1) return Response.json({ ...original, items: parts });
    if (path === base + "/tables/grid") return Response.json({
      page: 1, rows: 4, cols: 2, header_rows: [4, 4], cells: [
        { row: 0, col: 0, rs: 1, cs: 2, text: "固定方式" },
        { row: 1, col: 0, rs: 1, cs: 2, text: "逐次记录紧固位置。" },
        { row: 3, col: 0, rs: 1, cs: 1, text: "参考点" },
        { row: 3, col: 1, rs: 1, cs: 1, text: "偏差" },
      ],
    });
    throw new Error(path);
  });
  vi.stubGlobal("fetch", request);
  render(<ProgramPage />);
  expect(await screen.findByText("固定方式")).toBeVisible();
  await user.click(screen.getByText("逐次记录紧固位置。"));
  expect(screen.getByText("表内条款 · 第 2 行")).toBeVisible();
  const figure = screen.getByAltText("表内图示 · 第 1 页");
  expect(figure).toHaveAttribute("src", base + "/crop/sketch");
  await user.click(figure);
  expect(screen.getByText("表内图示 · 第 3 行")).toBeVisible();
  expect(request.mock.calls.some(([url]) => url.includes("/tables/"))).toBe(false);
  await user.click(button("查看原表"));
  const originalGrid = await screen.findByRole("table", { name: "第 1 页原表" });
  expect(originalGrid.querySelector('tr[aria-current="true"] th')).toHaveTextContent("3");
  await user.click(button("关闭原表"));
  await user.click(button("试验核对表 · 独立表头"));
  expect(await screen.findByText("参考点")).toBeVisible();
  expect(screen.queryByText("参考点 | 偏差")).not.toBeInTheDocument();
  expect(screen.getByAltText("PDF 第 1 页")).toHaveAttribute("src", base + "/page/1?item=header");
});

it("follows a preceding table tail forward to its true main item and applies its own header and all script spans", async () => {
  const user = userEvent.setup();
  const before = {
    ...primary, table: "a", rows: [1, 1], logical_table: "a", continuation_of: "main", continuation_side: "before",
  };
  const main = {
    ...continuation, id: "main", table: "b", rows: [3, 3], logical_table: "a",
    continuation_of: undefined, previous_table: "a", header_rows: [2, 2],
  };
  const request = vi.fn(async (path: string) => {
    if (path === tasks) return Response.json([ready]);
    if (path === base + "/items?version=" + v1) return Response.json({ ...original, items: [before, main] });
    if (path === base + "/tables/a") return Response.json({
      page: 1, rows: 1, cols: 1, cells: [{ row: 0, col: 0, rs: 1, cs: 1, text: "前置条件" }],
    });
    if (path === base + "/tables/b") return Response.json({
      page: 2, rows: 3, cols: 1, header_rows: [1, 1], header_bands: [[1, 1], [2, 2]],
      cells: [
        { row: 0, col: 0, rs: 1, cs: 1, text: "第一组" },
        { row: 1, col: 0, rs: 1, cs: 1, text: "第二组" },
        { row: 2, col: 0, rs: 1, cs: 1, text: "Tmin, Tmax",
          scripts: [{ kind: "subscript", start: 1, end: 4 }, { kind: "subscript", start: 7, end: 10 }] },
      ],
    });
    throw new Error(path);
  });
  vi.stubGlobal("fetch", request);
  render(<ProgramPage />);
  await user.click(await screen.findByRole("button", { name: "归属次页 · 第 2 页" }));
  const preview = await screen.findByRole("table", { name: "第 2 页原表预览" });
  expect(screen.getByAltText("PDF 第 2 页")).toHaveAttribute("src", base + "/page/2?item=main");
  expect(screen.getByText("适用表头 · 第 2 行")).toBeVisible();
  expect(preview.querySelector('tr[data-header="true"]')).toHaveTextContent("第二组");
  expect(Array.from(preview.querySelectorAll("sub"), (node) => node.textContent)).toEqual(["min", "max"]);
  await user.click(button("前页表尾 · 第 1 页"));
  expect(screen.getByAltText("PDF 第 1 页")).toHaveAttribute("src", base + "/page/1?item=SRC-00001");
  await user.click(button("人工复核"));
  expect(screen.getByRole("dialog", { name: "人工复核" })).toHaveTextContent("表尾归属次页");
});

it("refuses to pair records from a different revision with the requested workbook", async () => {
  vi.stubGlobal("fetch", async (path: string) => {
    if (path === tasks) return Response.json([ready]);
    if (path === base + "/items?version=" + v1) return Response.json({ ...original, version: v2 });
    throw new Error(path);
  });
  render(<ProgramPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("条目版本与所选版本不一致");
  expect(screen.queryByRole("link", { name: "导出 Excel" })).not.toBeInTheDocument();
});

it("follows an exact parameter reference in both directions alongside the general table link", async () => {
  const user = userEvent.setup();
  const link = { kind: "表", label: "表二", page: 2 };
  const detail = { parameter: "T_hold", span: [3, 9] };
  const body = {
    ...source("line", "正文", "🔎按 T_hold 检查。", 1),
    references: [{ ...link, id: "first" }, { ...link, id: "second", ...detail }],
  };
  const common = { table: "part2", logical_table: "part1", table_caption: "表二 时间" };
  const first = { ...source("first", "表", "初值", 2), ...common, rows: [1, 1] };
  const second = {
    ...source("second", "表", "稳定时间", 2), ...common, rows: [2, 2],
    references: [{ kind: "正文", label: "正文", id: body.id, page: 1, ...detail }],
  };
  vi.stubGlobal("fetch", async (path: string) => {
    if (path === tasks) return Response.json([ready]);
    if (path === base + "/items?version=" + v1)
      return Response.json({ ...original, items: [body, first, second] });
    if (path === base + "/tables/part2") return Response.json({
      page: 2, rows: 2, cols: 1, cells: [
        { row: 0, col: 0, rs: 1, cs: 1, text: "初值" },
        { row: 1, col: 0, rs: 1, cs: 1, text: "稳定时间" },
      ],
    });
    throw new Error(path);
  });
  render(<ProgramPage />);
  const mark = await screen.findByText("T_hold", { selector: "mark" });
  expect(mark.parentElement?.textContent).toBe(body.text);
  expect(button("表二 · 第 2 页")).toBeVisible();
  await user.click(button("表二 · T_hold · 第 2 页"));
  expect((await screen.findByText("稳定时间")).closest("tr")).toHaveAttribute("aria-current", "true");
  expect(screen.getByAltText("PDF 第 2 页")).toHaveAttribute("src", base + "/page/2?item=second");
  await user.click(button("正文 · T_hold · 第 1 页"));
  expect(screen.getByAltText("PDF 第 1 页")).toHaveAttribute("src", base + "/page/1?item=line");
  await user.click(button("返回"));
  expect(screen.getByAltText("PDF 第 2 页")).toHaveAttribute("src", base + "/page/2?item=second");
});
