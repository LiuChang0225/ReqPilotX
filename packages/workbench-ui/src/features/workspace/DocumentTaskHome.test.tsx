import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DocumentAgentContext, type DocumentAgentContextValue } from "./DocumentAgentContext";
import { DocumentTaskHome } from "./DocumentTaskHome";

afterEach(cleanup);
function mount(task: DocumentAgentContextValue["task"]) {
  const value = { bind: vi.fn(), task, show: vi.fn(), openStage: vi.fn(), historyHost: null };
  render(<DocumentAgentContext.Provider value={value}><DocumentTaskHome /></DocumentAgentContext.Provider>);
}

it("keeps the empty table as the starting point without a second action or PDF preview", () => {
  mount(null);
  expect(screen.getByRole("columnheader", { name: "原文条目" })).toBeInTheDocument();
  expect(screen.getByText("开始构建后，可在这里核对需求。")).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(screen.queryByTitle("任务原文件预览")).not.toBeInTheDocument();
});

it.each(["FAILED", "CANCELLED", "SUCCEEDED"])("does not display stale running progress after %s", status => {
  mount({ task_id: "t", job_id: "j", job_status: status, can_steer: false, can_resume: false, can_interrupt: false, progress: { message: "正在执行上一轮任务" } });
  expect(screen.queryByText("正在执行上一轮任务")).not.toBeInTheDocument();
  expect(screen.getByRole("table")).toBeInTheDocument();
});

it("keeps the table visible while the task is active", () => {
  mount({ task_id: "t", job_id: "j", job_status: "RUNNING", can_steer: true, can_resume: false, can_interrupt: true });
  expect(screen.getByRole("table")).toHaveTextContent("条目校验通过后会显示在这里。");
});
