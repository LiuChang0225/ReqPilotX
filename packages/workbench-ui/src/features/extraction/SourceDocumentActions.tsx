import { useUiCopy } from "../../shared/i18n/locale";
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError, request } from "../../shared/api/client";
import { Icon } from "../../shared/ui/Icon";
import { useDocumentAgent } from "../workspace/DocumentAgentContext";
import { isActiveJobStatus } from "../workspace/documentWorkSummary";
import { SourceItemAgentLoop, type AgentLoopTask } from "./SourceItemAgentLoop";
import { retainedCommand, settleCommand } from "./agentTaskTransport";

export type SourceGraphJob = { job_id: string; status: string; kind?: string; error_message?: string;
  progress?: { message?: string }; result?: { status?: string; source_item_job_ids?: string[] }; continuationFill?: boolean };
type Job = SourceGraphJob;
export type SourceDocumentActivity = { projectId: string; documentId: string; sourceSha256: string;
  jobs: Job[]; checking: boolean; statusUnavailable: boolean; submitting: boolean };
const EMPTY_JOBS: Job[] = [];
export const sourceGraphJobActive = (job: Job) => isActiveJobStatus(job.status);
const sourceGraphJobSucceeded = (job: Job) => job.status === "SUCCEEDED" && job.result?.status !== "FAILED";
type Capture = { source_sha256: string; elapsed_seconds: number; cache_reused: boolean;
  capture_counts: Record<string, number>; page_facts: unknown[]; gaps: { code: string; message: string; pages?: number[] }[];
  structure_proposal: { nodes: unknown[] } | null };
type SavedTaskMap = { taskId: string; mapSha256: string };
type SourceStartResult = Job & { task?: AgentLoopTask; jobs?: Job[]; continuationMode?: "NATIVE_TASK" | "WORKING_BASELINE" | "FILL_SOURCE_ITEMS" };

function stagedSourceMap(task: AgentLoopTask | null | undefined, sourceSha256: string): SavedTaskMap | undefined {
  const map = task?.stages?.find(stage => stage.stage === "MAP");
  if (task?.task_id && task.can_resume && task.source_sha256 === sourceSha256 && map?.artifact_sha256) {
    return { taskId: task.task_id, mapSha256: map.artifact_sha256 };
  }
}

export async function startSourceDocumentGraph(projectId: string, documentId: string, sourceSha256: string, mapArtifactId: string,
  savedTaskMap?: SavedTaskMap): Promise<SourceStartResult> {
  const root = `/api/projects/${encodeURIComponent(projectId)}/sor-documents/${encodeURIComponent(documentId)}/agent-structure`;
  if (!mapArtifactId && !savedTaskMap) {
    const body = {
      expected_source_sha256: sourceSha256, origin: "USER_REQUEST", full_workflow: true,
      require_map_confirmation: false,
      goal: "完整阅读当前已上传的客户原文件，按类型选择解析工具并保留原文、原表和图片。形成文档结构与原文条目，逐条判定和分类，对需求作必要拆分。基于项目已登记的适用内部依据给出符合性建议，无依据则跳过并说明。保存同版 Matrix 草稿与未决事项。",
    };
    const storageKey = `reqpilotx:document-processing:${projectId}:${documentId}:${sourceSha256}`;
    const commandId = retainedCommand(storageKey, JSON.stringify(body));
    try {
      const task = await request<AgentLoopTask>(`${root}/delivery/extraction-loop`, {
        method: "POST", body: JSON.stringify({ ...body, command_id: commandId }),
      });
      settleCommand(storageKey, commandId);
      return { task, job_id: task.job_id, status: task.job_status, kind: "agent.source-item.extract-loop" };
    } catch (cause) {
      settleCommand(storageKey, commandId, cause);
      throw cause;
    }
  }
  const body = {
    expected_source_sha256: sourceSha256,
    ...(mapArtifactId ? { expected_artifact_id: mapArtifactId } : {
      expected_task_id: savedTaskMap!.taskId, expected_document_map_sha256: savedTaskMap!.mapSha256,
    }),
  };
  const storageKey = `reqpilotx:document-continuation:${projectId}:${documentId}:${sourceSha256}`;
  const commandId = retainedCommand(storageKey, JSON.stringify(body));
  type ContinuationResponse =
    | { mode: "NATIVE_TASK" | "WORKING_BASELINE"; task: AgentLoopTask; job_kind: string }
    | { mode: "FILL_SOURCE_ITEMS"; status: string; jobs: Job[] };
  try {
    const result = await request<ContinuationResponse>(`${root}/delivery/continue-workflow`, {
      method: "POST", body: JSON.stringify({ ...body, command_id: commandId }),
    });
    settleCommand(storageKey, commandId);
    if (result.mode === "FILL_SOURCE_ITEMS") {
      return { job_id: "", status: result.status, jobs: result.jobs.map(job => ({ ...job, continuationFill: true })), continuationMode: result.mode };
    }
    return { task: result.task, job_id: result.task.job_id, status: result.task.job_status, kind: result.job_kind, continuationMode: result.mode };
  } catch (cause) {
    settleCommand(storageKey, commandId, cause);
    throw cause;
  }
}

