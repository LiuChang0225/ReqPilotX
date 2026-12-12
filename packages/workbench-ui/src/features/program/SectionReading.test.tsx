import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { UiLocaleProvider } from "../../shared/i18n/locale";
import { Review } from "./ProgramReview";
import type { RecordRow } from "./program";

const title = "4.1.3 工作状态";
const subsection = "4.1.3.1 判据";
const row = (id: string, kind: string, text: string, page = 1, path = [title]): RecordRow =>
  ({ id, kind, text, page, method: "PDF", section_path: path, section: path.join(" / ") });
const child = [title, subsection];
const records = [
  row("heading", "章节", title),
  row("body", "正文", "校核上限"),
  row("subtitle", "章节", subsection, 1, child),
  { ...row("a", "表", "甲", 2, child), table: "grid", rows: [1, 1] },
  { ...row("b", "表", "乙", 2, child), table: "grid", rows: [2, 2] },
  { ...row("art", "图", "", 2, child), caption: "图一" },
  row("other", "章节", "4.1.4 附件", 2, ["4.1.4 附件"]),
] as RecordRow[];
const button = (name: string) => screen.getByRole("button", { name });
const article = (id: string) => document.querySelector<HTMLElement>('article[data-source-id="' + id + '"]')!;
const selectedRegions = () => [...document.querySelectorAll(".pv-hit[data-in-section=true]")].map((e) => e.getAttribute("data-source-id")).sort();
const loaded = (page: number) => fireEvent.load(screen.getByAltText("PDF 第 " + page + " 页"));
const tree = (name = title) => screen.getByRole("treeitem", { name });

async function setup(items = records, classified = false, accuracy?: unknown) {
  const job = {
    id: "review", name: "sample.pdf", pages: 3, phase: "ready", version: "V1", knowledge: [],
    done: 1, total: 1, message: "",
  };
  vi.stubGlobal("fetch", vi.fn(async (path: string) => {
    if (path.endsWith("/tables/grid")) return Response.json({
      page: 2, rows: 2, cols: 1, cells: ["甲", "乙"].map((text, i) => ({ row: i, col: 0, rs: 1, cs: 1, text })),
    });
    if (!path.endsWith("/items?version=V1")) throw new Error(path);
    return Response.json({
      items, accuracy, warnings: [], meta: {}, version: "V1",
      results: classified ? {body: {category: "质量", classification: "环境"}} : {},
      regions: Object.fromEntries(items.map((r, i) => [r.id, r.id === "body" ? [[0, 15, 30, 4], [0, 20, 45, 4]] : [[2, i * 8, 56, 4]]])),
    });
  }));
  render(<UiLocaleProvider>
    <Review job={job} version="V1" changeVersion={vi.fn()} onPublished={vi.fn()} />
  </UiLocaleProvider>);
  await screen.findByRole("tree");
  fireEvent.load(await screen.findByAltText(/^PDF 第 .* 页$/));
  return userEvent.setup();
}

afterEach(() => { vi.useRealTimers(); cleanup(); vi.unstubAllGlobals(); localStorage.clear(); });

it("highlights the whole section across pages and subheadings, then selects a single PDF row and returns", async () => {
  const user = await setup();
  await user.click(tree());
  expect(selectedRegions()).toEqual(["body", "body", "heading", "subtitle"]);
  expect(document.querySelectorAll("article[data-in-section=true]")).toHaveLength(5);
  expect(article("other")).toBeNull();
  expect(button("定位 heading")).toHaveAttribute("aria-pressed", "false");
  expect(button("人工复核")).toBeDisabled();
  expect(await screen.findByRole("table", { name: "第 2 页原表预览" })).toBeVisible();
  expect(document.querySelectorAll("tr[data-in-section=true]")).toHaveLength(2);
  await user.click(button("下一页"));
  loaded(2);
  expect(selectedRegions()).toEqual(["a", "art", "b"]);
  expect(tree()).toHaveAttribute("aria-current", "true");
  await user.click(button("定位 b"));
  expect(selectedRegions()).toHaveLength(0);
  expect(button("定位 b")).toHaveAttribute("aria-pressed", "true");
  expect(tree(subsection)).toHaveAttribute("aria-current", "true");
  expect(button("人工复核")).toBeEnabled();
  expect(within(article("b")).getByText("乙").closest("tr")).toHaveAttribute("aria-current", "true");
  await user.click(button("返回"));
  expect(selectedRegions()).toEqual(["a", "art", "b"]);
  expect(tree()).toHaveAttribute("aria-current", "true");
  expect(article("a")).toHaveFocus();
  await user.click(button("定位 other"));
  expect(button("定位 other")).toHaveAttribute("aria-pressed", "true");
  await user.click(button("返回"));
  expect(selectedRegions()).toEqual(["a", "art", "b"]);
  expect(screen.getByRole("link", { name: "矩阵导出" }).title).toContain("工程预审稿");
});

