import { useEffect, useState } from "react";
import { useDocumentAgent } from "./DocumentAgentContext";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DocumentWorkSurface } from "./DocumentWorkSurface";
import type { AgentLoopTask } from "../extraction/SourceItemAgentLoop";
import type { SourceStage } from "../extraction/SourceDocumentStageResults";
import type { WorkspaceRoute } from "./route";
let emitTask: (task: AgentLoopTask) => void;
let agentProps: { selectedSourceItemId: string; onUpdated: () => void; onOpenStage: (stage: SourceStage) => void };
let suppliedSummary: unknown = { delivery: null, task: null, deliveryError: "", taskError: "" };
const harness = vi.hoisted(() => ({ route: { task: "extraction", mode: "organize", checkpoint: "structure", projectId: "p", documentId: "d", requirementSetId: "" } as WorkspaceRoute,
  updateRoute: vi.fn(), source: "source" }));
vi.mock("./WorkspaceContext", () => ({ useWorkspace: () => ({ route: harness.route,
  updateRoute: (patch: Partial<WorkspaceRoute>) => { harness.updateRoute(patch); harness.route = { ...harness.route, ...patch }; },
  selectedDocument: { source_sha256: harness.source, file_name: "原件.pdf" }, refreshDocument: vi.fn() }) }));
vi.mock("./documentWorkSummary", async original => ({ ...await original<object>(), useDocumentWorkSummary: () => suppliedSummary }));
vi.mock("../extraction/SourceItemAgentLoop", () => ({ SourceItemAgentLoop: (props: { onTaskChange: typeof emitTask; selectedSourceItemId: string; onUpdated: () => void; onOpenStage: (stage: SourceStage) => void }) => { emitTask = props.onTaskChange; agentProps = props; return <div>任务控制器<input aria-label="协作草稿" /></div>; } }));
vi.mock("../extraction/SourceDocumentStageResults", () => ({ SourceDocumentStageResults: (props: { taskId: string; sourceSha256: string; stages: SourceStage[]; confirmationRequired: boolean }) => <div data-testid="stage" data-task={props.taskId} data-source={props.sourceSha256} data-stage={props.stages[0].stage} data-hash={props.stages[0].artifact_sha256} data-confirm={String(props.confirmationRequired)}>阶段正文</div> }));
vi.mock("../extraction/NativeStageWorkbench", () => ({
  NativeStageWorkbench: (props: { taskId: string; sourceSha256: string; stage: SourceStage; confirmationRequired: boolean }) =>
    <div data-testid="stage" data-task={props.taskId} data-source={props.sourceSha256} data-stage={props.stage.stage}
      data-hash={props.stage.artifact_sha256} data-confirm={String(props.confirmationRequired)}>共享原文工作台</div>,
}));
vi.mock("../extraction/SourceDocumentActions", () => ({ SourceDocumentActions: () => null }));
vi.mock("../extraction/NativeStructureReferenceDock", () => ({
  NativeStructureReferenceDock: ({ activePage, onPageChange, purpose, responseFocusRequest }: {
    activePage: number; onPageChange: (page: number) => void; purpose: string; responseFocusRequest: number;
  }) => {
    const [selected, select] = useState("");
    return <div data-testid="shared-source-workbench" data-page={activePage} data-selected={selected} data-purpose={purpose} data-response={responseFocusRequest}>
      <button type="button" onClick={() => { select("REQ-0003"); onPageChange(4); }}>选择 REQ-0003 第四页</button>
    </div>;
  },
}));
afterEach(() => { cleanup(); suppliedSummary = { delivery: null, task: null, deliveryError: "", taskError: "" }; harness.route = { task: "extraction", mode: "organize", checkpoint: "structure", projectId: "p", documentId: "d", requirementSetId: "" }; harness.source = "source"; harness.updateRoute.mockClear(); localStorage.clear(); });
it("keeps an open stage pinned when new artifacts arrive and invalidates its approval", async () => {
  render(<DocumentWorkSurface><div>已有成果</div></DocumentWorkSurface>);
  const task: AgentLoopTask = { task_id: "task", job_id: "job", source_sha256: "source", job_status: "SUCCEEDED", can_steer: false, can_resume: true, can_interrupt: false, map_confirmation_required: true,
    stages: [{ stage: "MAP", artifact_sha256: "first", count: 3 }] };
  act(() => emitTask(task));
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", "first");
  act(() => emitTask({ ...task, stages: [{ stage: "MAP", artifact_sha256: "second", count: 4 }] }));
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", "first");
  expect(screen.getByTestId("stage")).toHaveAttribute("data-confirm", "false");
  fireEvent.click(screen.getByRole("button", { name: "查看最新成果" }));
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", "second");
});

