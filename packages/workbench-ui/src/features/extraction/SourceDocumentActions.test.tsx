import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { request } from "../../shared/api/client";
import { SourceDocumentActions, startSourceDocumentGraph } from "./SourceDocumentActions";
import type { AgentLoopTask } from "./SourceItemAgentLoop";
import { DocumentAgentContext } from "../workspace/DocumentAgentContext";

const loopCallbacks = vi.hoisted(() => ({ onTaskChange: null as ((task: AgentLoopTask) => void) | null }));
vi.mock("../../shared/api/client", async importOriginal => ({ ...await importOriginal<object>(), request: vi.fn() }));
vi.mock("./SourceItemAgentLoop", () => ({ SourceItemAgentLoop: ({ onTaskChange }: { onTaskChange: (task: AgentLoopTask) => void }) => { loopCallbacks.onTaskChange = onTaskChange; return null; } }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe("source document Agent entry", () => {
  it("starts an autonomous whole-file task before any Map exists", async () => {
    vi.mocked(request).mockResolvedValue({ task_id: "task", job_id: "job", job_status: "PENDING" });
    const job = await startSourceDocumentGraph("project", "document", "a".repeat(64), "");
    const [url, options] = vi.mocked(request).mock.calls[0];
    expect(url).toBe("/api/projects/project/sor-documents/document/agent-structure/delivery/extraction-loop");
    const body = JSON.parse(String(options?.body));
    expect(body.expected_source_sha256).toBe("a".repeat(64));
    expect(body.full_workflow).toBe(true);
    expect(body.goal).toContain("完整阅读当前已上传的客户原文件");
    expect(body.goal).toContain("Matrix");
    expect(body).not.toHaveProperty("expected_baseline_sha256");
    expect(body).not.toHaveProperty("auto_source_items");
    expect(job).toMatchObject({ job_id: "job", status: "PENDING", kind: "agent.source-item.extract-loop" });
  });

  it("starts complete processing from the document button without a separate form", async () => {
    vi.mocked(request).mockResolvedValueOnce(null).mockResolvedValue({ task_id: "task", job_id: "job", job_status: "PENDING" });
    render(<SourceDocumentActions projectId="project" documentId="document" sourceSha256={"a".repeat(64)} mapArtifactId="" onUpdated={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Agent 提取与分析" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Agent 提取与分析" }));
    await waitFor(() => expect(vi.mocked(request).mock.calls.some(([url, options]) =>
      String(url).endsWith("/extraction-loop") && options?.method === "POST" && JSON.parse(String(options.body)).full_workflow === true,
    )).toBe(true));
  });

  it("pins an existing Map before asking the workflow to continue", async () => {
    vi.mocked(request).mockResolvedValue({ mode: "WORKING_BASELINE", task: { job_id: "review", job_status: "PENDING" }, job_kind: "agent.source-item.loop" });
    await startSourceDocumentGraph("project", "document", "a".repeat(64), "map-current");
    const [url, options] = vi.mocked(request).mock.calls[0];
    expect(url).toContain("/delivery/continue-workflow");
    expect(JSON.parse(String(options?.body)).expected_artifact_id).toBe("map-current");
  });

  it("resumes a staged native Map via exact task and Map identities", async () => {
    vi.mocked(request).mockResolvedValueOnce({ task_id: "task-1", source_sha256: "a".repeat(64), job_id: "old-job", job_status: "SUCCEEDED", can_resume: true,
      stages: [{ stage: "MAP", artifact_sha256: "b".repeat(64) }] });
    vi.mocked(request).mockResolvedValue({ mode: "NATIVE_TASK", task: { job_id: "new-job", job_status: "PENDING" }, job_kind: "agent.source-item.extract-loop" });
    render(<SourceDocumentActions projectId="project" documentId="document" sourceSha256={"a".repeat(64)} mapArtifactId="" onUpdated={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "继续处理文档" }));
    await waitFor(() => {
      const post = vi.mocked(request).mock.calls.find(([, options]) => options?.method === "POST");
      expect(post?.[0]).toContain("/delivery/continue-workflow");
      expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({ expected_task_id: "task-1", expected_document_map_sha256: "b".repeat(64) });
    });
  });

  it("shares the resumed task with the workbench immediately", async () => {
    const sourceSha256 = "a".repeat(64);
    const paused = { task_id: "same-task", source_sha256: sourceSha256, job_id: "old", job_status: "CANCELLED",
      can_resume: true, can_steer: false, can_interrupt: false, stages: [{ stage: "MAP" as const, artifact_sha256: "b".repeat(64), count: 2 }] };
    const resumed = { ...paused, job_id: "new", job_status: "PENDING", can_resume: false };
    const acceptTask = vi.fn();
    vi.mocked(request).mockResolvedValueOnce(paused).mockResolvedValue({ mode: "NATIVE_TASK", task: resumed, job_kind: "agent.source-item.extract-loop" });
    render(<DocumentAgentContext.Provider value={{ task: paused, acceptTask, bind: () => () => {},
      show: vi.fn(), openStage: vi.fn(), historyHost: null }}>
      <SourceDocumentActions projectId="project" documentId="document" sourceSha256={sourceSha256} mapArtifactId="" onUpdated={vi.fn()} />
    </DocumentAgentContext.Provider>);
    fireEvent.click(await screen.findByRole("button", { name: "继续处理文档" }));
    await waitFor(() => expect(acceptTask).toHaveBeenCalledWith(resumed));
  });

  it("explains the follow-up when an imported Map only queued missing items", async () => {
    vi.mocked(request).mockResolvedValueOnce(null);
    vi.mocked(request).mockResolvedValue({ mode: "FILL_SOURCE_ITEMS", status: "QUEUED", jobs: [{ job_id: "items", status: "PENDING" }] });
    render(<SourceDocumentActions projectId="project" documentId="document" sourceSha256={"a".repeat(64)} mapArtifactId="saved-map" onUpdated={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "继续处理文档" }));
    expect(await screen.findByText(/先补齐缺失的原文条目，完成后可继续拆分和分析/)).toBeInTheDocument();
  });

  it("reports the active original-file task without letting an older Map job replace it", async () => {
    const changed = vi.fn();
    vi.mocked(request).mockImplementation(async path => String(path).endsWith("/latest")
      ? { job_id: "current-loop", job_status: "RUNNING", progress: { message: "正在核对原表" } } as never
      : { job_id: "old-map", status: "RUNNING", kind: "agent.document-map" } as never);
    render(<SourceDocumentActions projectId="project" documentId="document" sourceSha256={"a".repeat(64)} mapArtifactId="" onUpdated={vi.fn()} onActivityChange={changed} />);
    expect(screen.getByRole("button", { name: "正在同步任务…" })).toBeDisabled();
    await waitFor(() => expect(screen.getByRole("button", { name: "Agent 处理中…" })).toBeDisabled());
    await waitFor(() => expect(changed).toHaveBeenLastCalledWith(expect.objectContaining({ documentId: "document", checking: false,
      jobs: [expect.objectContaining({ job_id: "current-loop", kind: "agent.source-item.extract-loop", status: "RUNNING" })] })));
    fireEvent.click(screen.getByRole("button", { name: "Agent 处理中…" }));
    expect(vi.mocked(request).mock.calls.every(([, options]) => options?.method !== "POST")).toBe(true);
  });

  it("discards a delayed former document's task when the document changes", async () => {
    let resolveOld: (value: unknown) => void = () => {};
    vi.mocked(request).mockImplementation(path => String(path).includes("/old/") && String(path).endsWith("/latest")
      ? new Promise(resolve => { resolveOld = resolve; }) as never : Promise.resolve(null) as never);
    const changed = vi.fn();
    const props = { projectId: "project", sourceSha256: "a".repeat(64), mapArtifactId: "", onUpdated: vi.fn(), onActivityChange: changed };
    const view = render(<SourceDocumentActions {...props} documentId="old" />);
    view.rerender(<SourceDocumentActions {...props} documentId="new" />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Agent 提取与分析" })).toBeEnabled());
    await act(async () => resolveOld({ job_id: "old-loop", job_status: "RUNNING" }));
    expect(changed).toHaveBeenLastCalledWith(expect.objectContaining({ documentId: "new", jobs: [], checking: false }));
    expect(screen.getByRole("button", { name: "Agent 提取与分析" })).toBeEnabled();
  });

  it("immediately locks sibling entry points when collaboration starts, even before task discovery finishes", async () => {
    let resolveDiscovery: (value: unknown) => void = () => {};
    vi.mocked(request).mockImplementation(path => String(path).endsWith("/latest")
      ? new Promise(resolve => { resolveDiscovery = resolve; }) as never : Promise.resolve(null) as never);
    const changed = vi.fn();
    render(<SourceDocumentActions projectId="project" documentId="document" sourceSha256={"a".repeat(64)} mapArtifactId="" onUpdated={vi.fn()} onActivityChange={changed} />);
    act(() => loopCallbacks.onTaskChange?.({ task_id: "new-task", job_id: "new-loop", job_status: "PENDING", can_steer: true, can_interrupt: true, can_resume: false }));
    expect(screen.getByRole("button", { name: "Agent 处理中…" })).toBeDisabled();
    await act(async () => resolveDiscovery({ job_id: "old-map", status: "RUNNING" }));
    expect(changed).toHaveBeenLastCalledWith(expect.objectContaining({ jobs: [expect.objectContaining({ job_id: "new-loop", status: "PENDING" })] }));
  });
});
