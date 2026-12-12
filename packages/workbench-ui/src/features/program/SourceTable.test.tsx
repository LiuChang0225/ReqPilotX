import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SourceTable } from "./SourceTable";
import { buildOutline } from "./outline";
import type { RecordRow } from "./program";

beforeEach(() => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.setAttribute("open", ""); } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.removeAttribute("open"); } },
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const record: RecordRow = {
  id: "sample", table: "local", kind: "表", page: 2, rows: [1, 1],
  section: "装配", method: "PDF", text: "联动条件",
};
const cell = (row: number, col: number, text: string, rs = 1, cs = 1) => ({ row, col, text, rs, cs });
function mount(selected: RecordRow, grids: Record<string, unknown>) {
  const request = vi.fn(async (path: string) => Response.json(grids[path.split("/").at(-1)!]));
  vi.stubGlobal("fetch", request);
  const outline = buildOutline({
    version: "first", items: [selected], warnings: [], results: {}, meta: {},
  });
  const pick = vi.fn();
  const view = (row: RecordRow) => (
    <SourceTable base="/task" rows={[row]} selected={row} outline={outline} pick={pick} jump={vi.fn()} />
  );
  const { rerender } = render(view(selected));
  return { request, pick, select: (row: RecordRow) => rerender(view(row)) };
}

it("shows a nested grid inside its exact parent cell and keeps the six-row condition intact", async () => {
  const user = userEvent.setup();
  const { request, pick } = mount({ ...record, table_role: "section_content", rows: [3, 3] }, {
    local: {
      page: 2, rows: 3, cols: 7, cells: [cell(2, 0, "共同试验条件", 1, 7)],
      children: [{
        owner: [2, 0, 1, 7], page: 2, rows: 9, cols: 5, cells: [
          cell(0, 0, "工装参数", 1, 5), cell(1, 1, "试验值", 1, 3), cell(1, 4, "备注", 2),
          cell(3, 3, "同一环境", 6), cell(8, 0, "第六组"), cell(8, 4, "末列"),
        ],
      }],
    },
  });
  expect(request).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "查看原表" }));
  const nested = await screen.findByRole("table", { name: /内表 1 · 原表第 3 行第 1–7 列/ });
  expect(nested.closest("td")).toHaveTextContent("共同试验条件");
  expect(nested.closest("tr")).toHaveAttribute("aria-current", "true");
  expect(nested.querySelector('[aria-current="true"]')).toBeNull();
  expect(within(nested).getByText("同一环境")).toHaveAttribute("rowspan", "6");
  expect(within(nested).getByText("试验值")).toHaveAttribute("colspan", "3");
  expect(within(nested).getByText("末列").closest("tr")!.children).toHaveLength(5);
  await user.click(screen.getByRole("button", { name: "定位内表 1" }));
  expect(nested.closest("section")).toHaveFocus();
  await user.click(within(nested).getByText("第六组"));
  expect(pick).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "关闭原表" }));
  expect(request).toHaveBeenCalledTimes(1);
});

it("retains an unresolved child for review without linking it to a different parent span", async () => {
  const user = userEvent.setup();
  mount(record, { local: {
    page: 2, rows: 1, cols: 2, cells: [cell(0, 0, "合并区域", 1, 2)],
    children: [{ owner: [0, 0, 1, 1], page: 2, rows: 1, cols: 1, cells: [cell(0, 0, "内部数值")] }],
  } });
  await user.click(await screen.findByRole("button", { name: "查看原表" }));
  const child = screen.getByRole("table", { name: /内表 1 · 所属单元格待核对/ });
  expect(child.closest("td")).toBeNull();
  expect(child).toHaveTextContent("内部数值");
});

const wide = {
  page: 1, rows: 4, cols: 8, header_rows: [1, 1],
  cells: [
    cell(0, 0, "前段表头", 1, 8), cell(1, 0, "项目", 2, 1),
    cell(1, 1, "读数", 1, 5), cell(1, 6, "单位", 2, 2),
    cell(2, 1, "第一次", 1, 2), cell(2, 3, "第二次", 1, 3),
    ...Array.from({ length: 8 }, (_, col) => cell(3, col, "其他分组")),
  ],
};
const local = {
  page: 2, rows: 3, cols: 4, header_rows: [2, 2], header_bands: [[2, 2]],
  cells: [cell(0, 0, "复测"), cell(1, 0, "本页另一组", 1, 4)],
};
it("projects only the chosen heading band from eight physical tracks onto four visible columns", async () => {
  const { select } = mount(record, { local, wide });
  await screen.findByText("复测");
  select({ ...record, header_from: "wide", header_rows: [2, 3] });
  const heading = await screen.findByText("读数");
  expect(heading).toHaveAttribute("colspan", "2");
  expect(screen.getByText("项目")).toHaveAttribute("rowspan", "2");
  expect(screen.getByText("第一次")).toHaveAttribute("colspan", "1");
  expect(screen.getByText("第二次")).toHaveAttribute("colspan", "1");
  expect(screen.queryByText("前段表头")).toBeNull();
  expect(screen.queryByText("其他分组")).toBeNull();
  expect(screen.getByText("复测").closest("tr")).not.toHaveAttribute("data-header");
  select({ ...record, rows: [3, 3], header_rows: [2, 2] });
  expect(screen.queryByText("读数")).toBeNull();
  expect(screen.getByText("本页另一组").closest("tr")).toHaveAttribute("data-header");
});

it("leaves an ambiguous heading unbound instead of scaling column widths by a guessed ratio", async () => {
  mount({ ...record, header_from: "wide", header_rows: [2, 3] }, { local: { ...local, cols: 3 }, wide });
  expect(await screen.findByText(/表头未能载入/)).toBeVisible();
  expect(screen.queryByText("读数")).toBeNull();
  expect(screen.getByText("复测")).toBeVisible();
});

it("uses the heading reprinted locally when the link also records its earlier origin", async () => {
  const { request } = mount({ ...record, header_from: "wide", rows: [3, 3] }, {
    local: { ...local, header_from: "wide", header_bands: undefined }, wide,
  });
  const reprint = await screen.findByText("本页另一组");
  expect(reprint.closest("tr")).toHaveAttribute("data-header");
  expect(request).toHaveBeenCalledTimes(1);
});