it("lets keyboard readers select the actual heading without reviewing an entire section", async () => {
  const user = await setup(records, true);
  await user.click(button("需求清单"));
  await user.click(tree());
  expect(button("原文条目")).toHaveAttribute("aria-current", "true");
  await user.keyboard("{Enter}");
  expect(article("heading")).toHaveFocus();
  expect(selectedRegions()).toContain("heading");
  await user.keyboard("{Enter}");
  expect(selectedRegions()).toHaveLength(0);
  expect(button("定位 heading")).toHaveAttribute("aria-pressed", "true");
  await user.click(button("返回"));
  await user.keyboard("{ArrowDown}");
  expect(button("定位 body")).toHaveAttribute("aria-pressed", "true");
  expect(button("定位 body · 2")).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("link", { name: "矩阵导出" }).title).toContain("需求主项");
});

const listRows: RecordRow[] = [
  row("title", "章节", title),
  row("lead", "正文", "根据情况选取条件"),
  { ...row("parent", "正文", "b）常温时"), list_item: { marker: "b）", path: ["b）"], depth: 1, parent_id: "lead" } },
  { ...row("one", "正文", "1) 开始采集"), list_item: { marker: "1)", path: ["b）", "1)"], depth: 2, parent_id: "parent" } },
  { ...row("two", "正文", "2) 校核量程", 2), context: "共同前文摘要",
    list_item: { marker: "2)", path: ["b）", "2)"], depth: 2, parent_id: "parent", lead_id: "lead" },
    references: [
      { id: "parent", page: 1, label: "所属状态", kind: "正文" },
      { id: "one", page: 1, label: "同组前文", kind: "正文" },
      { id: "one", page: 1, label: "同组前文", kind: "正文" },
      { id: "lead", page: 1, label: "清单引文", kind: "正文", navigation_only: true },
    ],
  },
  { ...row("note", "正文", "校核后复位", 2),
    list_item: { marker: "", path: ["b）", "2)"], depth: 2, parent_id: "two", lead_id: "lead", continuation: true },
  },
  row("legacy", "正文", "a) 无层级数据", 2),
];

it("reads hierarchy from declared parents, keeps original numbering and collapses repeated list references", async () => {
  const user = await setup(listRows);
  await user.click(tree());
  expect(article("parent")).toHaveAttribute("data-list-depth", "1");
  expect(article("two")).toHaveAttribute("data-list-depth", "2");
  expect(article("note")).toHaveAttribute("data-list-continuation", "true");
  expect(article("legacy")).not.toHaveAttribute("data-list-depth");
  expect(article("two").querySelector(".pv-body")?.textContent).toBe("2) 校核量程");
  expect(article("two")).toHaveTextContent("b）");
  expect(article("two")).not.toHaveTextContent("共同前文摘要");
  const part = within(article("two"));
  const links = part.getByRole("button", { name: "原文关联 3" });
  expect(links).toHaveAttribute("aria-expanded", "false");
  await user.click(links);
  expect(links).toHaveAttribute("aria-expanded", "true");
  expect(part.getAllByRole("button", { name: /同组前文/ })).toHaveLength(1);
  expect(part.getByRole("button", { name: /清单引文.*仅供回查/ })).toBeVisible();
  expect(article("two")).toHaveTextContent("共同前文摘要");
  await user.click(part.getByRole("button", { name: /所属状态/ }));
  expect(article("parent")).toHaveAttribute("data-focus", "true");
  await user.click(button("返回"));
  expect(article("two")).toHaveAttribute("data-in-section", "true");
  expect(article("two")).toHaveFocus();
  expect(screen.getByLabelText("跳转页码")).toHaveValue("2");
});