it("waits for the saved ledger lookup before choosing an automatic stage landing", () => {
  suppliedSummary = null;
  const view = render(<DocumentWorkSurface><div>已有工作版正文</div></DocumentWorkSurface>);
  act(() => emitTask({ task_id: "task", job_id: "job", source_sha256: "source", job_status: "SUCCEEDED", can_steer: false, can_resume: true, can_interrupt: false,
    stages: [{ stage: "MAP", artifact_sha256: "old-map", count: 3 }] }));
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  suppliedSummary = { delivery: { baseline_sha256: "saved", baseline_revision: 14 }, task: null, deliveryError: "", taskError: "" };
  view.rerender(<DocumentWorkSurface><div>已有工作版正文</div></DocumentWorkSurface>);
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  expect(screen.getByTestId("shared-source-workbench")).toBeVisible();
});
it("releases the previous item's scope and refresh callback after leaving its view", () => {
  const refreshSource = vi.fn();
  function SourceBinding() {
    const workspace = useDocumentAgent()!;
    useEffect(() => workspace.bind({ sourceSha256: "source", baselineSha256: "basis", selectedSourceItemId: "src-1", onUpdated: refreshSource }), [workspace.bind]);
    return <div>原文条目</div>;
  }
  const view = render(<DocumentWorkSurface><SourceBinding /></DocumentWorkSurface>);
  expect(agentProps.selectedSourceItemId).toBe("src-1");
  view.rerender(<DocumentWorkSurface><div>导出工作版</div></DocumentWorkSurface>);
  expect(agentProps.selectedSourceItemId).toBe("");
  act(() => agentProps.onUpdated());
  expect(refreshSource).not.toHaveBeenCalled();
});

const savedMap: SourceStage = { stage: "MAP", artifact_sha256: "saved-map", count: 3 };
const savedItems: SourceStage = { stage: "ITEMS", artifact_sha256: "saved-items", count: 2 };
function supplyWorkingTask() {
  const task: AgentLoopTask = { task_id: "task", job_id: "job", source_sha256: "source", job_status: "SUCCEEDED",
    can_steer: false, can_resume: false, can_interrupt: false, stages: [savedMap, savedItems] };
  suppliedSummary = { delivery: { baseline_sha256: "working", baseline_revision: 14 }, task, deliveryError: "", taskError: "" };
}

it("keeps the published workbench, selected row and PDF page mounted when advancing to analysis", () => {
  supplyWorkingTask();
  const view = render(<DocumentWorkSurface><div>旧入口</div></DocumentWorkSurface>);
  const workbench = screen.getByTestId("shared-source-workbench");
  fireEvent.click(screen.getByRole("button", { name: "选择 REQ-0003 第四页" }));
  fireEvent.click(screen.getByRole("button", { name: "进入需求分析" }));
  expect(harness.route.task).toBe("analysis");
  view.rerender(<DocumentWorkSurface><div>分析后备入口</div></DocumentWorkSurface>);
  expect(screen.getByTestId("shared-source-workbench")).toBe(workbench);
  expect(workbench).toHaveAttribute("data-selected", "REQ-0003");
  expect(workbench).toHaveAttribute("data-page", "4");
  expect(workbench).toHaveAttribute("data-purpose", "analysis");
  fireEvent.click(screen.getByRole("button", { name: "填写响应" }));
  expect(workbench).toHaveAttribute("data-response", "1");
});

