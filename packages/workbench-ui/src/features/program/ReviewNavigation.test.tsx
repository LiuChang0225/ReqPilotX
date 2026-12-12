import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { UiLocaleProvider } from "../../shared/i18n/locale";
import { Review } from "./ProgramReview";
import type { RecordRow } from "./program";

// The PDF renderer owns page-space hit testing. This suite starts from its public selection event.
vi.mock("./ReviewTools", () => ({
  PdfPane: ({ page, id, items, onSelect }: {
    page: number; id?: string; items: RecordRow[]; onSelect: (id: string) => void;
  }) => (
    <div className="pv-doc">
      <output data-testid="pdf" data-page={page}>{id}</output>
      {items?.map((r) => <button key={r.id} onClick={() => onSelect(r.id)}>PDF {r.id}</button>)}
    </div>
  ),
  ReviewDialog: () => null,
}));

const job = {
  id: "task", name: "sample.pdf", items: 6, pages: 3, version: "a", phase: "ready",
  knowledge: [], message: "", done: 1, total: 1, versions: ["a", "b"],
};
const row = (id: string, kind: string, text: string, page: number, section_path: string[]) =>
  ({ id, kind, text, page, method: "PDF", section_path, section: section_path.join(" / ") });
const items = [
  row("a", "章节", "1 总则", 1, ["1 总则"]),
  row("b", "章节", "1.1 条件", 1, ["1 总则", "1.1 条件"]),
  row("c", "正文", "校核压力", 1, ["1 总则", "1.1 条件", "1.1.1"]),
  row("d", "正文", "校核时间", 2, ["1 总则", "1.1 条件", "1.1.1"]),
  row("e", "章节", "2 样品", 3, ["2 样品"]),
  row("f", "正文", "原件编号", 3, ["2 样品"]),
];
const demand = { category: "质量", classification: "判据", status: "符合", analysis: "符合要求" };
function setup(initialItemId?: string, records: RecordRow[] = items, offline = false, initialPage?: number) {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({
    items: records, warnings: [], meta: {}, results: { c: demand, d: demand }, version: "a",
  })));
  render(<UiLocaleProvider>
    <Review job={offline ? { ...job, offline, versions: ["a"] } : job} initialItemId={initialItemId} initialPage={initialPage}
      version="a" changeVersion={vi.fn()} onPublished={vi.fn()} />
  </UiLocaleProvider>);
  return userEvent.setup();
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear(); });

const treeItem = (name: string) => screen.getByRole("treeitem", { name });
const pdf = () => screen.getByTestId("pdf").textContent;
const active = () => document.querySelector('[data-focus="true"]');

it("uses the release tree shortcuts, follows visible rows and transfers focus on Enter", async () => {
  const user = setup();
  await screen.findByRole("tree");
  await user.click(treeItem("1 总则"));
  await user.keyboard("{Shift>}{ArrowLeft}{/Shift}");
  expect(screen.getAllByRole("treeitem")).toHaveLength(2);
  await user.keyboard("{ArrowRight}");
  expect(screen.getAllByRole("treeitem")).toHaveLength(3);
  await user.keyboard("{Shift>}{ArrowRight}{/Shift}{ArrowRight}");
  expect(treeItem("1.1 条件")).toHaveFocus();
  expect(pdf()).toBe("b");
  await user.keyboard("{ArrowDown}");
  expect(treeItem("1.1.1")).toHaveFocus();
  expect(pdf()).toBe("c");
  await user.keyboard("{ArrowLeft}");
  expect(treeItem("1.1 条件")).toHaveFocus();
  await user.keyboard("{ArrowLeft}{ArrowDown}");
  expect(treeItem("2 样品")).toHaveFocus();
  await user.keyboard("{Home}");
  expect(treeItem("1 总则")).toHaveFocus();
  await user.keyboard("{End}{ArrowUp}{Enter}");
  expect(pdf()).toBe("b");
  expect(active()).toHaveFocus();
  expect(screen.getByRole("button", { name: "原文条目" })).toHaveAttribute("aria-current", "true");
});

it("keeps the drawer available during keyboard preview and only dismisses it on confirmation", async () => {
  vi.stubGlobal("innerWidth", 800);
  const user = setup();
  await user.click(await screen.findByRole("button", { name: "展开文档结构" }));
  await user.keyboard("{ArrowDown}");
  expect(treeItem("1 总则")).toHaveFocus();
  await user.keyboard("{ArrowDown}{ArrowRight}");
  expect(treeItem("1.1.1")).toHaveFocus();
  expect(pdf()).toBe("c");
  await user.keyboard("{Enter}");
  expect(screen.getByRole("button", { name: "展开文档结构" })).toHaveAttribute("aria-expanded", "false");
  expect(active()).toHaveFocus();
});