it("keeps nested letters and a missing parent visible after filtering without inferring a section", async () => {
  const sameLetter = { ...row("inner", "正文", "b）子项"), list_item: {
    marker: "b）", path: ["b）", "b）"], depth: 2, parent_id: "parent",
  } };
  const user = await setup([...listRows.slice(0, 3), sameLetter]);
  await user.type(screen.getByRole("searchbox"), "子项");
  expect(article("inner")).toHaveAttribute("data-list-depth", "2");
  expect(article("inner").querySelector(".pv-list-parent")).toHaveTextContent("b）");
  expect(screen.getAllByRole("treeitem")).toHaveLength(1);
  await user.click(button("原文关联 1"));
  await user.click(within(article("inner")).getByRole("button", { name: /父项.*仅供回查/ }));
  expect(article("parent")).toHaveFocus();
  await user.click(button("返回"));
  expect(screen.getByRole("searchbox")).toHaveValue("子项");
  expect(article("inner")).toHaveFocus();
});

it("follows a deliberate scroll across pages without reacting to layout shifts, table scrolling or same-page movement", async () => {
  const user = await setup();
  await user.click(tree());
  await screen.findByRole("table", { name: "第 2 页原表预览" });
  const list = screen.getByLabelText("原文内容");
  const page = () => screen.getByLabelText("跳转页码");
  const rect = (top: number, height: number) => new DOMRect(0, top, 300, height);
  Object.defineProperties(list, { scrollHeight: { value: 900 }, clientHeight: { value: 240 } });
  list.getBoundingClientRect = () => rect(0, 240);
  let first = 0;
  for (const [index, id] of ["heading", "body", "subtitle", "a", "art"].entries()) {
    article(id).getBoundingClientRect = () => rect((index - first) * 120, 120);
  }
  const scroll = (index: number) => {
    first = index;
    list.scrollTop = 120 * index;
    fireEvent.scroll(list);
  };
  vi.useFakeTimers();
  const settle = () => act(() => { vi.advanceTimersByTime(250); });
  scroll(3);
  settle();
  expect(page()).toHaveValue("1");
  fireEvent.wheel(list, { deltaY: -32 });
  scroll(1);
  settle();
  expect(article("heading")).toHaveAttribute("data-focus", "true");
  fireEvent.wheel(screen.getByRole("table"), { deltaY: 32 });
  scroll(3);
  settle();
  expect(page()).toHaveValue("1");
  fireEvent.wheel(list, { deltaY: 32 });
  scroll(3);
  settle();
  expect(page()).toHaveValue("2");
  loaded(2);
  expect(selectedRegions()).toEqual(["a", "art", "b"]);
  expect(list.scrollTop).toBe(360);
  expect(tree()).toHaveAttribute("aria-current", "true");
});

it("keeps caption anchors and strips only repeated display labels on adjacent tables and captioned crops", async () => {
  const caption = "表 1 采样条件";
  const figure = "图 1 布置";
  const user = await setup([
    row("title", "章节", title),
    row("cap", "表题", caption, 2),
    { ...row("a", "表", "甲", 2), table_caption: caption, table: "grid", rows: [1, 1] },
    { ...row("b", "表", "乙", 2), table_caption: caption, table: "grid", rows: [2, 2] },
    { ...row("illustration", "图", figure + "\n示意文字", 2), caption: figure },
    { ...row("no-caption-in-crop", "图", "测量步骤", 2), caption: "图 2 过程" },
  ]);
  expect(screen.getAllByText(caption)).toHaveLength(1);
  expect(article("a").querySelectorAll("button")).toHaveLength(1);
  await user.click(within(article("cap")).getByRole("button"));
  loaded(2);
  expect(button("定位 cap")).toHaveAttribute("aria-pressed", "true");
  await user.click(within(article("a")).getByRole("button", { name: /查看表格/ }));
  expect(await screen.findByRole("table", { name: "第 2 页原表预览" })).toBeVisible();
  expect(screen.getAllByText(caption)).toHaveLength(1);
  expect(button("定位 a")).toHaveAttribute("aria-pressed", "true");
  const crop = article("illustration");
  expect(crop.querySelector(".pv-inline-figure b")).toBeNull();
  expect(crop.querySelector("details")).toHaveTextContent(figure);
  expect(article("no-caption-in-crop").querySelector(".pv-inline-figure b")).toHaveTextContent("图 2 过程");
  fireEvent.error(within(crop).getByRole("img"));
  expect(crop.querySelector(".pv-inline-figure b")).toHaveTextContent(figure);
  await user.selectOptions(screen.getByLabelText("筛选条目"), "表");
  expect(article("cap")).toBeNull();
  expect(within(article("a")).getByText(caption)).toBeVisible();
});