export function SourceDocumentActions({ projectId, documentId, sourceSha256, mapArtifactId, onUpdated, externalJobs = EMPTY_JOBS, ready = true, onActivityChange, collaborationRequest = 0, showStatus = true, showBuild = true, sourceFileUrl, onStarted, onInspectSource, inspectingSource }: {
  projectId: string; documentId: string; sourceSha256: string; mapArtifactId: string; onUpdated: () => void;
  externalJobs?: Job[]; ready?: boolean; onActivityChange?: (activity: SourceDocumentActivity) => void; collaborationRequest?: number;
  showStatus?: boolean; showBuild?: boolean; sourceFileUrl?: string; onStarted?: () => void;
  onInspectSource?: () => void; inspectingSource?: boolean;
}) {
  const ui = useUiCopy();
  const documentAgent = useDocumentAgent();
  const root = `/api/projects/${encodeURIComponent(projectId)}/sor-documents/${encodeURIComponent(documentId)}`;
  const key = `${root}:${sourceSha256}`;
  const current = useRef(key); current.current = key;
  const update = useRef(onUpdated); update.current = onUpdated;
  const [jobState, setJobState] = useState<{ key: string; jobs: Job[]; checking: boolean; unavailable: boolean }>({ key, jobs: [], checking: true, unavailable: false });
  const jobs = jobState.key === key ? jobState.jobs : EMPTY_JOBS;
  const checking = jobState.key !== key || jobState.checking;
  const statusUnavailable = jobState.key === key && jobState.unavailable;
  const setJobs = useCallback((next: Job[]) => setJobState({ key, jobs: next, checking: false, unavailable: false }), [key]);
  const receiveExtractionTask = useCallback((task: AgentLoopTask) => {
    if (task.source_sha256 && task.source_sha256 !== sourceSha256) return;
    setJobs([{ job_id: task.job_id, status: task.job_status, kind: "agent.source-item.extract-loop", progress: task.progress, error_message: task.error_message, result: task.result }]);
  }, [setJobs, sourceSha256]);
  const activityChanged = useRef(onActivityChange); activityChanged.current = onActivityChange;
  const [retry, setRetry] = useState(0);
  const [pending, setPending] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [capture, setCapture] = useState<Capture | null>(null);
  const [savedTaskMap, setSavedTaskMap] = useState<(SavedTaskMap & { key: string }) | null>(null);
  useEffect(() => { if (externalJobs.length) setJobs(externalJobs); }, [externalJobs, setJobs]);
  useEffect(() => {
    setJobState({ key, jobs: [], checking: true, unavailable: false }); setNotice(""); setError(""); setCapture(null); setPending(""); setSavedTaskMap(null);
    if (!showBuild || !sourceSha256) return;
    const controller = new AbortController();
    const acceptDiscoveredJobs = (next: Job[]) => setJobState(previous => previous.key === key
      && previous.jobs.some(job => job.kind === "agent.source-item.extract-loop" && sourceGraphJobActive(job))
      ? previous : { key, jobs: next, checking: false, unavailable: false });
    void (async () => {
      try {
        let task: AgentLoopTask | null;
        try {
          task = await request<AgentLoopTask | null>(`${root}/agent-structure/delivery/loop/latest`, { signal: controller.signal });
        } catch (error) {
          if (!mapArtifactId && !(error instanceof ApiError && error.status === 404)) throw error;
          task = null;
        }
        if (controller.signal.aborted) return;
        const saved = stagedSourceMap(task, sourceSha256);
        if (saved) setSavedTaskMap({ key, ...saved });
        if (task?.job_id && (!task.source_sha256 || task.source_sha256 === sourceSha256)
          && (!mapArtifactId || sourceGraphJobActive({ job_id: task.job_id, status: task.job_status }))) {
          const kind = task.task_mode === "WORKING_BASELINE" ? "agent.source-item.loop" : "agent.source-item.extract-loop";
          acceptDiscoveredJobs([{ job_id: task.job_id, status: task.job_status, kind, progress: task.progress, error_message: task.error_message, result: task.result }]);
          return;
        }
        acceptDiscoveredJobs([]);
      } catch {
        if (!controller.signal.aborted) setJobState(previous => previous.key === key && previous.jobs.some(sourceGraphJobActive)
          ? previous : { key, jobs: [], checking: false, unavailable: true });
      }
    })();
    return () => controller.abort();
  }, [key, root, sourceSha256, mapArtifactId, retry, setJobs, showBuild]);
  const active = jobs.some(sourceGraphJobActive);
  useEffect(() => { activityChanged.current?.({ projectId, documentId, sourceSha256, jobs, checking, statusUnavailable, submitting: pending === "agent" }); },
    [projectId, documentId, sourceSha256, jobs, checking, statusUnavailable, pending]);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void Promise.all(jobs.map(job => sourceGraphJobActive(job)
        ? request<Job>(`${root}/agent-structure/delivery/jobs/${encodeURIComponent(job.job_id)}`, { signal: controller.signal }).then(next => ({ ...job, ...next }))
        : Promise.resolve(job))).then(async next => {
        if (controller.signal.aborted) return;
        const completed = next.filter(job => job.status !== jobs.find(old => old.job_id === job.job_id)?.status && sourceGraphJobSucceeded(job));
        const childIds = completed.flatMap(job => job.result?.source_item_job_ids || []).filter(id => !next.some(job => job.job_id === id));
        if (childIds.length) next.push(...await Promise.all(childIds.map(id => request<Job>(`${root}/agent-structure/delivery/jobs/${encodeURIComponent(id)}`, { signal: controller.signal }))));
        if (controller.signal.aborted) return;
        setJobs(next);
        if (completed.length) update.current();
        if (!next.some(sourceGraphJobActive)) {
          setNotice(next.some(job => !sourceGraphJobSucceeded(job)) ? "本次仍有未完成的范围，已完成结果保留。"
            : next.some(job => job.continuationFill) ? "本次已补齐原文范围。可继续处理文档，进入拆分与符合性分析。"
            : "本次任务已结束，可在原文结构与原文需求清单中核对结果。");
          update.current();
        }
      }).catch(cause => { if (!controller.signal.aborted) setError(`任务状态暂时无法读取：${cause.message}`); });
    }, 3000);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [active, jobs, root]);

  const currentSavedMap = stagedSourceMap(documentAgent?.task, sourceSha256) || (savedTaskMap?.key === key ? savedTaskMap : undefined);
  const start = async () => {
    if (pending || active || checking || statusUnavailable || !sourceSha256) return;
    const started = key; setPending("agent"); setError("");
    try {
      const result = await startSourceDocumentGraph(projectId, documentId, sourceSha256, mapArtifactId, currentSavedMap);
      if (current.current !== started) return;
      if (result.task) documentAgent?.acceptTask?.(result.task);
      onStarted?.();
      setJobs(result.jobs || [result]);
      setNotice(result.continuationMode === "FILL_SOURCE_ITEMS"
        ? result.jobs?.length ? "当前文档已有结构。先补齐缺失的原文条目，完成后可继续拆分和分析。" : "当前原文范围已经处理，可继续拆分与分析。"
        : "任务已保存，Agent 将继续处理当前文档。关闭页面后任务仍可接续。");
      update.current();
    } catch (cause) { if (current.current === started) setError(cause instanceof Error ? cause.message : "任务未能启动。"); }
    finally { if (current.current === started) setPending(""); }
  };
  const fast = async () => {
    const started = key; setPending("fast"); setError("");
    try {
      const value = await request<Capture>(`${root}/source-capture/fast`, { method: "POST", body: JSON.stringify({ expected_source_sha256: sourceSha256 }) });
      if (current.current === started && value.source_sha256 === sourceSha256) setCapture(value);
    } catch (cause) { if (current.current === started) setError(cause instanceof Error ? cause.message : "原文读取未完成。"); }
    finally { if (current.current === started) setPending(""); }
  };
  const downloadCapture = () => {
    if (!capture) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(capture, null, 2)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = "source-capture.json"; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const actions = (
    <div className="source-item-delivery-actions">
      <button className="button primary compact" disabled={!ready || !sourceSha256 || !!pending || active || checking || statusUnavailable} onClick={() => void start()}>
        <Icon name="play" size={14} />{pending === "agent" || active ? ui("Agent 处理中…") : checking ? ui("正在同步任务…") : mapArtifactId || currentSavedMap ? ui("继续构建") : ui("构建需求表")}</button>
      {showStatus && <span role="status">{jobs.find(job => job.status === "RUNNING")?.progress?.message || notice}</span>}
      {!documentAgent && !mapArtifactId && <SourceItemAgentLoop projectId={projectId} documentId={documentId} sourceSha256={sourceSha256}
        baselineSha256="" selectedSourceItemId="" mode="extract" onUpdated={onUpdated} openRequest={collaborationRequest} onTaskChange={receiveExtractionTask}
        initialGoal="完整阅读当前客户文档，先给出可核对结构，再提取原文条目和分类，按已定义粒度进行必要拆分，最终保存同版本Matrix草稿。" />}
    </div>
  );
  const controls = <section className="source-document-actions" aria-label={ui("原文处理方式")}>
    {showBuild && actions}
    <details className="document-tools"><summary>{ui("原文工具")}</summary>
      <div className="document-tools-content">
        {sourceFileUrl && <a className="button ghost compact" href={sourceFileUrl} target="_blank" rel="noreferrer">{ui("打开原文件")}</a>}
        {onInspectSource && <button type="button" className="button ghost compact"
          onClick={event => { event.currentTarget.closest("details")?.removeAttribute("open"); onInspectSource(); }}>
          {ui(inspectingSource ? "返回需求表" : "解析诊断")}</button>}
        <button className="button ghost compact" disabled={!sourceSha256 || !!pending} onClick={() => void fast()}>
          {pending === "fast" ? ui("正在读取…") : ui("快速读取")}</button>
        {capture && <div className="document-capture-result">
          <p>{ui("已读取 {0} 页 · {1} 秒", [capture.page_facts.length, capture.elapsed_seconds.toFixed(2)])}</p>
          <p>{ui("表格 ")}{capture.capture_counts.table || 0}{ui(" · 图像 ")}{(capture.capture_counts.image || 0) + (capture.capture_counts.figure || 0)}{ui(" · 结构候选 ")}{capture.structure_proposal?.nodes.length || 0}</p>
          {capture.gaps.map(gap => <p key={gap.code}>{gap.pages?.length ? `P${gap.pages.join("、")}：` : ""}{gap.message}</p>)}
          <button className="button ghost compact" onClick={downloadCapture}>{ui("下载捕获详情")}</button>
        </div>}
      </div>
    </details>
    {error && <p role="alert">{error}</p>}
    {showBuild && statusUnavailable && <p role="alert">{ui("任务状态暂时无法读取，请重新同步后再发起任务。 ")}<button type="button" className="button ghost compact" onClick={() => setRetry(value => value + 1)}>{ui("重新同步任务")}</button></p>}
  </section>;
  return documentAgent?.extractionActionsHost ? createPortal(controls, documentAgent.extractionActionsHost) : controls;
}