it.each(["analysis", "export"] as const)("shows the destination business view after leaving a native stage for %s without remounting collaboration", (task) => {
  supplyWorkingTask();
  const view = render(<DocumentWorkSurface><div data-testid="business">extraction</div></DocumentWorkSurface>);
  fireEvent.click(screen.getByRole("button", { name: "任务详情" }));
  const composer = screen.getByRole("textbox", { name: "协作草稿" });
  fireEvent.change(composer, { target: { value: "尚未发送的修改意见" } });
  act(() => agentProps.onOpenStage(savedMap));
  expect(screen.getByTestId("stage")).toBeVisible();
  harness.route = { ...harness.route, task, checkpoint: undefined };
  view.rerender(<DocumentWorkSurface><div data-testid="business">{task}</div></DocumentWorkSurface>);
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  expect(screen.getByTestId(task === "analysis" ? "shared-source-workbench" : "business")).toBeVisible();
  expect(screen.getByLabelText("协作草稿")).toBe(composer);
  expect(composer).toHaveValue("尚未发送的修改意见");
  harness.route = { ...harness.route, task: "extraction", checkpoint: "structure" };
  view.rerender(<DocumentWorkSurface><div data-testid="business">structure</div></DocumentWorkSurface>);
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  expect(screen.getByTestId("shared-source-workbench")).toBeVisible();
  act(() => agentProps.onOpenStage(savedMap));
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", "saved-map");
});

it.each([[savedMap, "list"], [savedMap, "diagnose"], [savedItems, "structure"]] as const)("closes %s preview when selecting extraction checkpoint %s", (savedStage, checkpoint) => {
  supplyWorkingTask();
  const view = render(<DocumentWorkSurface><div data-testid="business">当前工作版</div></DocumentWorkSurface>);
  act(() => agentProps.onOpenStage(savedStage));
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", savedStage.artifact_sha256);
  harness.route = { ...harness.route, checkpoint };
  view.rerender(<DocumentWorkSurface><div data-testid="business">{checkpoint}</div></DocumentWorkSurface>);
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  expect(screen.getByTestId(checkpoint === "diagnose" ? "business" : "shared-source-workbench")).toBeVisible();
});

it("routes a required Map approval to the structure view", () => {
  harness.route = { ...harness.route, checkpoint: "diagnose" };
  render(<DocumentWorkSurface><div>初始文档页</div></DocumentWorkSurface>);
  act(() => emitTask({ task_id: "task", job_id: "job", source_sha256: "source", job_status: "SUCCEEDED",
    can_steer: false, can_resume: true, can_interrupt: false, map_confirmation_required: true, stages: [savedMap] }));
  expect(harness.route.checkpoint).toBe("structure");
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", "saved-map");
});

it("opens saved items from an old structure link and returns there after inspecting the Map", () => {
  suppliedSummary = { delivery: null, deliveryError: "", taskError: "", task: {
    task_id: "task", job_id: "job", source_sha256: "source", job_status: "CANCELLED",
    can_steer: false, can_resume: true, can_interrupt: false, stages: [savedMap, savedItems],
  } };
  render(<DocumentWorkSurface><div>需求表</div></DocumentWorkSurface>);
  expect(harness.route.checkpoint).toBe("list");
  expect(screen.getByTestId("stage")).toHaveAttribute("data-stage", "ITEMS");

  act(() => agentProps.onOpenStage(savedMap));
  expect(harness.route.checkpoint).toBe("structure");
  expect(screen.getByTestId("stage")).toHaveAttribute("data-stage", "MAP");

  fireEvent.click(screen.getByRole("button", { name: "返回需求表" }));
  expect(harness.route.checkpoint).toBe("list");
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", "saved-items");
});