it("highlights all cover, contents, and foreword items but stops at the first body section", async () => {
  const user = await setup([
    row("a", "封面", "标准代号", 1, ["封面"]),
    row("b", "封面", "发布日", 1, ["封面"]),
    row("c", "目录", "首条索引", 1, ["目录"]),
    row("d", "目录", "次条索引", 1, ["目录"]),
    row("e", "前言", "前言", 1, ["前言"]),
    row("f", "正文", "引用说明", 1, ["前言"]),
    row("g", "正文", "修订记录", 2, ["前言"]),
    row("h", "章节", "1 范围", 2, ["1 范围"]),
  ]);
  for (const [name, ids] of [["封面", ["a", "b"]], ["目录", ["c", "d"]], ["前言", ["e", "f"]]] as const) {
    await user.click(tree(name));
    loaded(1);
    expect(selectedRegions()).toEqual(ids);
    for (const id of ids) expect(article(id)).toHaveAttribute("data-in-section","true");
  }
  await user.click(button("下一页"));
  loaded(2);
  expect(selectedRegions()).toEqual(["g"]);
  expect(article("h")).toBeNull();
  await user.click(button("定位 g"));
  expect(selectedRegions()).toEqual([]);
  await user.click(button("返回"));
  expect(selectedRegions()).toEqual(["g"]);
});

it("distinguishes linked text from independent decisions and lists each check for the selected section", async () => {
  const checks = ["取值与初值", "发生变化时迭代", "联动复位"].map((point, i) => ({
    id: "R" + i, page: 1, section: "4.1.3", type: "requirement", status: "partial",
    source_ids: ["body"], tags: ["误合"], reason: "共用一条记录", review_point: point,
  }));
  const user = await setup(records, false, {
    summary: { expected: 4, complete: 1, linked: 4, shared_checks: 3, shared_sources: 1, recall: 0.25, partial: 3, missing: 0,
      source: { units: 2, items: 3, restored: 2, segmented: 1, restoration: 1, split_recall: 0.5, split_precision: 1 / 3 } },
    checks: [
      { id:"S1", page:1, type:"source", section:"4.1.3", source_ids:["body"], status:"complete", tags:[], reason:"本段完整" },
      { id:"S2", page:2, type:"source", section:"4.1.4", source_ids:["other"], status:"partial", tags:["拆分偏差"], reason:"本段多拆" },
      ...checks,{ ...checks[0], id:"R3", source_ids:["other"], status:"complete", tags:[], review_point:"下一节" }],
  });
  const modal = document.querySelector<HTMLDialogElement>("dialog.pv-checks")!;
  modal.showModal = () => { modal.open = true; };
  modal.close = () => { modal.open = false; };
  await user.click(tree());
  expect(button("开发核对")).not.toHaveTextContent("1/4");
  await user.click(button("开发核对"));
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent("原文还原率100.00%");
  expect(dialog).toHaveTextContent("拆分召回率50.00%");
  expect(dialog).toHaveTextContent("拆分精确率33.33%");
  expect(dialog).toHaveTextContent("本段完整");
  expect(dialog).not.toHaveTextContent("联动复位");
  expect(button("本节关联 1")).toHaveAttribute("aria-pressed","true");
  await user.click(button("需求参考"));
  expect(dialog).not.toHaveTextContent("95%");
  expect(dialog).toHaveTextContent("已关联核对点4/4");
  expect(dialog).toHaveTextContent("可独立评审1/4");
  expect(dialog).toHaveTextContent("缺少原文0");
  expect(dialog).toHaveTextContent("3 个核对点共用 1 条原文");
  expect(button("本节关联 3")).toHaveAttribute("aria-pressed","true");
  expect(dialog).not.toHaveTextContent("下一节");
  await user.click(button("全部 4"));
  expect(dialog).toHaveTextContent("下一节");
  await user.click(within(dialog).getByText("联动复位"));
  expect(article("body")).toHaveAttribute("data-focus", "true");
});