it("keeps a matching PDF pick in analysis, restores it after out-of-scope navigation and never invokes a model", async () => {
  const user = setup("c");
  await screen.findByRole("tree");
  expect(pdf()).toBe("c");
  await user.click(treeItem("1.1.1"));
  const analysis = screen.getByRole("button", { name: "需求分析" });
  await user.click(analysis);
  const stages = screen.getByRole("navigation", { name: "阶段成果" });
  expect(within(stages).getAllByRole("button")).toHaveLength(3);
  const download = within(stages).getByRole("link", { name: "矩阵导出" });
  expect(analysis.nextElementSibling).toBe(download);
  expect(download).toHaveAttribute("href", "/api/v3/tasks/task/excel?version=a");
  expect(download).toHaveAttribute("download", "sample-需求矩阵.xlsx");
  await user.type(screen.getByRole("searchbox"), "校核");
  await user.click(screen.getByText("PDF d"));
  expect(analysis).toHaveAttribute("aria-current", "true");
  expect(screen.getByRole("searchbox")).toHaveValue("校核");
  expect(active()).toHaveTextContent("校核时间");
  await user.click(screen.getByText("PDF f"));
  expect(screen.getByRole("button", { name: "原文条目" })).toHaveAttribute("aria-current", "true");
  expect(treeItem("2 样品")).toHaveAttribute("aria-current", "true");
  expect(active()).toHaveTextContent("原件编号");
  await user.click(screen.getByRole("button", { name: "返回" }));
  expect(pdf()).toBe("d");
  expect(analysis).toHaveAttribute("aria-current", "true");
  expect(screen.getByRole("searchbox")).toHaveValue("校核");
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("moves through source rows across pagination without intercepting editing keys", async () => {
  const sample = Array.from({ length: 53 }, (_, i) => row("n" + i, "正文", "记录" + i, i < 50 ? 1 : 2, ["1 总则"]));
  const user = setup("n49", sample);
  await user.click(await screen.findByText("记录49"));
  await user.keyboard("{ArrowDown}");
  expect(pdf()).toBe("n50");
  expect(active()).toHaveFocus();
  await user.keyboard("{End}{ArrowUp}");
  expect(pdf()).toBe("n51");
  await user.keyboard("{Home}");
  expect(pdf()).toBe("n0");
  await user.type(screen.getByRole("searchbox"), "记录{End}{ArrowDown}");
  expect(pdf()).toBe("n0");
  expect(screen.getByRole("searchbox")).toHaveValue("记录");
});

it("translates controls and categories without altering customer text or backend filter values", async () => {
  localStorage.setItem("reqx-language", "en-US");
  const user = setup("d");
  await screen.findByRole("complementary", { name: "Document structure" });
  expect(screen.getByRole("link", { name: "Export matrix" })).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Requirements analysis" }));
  const filter = screen.getByRole("combobox", { name: "Filter items" });
  await user.selectOptions(filter, "Quality");
  expect(filter).toHaveValue("质量");
  expect(active()).toHaveTextContent("校核时间");
  expect(active()).toHaveTextContent("Quality");
  expect(treeItem("1.1.1")).toHaveAttribute("aria-current", "true");
});

it("leaves the matrix downloadable in a fixed offline snapshot but disables changes", async () => {
  setup("c", items, true);
  const edit = await screen.findByRole("button", { name: "人工复核" });
  expect(edit).toBeDisabled();
  expect(edit.title).toMatch(/离线页只读/);
  expect(screen.getByRole("combobox", { name: "交付版本" })).toBeDisabled();
  expect(screen.getByRole("link", { name: "矩阵导出" })).toHaveAttribute("href", "/api/v3/tasks/task/excel?version=a");
});

it("opens the current PDF selection in a collapsed path and supports locating it by keyboard", async () => {
  const user = setup("a");
  await user.click(await screen.findByRole("button", { name: "全部收起" }));
  expect(screen.getAllByRole("treeitem")).toHaveLength(2);
  await user.click(screen.getByText("PDF c"));
  expect(treeItem("1.1.1")).toHaveAttribute("aria-current", "true");
  await user.click(screen.getByRole("button", { name: "全部收起" }));
  await user.click(screen.getByRole("button", { name: "定位当前条目" }));
  await waitFor(() => expect(treeItem("1.1.1")).toHaveFocus());
  expect(pdf()).toBe("c");
});

it("uses arrows to preview figures and Enter to read them in the source list", async () => {
  const figures = ["A", "B", "C"].map((name, i) => ({
    ...row(name, "图", "图中标注", i + 1, ["说明"]), caption: "图 " + name,
  }));
  const user = setup("A", [...figures, row("D", "正文", "说明文字", 3, ["附录"])]);
  await user.click(await screen.findByRole("button", { name: "图表 3" }));
  const menu = within(screen.getByRole("complementary", { name: "文档结构" }));
  menu.getByRole("button", { name: /图 A/ }).focus();
  await user.keyboard("{End}{ArrowUp}");
  expect(menu.getByRole("button", { name: /图 B/ })).toHaveFocus();
  expect(pdf()).toBe("B");
  await user.keyboard("{Enter}");
  expect(active()).toHaveFocus();
  await user.click(screen.getByText("PDF D"));
  expect(treeItem("附录")).toHaveAttribute("aria-current", "true");
  expect(active()).toHaveTextContent("说明文字");
});

it.each([
  { id: "c", page: 3, item: "c", at: 1 },
  { id: "unknown", page: 3, item: "e", at: 3 },
  { id: undefined, page: 2, item: "", at: 2 },
  { id: undefined, page: 99, item: "a", at: 1 },
])("opens the requested item or page, including pages with no source items ($id, P$page)", async ({ id, page, item, at }) => {
  setup(id, items.filter((r) => r.page !== 2), true, page);
  expect(await screen.findByTestId("pdf")).toHaveAttribute("data-page", String(at));
  expect(pdf()).toBe(item);
  expect(active()?.getAttribute("data-source-id") || "").toBe(item);
});