it("keeps the table in view when the only automatic result is an optional Map", () => {
  suppliedSummary = { delivery: null, deliveryError: "", taskError: "", task: {
    task_id: "task", job_id: "job", source_sha256: "source", job_status: "RUNNING",
    can_steer: true, can_resume: false, can_interrupt: true, stages: [savedMap],
  } };
  render(<DocumentWorkSurface><div>需求表</div></DocumentWorkSurface>);
  expect(harness.route.checkpoint).toBe("list");
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  expect(screen.getByText("需求表")).toBeVisible();
});

it.each([["analysis", savedMap, "structure"], ["export", savedItems, "list"]] as const)("opens a saved stage from %s at its extraction checkpoint", (task, savedStage, checkpoint) => {
  supplyWorkingTask();
  harness.route = { ...harness.route, task, checkpoint: undefined };
  render(<DocumentWorkSurface><div data-testid="business">原业务页</div></DocumentWorkSurface>);
  act(() => agentProps.onOpenStage(savedStage));
  expect(harness.updateRoute).toHaveBeenCalledWith({ task: "extraction", mode: "organize", checkpoint });
  expect(harness.route).toMatchObject({ task: "extraction", checkpoint });
  expect(screen.getByTestId("stage")).toHaveAttribute("data-task", "task");
  expect(screen.getByTestId("stage")).toHaveAttribute("data-source", "source");
  expect(screen.getByTestId("stage")).toHaveAttribute("data-hash", savedStage.artifact_sha256);
});

it.each(["analysis", "export"] as const)("does not automatically cover %s with a stage when no working ledger exists", (task) => {
  harness.route = { ...harness.route, task, checkpoint: undefined };
  render(<DocumentWorkSurface><div data-testid="business">尚无工作版</div></DocumentWorkSurface>);
  act(() => emitTask({ task_id: "task", job_id: "job", source_sha256: "source", job_status: "SUCCEEDED",
    can_steer: false, can_resume: true, can_interrupt: false, stages: [savedMap] }));
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  expect(screen.getByTestId("business")).toBeVisible();
});

it("never carries a viewed stage into a replaced source", () => {
  supplyWorkingTask();
  const view = render(<DocumentWorkSurface><div data-testid="business">原文</div></DocumentWorkSurface>);
  act(() => agentProps.onOpenStage(savedMap));
  harness.source = "replacement-source";
  suppliedSummary = { delivery: { baseline_sha256: "replacement", baseline_revision: 1 }, task: null, deliveryError: "", taskError: "" };
  view.rerender(<DocumentWorkSurface><div data-testid="business">新来源</div></DocumentWorkSurface>);
  expect(screen.queryByTestId("stage")).not.toBeInTheDocument();
  expect(screen.getByTestId("shared-source-workbench")).toBeVisible();
});

it("offers the active derived stage in analysis while no published workbench is available", () => {
  harness.route = { ...harness.route, task: "analysis", checkpoint: undefined };
  const assessed: SourceStage = { stage: "ASSESSMENT", artifact_sha256: "assessed", stage_version_id: "reviewed", count: 3 };
  const derived: SourceStage = { stage: "DECOMPOSITION", artifact_sha256: "derived", count: 2 };
  render(<DocumentWorkSurface><div>阶段业务页</div></DocumentWorkSurface>);
  act(() => emitTask({ task_id: "task", job_id: "job", source_sha256: "source", job_status: "RUNNING",
    can_steer: true, can_resume: false, can_interrupt: true, workflow: {phase:"DECOMPOSITION", complete:false}, stages: [savedMap, derived, assessed] }));
  expect(screen.queryByRole("button", { name: "查看符合性建议" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "查看需求拆分" }));
  expect(screen.getByTestId("stage")).toHaveAttribute("data-stage", "DECOMPOSITION");
});
