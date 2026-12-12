import { useUiCopy } from "../../shared/i18n/locale";
import { useCallback, useEffect, useMemo, useRef, useState, type PropsWithChildren } from "react";
import { SourceItemAgentLoop, type AgentLoopTask } from "../extraction/SourceItemAgentLoop";
import { SourceDocumentStageResults, type SourceStage } from "../extraction/SourceDocumentStageResults";
import { NativeStageWorkbench } from "../extraction/NativeStageWorkbench";
import { NativeStructureReferenceDock } from "../extraction/NativeStructureReferenceDock";
import { SourceDocumentActions } from "../extraction/SourceDocumentActions";
import { focusedSourceStage, sourceStagePresentation, sourceStageVersion } from "../extraction/sourceDocumentStagePresentation";
import { Icon } from "../../shared/ui/Icon";
import { useWorkspace } from "./WorkspaceContext";
import { DocumentAgentContext, type DocumentAgentBinding } from "./DocumentAgentContext";
import { agentTaskLabel, documentDeliveryLabel, documentWorkCheckpoint, documentWorkflowLabel, useDocumentWorkSummary } from "./documentWorkSummary";
import { PluginWorkbench } from "./PluginWorkbench";
import { usePluginWorkbench } from "./usePluginWorkbench";
import { rememberViewedWork } from "./documentWorkSelection";
import { ExternalAgentPanel } from "./ExternalAgentPanel";
import { consumeReadingHandoffIntent } from "./readingHandoff";
import { DocumentWorkPicker } from "./DocumentWorkPicker";
import { selectedPluginWork, type PluginWorkSummary } from "./documentWorkCatalog";

/** One document task, shared by structure, source review, analysis and delivery. */
export function DocumentWorkSurface({ children }: PropsWithChildren) {
  const { route, selectedDocument } = useWorkspace();
  const enabled = Boolean(selectedDocument?.source_sha256 && !route.reviewCase && !route.requirementSetId && ["extraction", "analysis", "export"].includes(route.task));
  if (!enabled) return <>{children}</>;
  return <DocumentSurface key={`${route.projectId}:${route.documentId}:${selectedDocument!.source_sha256}`}>{children}</DocumentSurface>;
}
function DocumentSurface({ children }: PropsWithChildren) {
  const ui = useUiCopy();
  const { route, updateRoute, selectedDocument, refreshDocument } = useWorkspace();
  const sourceSha256 = String(selectedDocument?.source_sha256 || "");
  const isExternal = Boolean(route.pluginSessionId);
  const plugin = usePluginWorkbench({ projectId: route.projectId, documentId: route.documentId, sessionId: route.pluginSessionId,
    sourceSha256, revisionId: route.resultRevision, onRevision: resultRevision => updateRoute({ resultRevision }, { replace: true }) });
  const [revision, setRevision] = useState(0);
  const [sourcePage, setSourcePage] = useState(1);
  const [responseFocusRequest, setResponseFocusRequest] = useState(0);
  const summary = useDocumentWorkSummary(route.projectId, route.documentId, sourceSha256, revision);
  useEffect(() => {
    if (isExternal && plugin.state && (!plugin.pinned || plugin.version)) rememberViewedWork(route.projectId, route.documentId, sourceSha256, { producer:"EXTERNAL_PLUGIN", sessionId:route.pluginSessionId, revisionId:plugin.pinned || undefined });
    else if (!isExternal && summary) rememberViewedWork(route.projectId, route.documentId, sourceSha256, {producer:"NATIVE"});
  }, [isExternal, plugin.state?.session_id, plugin.version?.revision_id, plugin.pinned, summary, route.projectId, route.documentId, route.pluginSessionId, sourceSha256]);
  const [binding, setBinding] = useState<DocumentAgentBinding | null>(null);
  const [task, setTask] = useState<AgentLoopTask | null>(null);
  const [override, setOverride] = useState<AgentLoopTask | null>(null);
  const [opened, setOpened] = useState(false);
  const [openRequest, setOpenRequest] = useState(0);
  const [requestedFeedbackScope, setRequestedFeedbackScope] = useState<{ id: number; scope: "selected" | "document" } | null>(null);
  const [initialGoal, setInitialGoal] = useState("");
  const [stage, setStage] = useState<(SourceStage & { taskId: string; sourceSha256: string; automatic?: boolean }) | null>(null);
  const [historyHost, setHistoryHost] = useState<HTMLElement | null>(null);
  const [extractionActionsHost, setExtractionActionsHost] = useState<HTMLDivElement | null>(null);
  const bindingOwner = useRef<symbol | null>(null);
  const bindingRef = useRef(binding); bindingRef.current = binding;
  const trigger = useRef<HTMLButtonElement>(null);
  const currentTask = isExternal ? null : task || summary?.task || null;
  const workflowLabel = documentWorkflowLabel(currentTask, ui);
  const focusedStage = focusedSourceStage(currentTask?.stages || [], currentTask?.workflow?.phase, currentTask?.map_confirmation_required);
  const baseline = (!binding?.revisionId ? binding?.baselineSha256 : "") || summary?.delivery?.baseline_sha256 || "";
  const bind = useCallback((next: DocumentAgentBinding) => {
    if (next.sourceSha256 !== sourceSha256 || isExternal && next.revisionId !== plugin.pinned) return () => {};
    const owner = Symbol("document-agent-binding"); bindingOwner.current = owner;
    bindingRef.current = next;
    setBinding(previous => previous?.baselineSha256 === next.baselineSha256 && previous.selectedSourceItemId === next.selectedSourceItemId && previous.selectedLabel === next.selectedLabel && previous.selectedNodeId === next.selectedNodeId && previous.revisionId === next.revisionId ? previous : next);
    return () => { if (bindingOwner.current === owner) { bindingOwner.current = null; bindingRef.current = null; setBinding(null); } };
  }, [sourceSha256, isExternal, plugin.pinned]);
  const activeBinding = isExternal ? binding?.revisionId === plugin.pinned ? binding : null : binding?.revisionId ? null : binding;
  const show = useCallback((goal = "", scope?: "selected" | "document") => {
    setInitialGoal(goal); setOpened(true); setOpenRequest(value => value + 1);
    if (scope) setRequestedFeedbackScope(value => ({ id: (value?.id || 0) + 1, scope }));
  }, []);
  useEffect(() => {
    if (!isExternal || !plugin.state || !plugin.reader || !plugin.pinned) return;
    const intent = consumeReadingHandoffIntent({ projectId: route.projectId, documentId: route.documentId, sourceSha256,
      sessionId: route.pluginSessionId, revisionId: plugin.pinned });
    if (intent) show("", "document");
  }, [isExternal, plugin.state?.session_id, plugin.reader?.revision_id, plugin.pinned, route.projectId, route.documentId, route.pluginSessionId, sourceSha256, show]);
  const openStage = useCallback((value: SourceStage) => {
    if (!currentTask?.task_id || currentTask.source_sha256 && currentTask.source_sha256 !== sourceSha256) return;
    setStage({ ...value, taskId: currentTask.task_id, sourceSha256 });
    updateRoute({ task: "extraction", mode: "organize", checkpoint: value.stage === "MAP" ? "structure" : "list" });
    if (window.innerWidth < 1300) setOpened(false);
  }, [currentTask?.task_id, currentTask?.source_sha256, sourceSha256, updateRoute]);
  const receiveTask = useCallback((value: AgentLoopTask) => {
    if (value.source_sha256 && value.source_sha256 !== sourceSha256) return;
    setTask(value);
  }, [sourceSha256]);
  const acceptTask = useCallback((value: AgentLoopTask) => {
    if (isExternal || value.source_sha256 && value.source_sha256 !== sourceSha256) return;
    setOverride(value);
    receiveTask(value);
  }, [isExternal, sourceSha256, receiveTask]);
  const stageCheckpoint = route.checkpoint;
  const stageRouteActive = !isExternal && route.task === "extraction" && route.mode === "organize";
  const assessmentDraft = !isExternal && summary && !summary.delivery
    && currentTask?.source_sha256 === sourceSha256
    ? currentTask.stages?.find(item => item.stage === "ASSESSMENT") : undefined;
  const stageCurrent = route.task === "analysis" && assessmentDraft && currentTask
    ? { ...assessmentDraft, taskId: currentTask.task_id, sourceSha256, automatic: true }
    : stage && stageRouteActive && stage.sourceSha256 === sourceSha256
    && (!stage.automatic || !baseline && !summary?.delivery)
    && stageCheckpoint === (stage.stage === "MAP" ? "structure" : "list") ? stage : null;
  useEffect(() => {
    setStage(previous => previous && stageRouteActive && previous.sourceSha256 === sourceSha256
      && stageCheckpoint === (previous.stage === "MAP" ? "structure" : "list") ? previous : null);
  }, [stageRouteActive, stageCheckpoint, sourceSha256]);
  useEffect(() => {
    if (!stageRouteActive || !summary || summary.delivery || summary.deliveryError || baseline || bindingRef.current?.baselineSha256
      || currentTask?.source_sha256 && currentTask.source_sha256 !== sourceSha256
      || stageCurrent && !stageCurrent.automatic) return;
    const checkpoint = documentWorkCheckpoint({ ...summary, task: currentTask });
    if (stageCheckpoint === "diagnose" && checkpoint === "list") return;
    const first = currentTask?.stages?.find(item => item.stage === (checkpoint === "structure" ? "MAP" : "ITEMS"));
    if (stageCheckpoint !== checkpoint) updateRoute({ checkpoint }, { replace: true });
    setStage(previous => {
      if (!first || !currentTask) return null;
      if (previous?.automatic && previous.stage === first.stage && previous.taskId === currentTask.task_id
        && previous.sourceSha256 === sourceSha256) return previous;
      return { ...first, taskId: currentTask.task_id, sourceSha256, automatic: true };
    });
  }, [summary, baseline, currentTask, stageRouteActive, stageCheckpoint, stageCurrent, sourceSha256, updateRoute]);

  const returnToTable = () => {
    setStage(null);
    updateRoute({ checkpoint: "list" }, { replace: true });
  };

  const refreshSummary = useCallback(() => setRevision(value => value + 1), []);
  const updated = useCallback(() => {
    refreshSummary();
    bindingRef.current?.onUpdated();
    void refreshDocument();
  }, [refreshDocument, refreshSummary]);
  const context = useMemo(() => ({ bind, task: currentTask, acceptTask, show, openStage, historyHost, extractionActionsHost,
    producer: isExternal ? "EXTERNAL_PLUGIN" as const : "NATIVE" as const,
  }), [bind, currentTask, acceptTask, show, openStage, historyHost, extractionActionsHost, isExternal]);
  const root = `/api/projects/${encodeURIComponent(route.projectId)}/sor-documents/${encodeURIComponent(route.documentId)}/agent-structure/delivery/extraction-loop`;
  const sourceFileUrl = `/api/projects/${encodeURIComponent(route.projectId)}/sor-documents/${encodeURIComponent(route.documentId)}/file`;
  const delivery = summary?.delivery;
  const analysis = route.task === "analysis";
  const workingSource = !isExternal && delivery && (analysis || stageRouteActive && stageCheckpoint !== "diagnose")
    ? delivery : null;
  const showNext = Boolean(workingSource && !stageCurrent || route.task === "extraction" && assessmentDraft);
  const changePurpose = (purpose: "review" | "analysis") => updateRoute(purpose === "analysis"
    ? { task: "analysis" }
    : { task: "extraction", mode: "organize", checkpoint: "list" });
  const readyToExport = Boolean(workingSource && workingSource.pending_unit_count === 0);
  const nextAction = !analysis ? "进入需求分析" : readyToExport ? "导出 Excel" : "填写响应";
  const next = () => {
    if (!analysis) changePurpose("analysis");
    else if (readyToExport) updateRoute({ task: "export" });
    else setResponseFocusRequest(value => value + 1);
  };
  const stageLatest = stage && currentTask?.stages?.find(value => value.stage === stage.stage);
  const stageChanged = Boolean(stage && currentTask && (stage.taskId !== currentTask.task_id || !stageLatest || sourceStageVersion(stageLatest) !== sourceStageVersion(stage)));
  const confirmStage = (value: unknown) => { acceptTask(value as AgentLoopTask); returnToTable(); updated(); };
  const selectWork = (item: PluginWorkSummary | null) => {
    if (item?.session_id === route.pluginSessionId || !item && !isExternal) return;
    if (route.pluginSessionId && plugin.pinned) rememberViewedWork(route.projectId, route.documentId, sourceSha256, { producer: "EXTERNAL_PLUGIN", sessionId: route.pluginSessionId, revisionId: plugin.pinned });
    if (!item) { rememberViewedWork(route.projectId, route.documentId, sourceSha256, { producer: "NATIVE" }); updateRoute({ pluginSessionId: undefined, resultRevision: undefined }); return; }
    const selected = selectedPluginWork(route.projectId, route.documentId, sourceSha256, item);
    rememberViewedWork(route.projectId, route.documentId, sourceSha256, selected.work);
    updateRoute({ pluginSessionId: selected.work.sessionId, resultRevision: selected.work.revisionId,
      ...(route.task === "extraction" ? { mode: "organize", checkpoint: selected.checkpoint } : {}) });
  };
  return <DocumentAgentContext.Provider value={context}>
    <section className={`document-work-surface${opened ? " is-agent-open" : ""}`} aria-label={ui("文档任务与成果")} data-producer={isExternal ? "EXTERNAL_PLUGIN" : "NATIVE"} data-viewed-revision={isExternal ? plugin.pinned || "" : baseline}>
      <header className="document-work-status">
        <div className="document-work-current">
          {isExternal && plugin.state ? <span role="status">{!plugin.state.revision_id ? ui("尚无阶段成果") : !plugin.current && plugin.pinned ? ui("正在核对历史版本") : plugin.state.map_confirmation_required ? ui("待核对结构") : ui("成果已保存")}</span> : null}
          {!isExternal && <span className="document-work-phase" role="status">
            {summary?.taskError || (analysis && delivery && delivery.assessed_unit_count > 0
              ? ui("已分析 {0} / {1} 项", [delivery.assessed_unit_count, delivery.analysis_unit_count])
              : workflowLabel || (currentTask ? agentTaskLabel(currentTask, ui) : delivery ? documentDeliveryLabel(summary, ui) : summary ? ui("尚未发起任务") : ui("正在同步任务…")))}
          </span>}
          {!workingSource && route.task !== "extraction" && !opened && (!stageCurrent || stageCurrent.automatic && focusedStage?.stage === "DECOMPOSITION") && (focusedStage?.stage === "DECOMPOSITION" || focusedStage?.stage === "ASSESSMENT") &&
            <button type="button" className="button ghost compact" onClick={() => openStage(focusedStage)}>
              {sourceStagePresentation[focusedStage.stage].action}
            </button>}
        </div>
        <div className="document-work-actions">
          {!isExternal && workflowLabel && summary?.delivery && <span className="document-saved-label">v{summary.delivery.baseline_revision}</span>}
          {isExternal && Boolean(plugin.state?.versions.length) && <label className="work-version-picker"><select aria-label={ui("核对版本")} value={plugin.pinned || ""} onChange={event => plugin.selectRevision(event.target.value)}>{plugin.state!.versions.map(value => <option key={value.revision_id} value={value.revision_id}>v{value.number}{value.revision_id === plugin.state?.revision_id ? ui(" · 最新") : ""}</option>)}</select></label>}
          {!isExternal && route.task === "extraction" && <div className="document-work-primary" ref={setExtractionActionsHost} />}
          {(isExternal || summary?.pluginDraft) && <DocumentWorkPicker projectId={route.projectId} documentId={route.documentId} sourceSha256={sourceSha256}
            selectedSession={route.pluginSessionId} selectedTitle={plugin.state?.goal || undefined} summary={summary} onSelect={selectWork} />}
          {(isExternal || currentTask || baseline) && <button ref={trigger} type="button" className="button ghost compact" aria-expanded={opened}
            onClick={() => opened ? setOpened(false) : show()}><Icon name="spark" size={15} />{opened ? ui("收起详情") : ui("任务详情")}</button>}
          {showNext && <button type="button" className="button primary compact" onClick={next}>
            {ui(nextAction)}<Icon name="arrow" size={14} /></button>}
        </div>
      </header>
      {isExternal && plugin.error && <p className="agent-inline-notice is-error" role="alert">{plugin.error} <button className="button ghost compact" onClick={plugin.refresh}>{ui("重新同步")}</button></p>}
      {isExternal && plugin.notice && <p className="agent-inline-notice" role="status">{plugin.notice}</p>}
      {isExternal && plugin.state?.revision_id && plugin.pinned && !plugin.current && <p className="stage-update-notice" role="status">{ui("有新成果，正在核对的版本保持不变。")}<button className="button secondary compact" onClick={() => plugin.selectRevision(plugin.state!.revision_id!)}>{ui("查看最新成果")}</button></p>}
      <div className="document-work-layout">
        <div className="document-work-main">
          {!isExternal && !summary && <div className="document-loading" role="status"><Icon name="refresh" size={18} /><strong>{ui("正在读取当前文档成果")}</strong></div>}
          <div className="document-existing-surface" hidden={!isExternal && (Boolean(stageCurrent) || !summary)}>
            {isExternal ? <PluginWorkbench provider={plugin} projectId={route.projectId} documentId={route.documentId} sourceSha256={sourceSha256} documentName={selectedDocument!.file_name}/>
              : workingSource ? <section className="source-native-workspace source-shared-workspace" aria-label={ui("原文需求清单")}>
                <header className="source-shared-workspace-heading"><h1>{selectedDocument?.file_name}</h1></header>
                {!analysis && <SourceDocumentActions projectId={route.projectId} documentId={route.documentId}
                  sourceSha256={sourceSha256} mapArtifactId="" showBuild={false} showStatus={false} onUpdated={updated}
                  sourceFileUrl={sourceFileUrl} onInspectSource={() => updateRoute({ checkpoint: "diagnose" })} />}
                <NativeStructureReferenceDock
                  key="published-source-workbench" projectId={route.projectId} documentId={route.documentId} sourceSha256={sourceSha256} sourceFileUrl={sourceFileUrl}
                  activePage={sourcePage} onPageChange={setSourcePage} showSourcePreview mode="SOURCE_REQUIREMENTS"
                  purpose={analysis ? "analysis" : "review"} onChangePurpose={changePurpose}
                  initialReasoningState={workingSource} baselineRefreshSha={workingSource.baseline_sha256}
                  responseFocusRequest={responseFocusRequest} onDeliveryUpdated={refreshSummary} />
              </section> : children}
          </div>
          {stageCurrent && <section className="document-stage-workspace" aria-label={ui("阶段成果工作区")}>
            <header><h2>{ui(stageCurrent.stage === "MAP" ? "结构草稿" : stageCurrent.stage === "ITEMS"
              ? "条目草稿" : sourceStagePresentation[stageCurrent.stage].title)}</h2>
              {(!stageCurrent.automatic || stageCurrent.stage === "MAP" && !currentTask?.map_confirmation_required) &&
                <button className="button ghost compact" type="button" onClick={returnToTable}>{ui("返回需求表")}</button>}</header>
            {stageChanged && <p className="stage-update-notice" role="status">{ui("当前任务的阶段成果有更新，正在核对的版本保持不变。")}{stageLatest && <button type="button" className="button secondary compact" onClick={() => openStage(stageLatest)}>{ui("查看最新成果")}</button>}</p>}
            {stageCurrent.stage !== "DECOMPOSITION" ? <NativeStageWorkbench
              key={`${stageCurrent.taskId}:${sourceStageVersion(stageCurrent)}`}
              root={root} taskId={stageCurrent.taskId} stage={stageCurrent}
              projectId={route.projectId} documentId={route.documentId} sourceSha256={sourceSha256} sourceFileUrl={sourceFileUrl}
              activePage={sourcePage} onPageChange={setSourcePage} confirmationRequired={Boolean(!stageChanged && stageCurrent.taskId === currentTask?.task_id && currentTask.map_confirmation_required)}
              onConfirmed={confirmStage} />
              : <SourceDocumentStageResults root={root} taskId={stageCurrent.taskId} sourceSha256={sourceSha256}
                stages={[stageCurrent]} confirmationRequired={false}
                initialStage={stageCurrent.stage} workspace sourceFileUrl={sourceFileUrl} onConfirmed={confirmStage} />}
          </section>}
        </div>
        <aside className="document-agent-pane" hidden={!opened} aria-label={ui("Agent 任务工作区")}>
          {isExternal ? <ExternalAgentPanel provider={plugin} projectId={route.projectId} documentId={route.documentId} documentName={selectedDocument!.file_name} binding={activeBinding} openRequest={openRequest}
            requestedScope={requestedFeedbackScope || undefined}
            onClose={() => { setOpened(false); trigger.current?.focus(); }} onViewStage={(value, resultRevision) => { updateRoute({ task:"extraction",mode:"organize",checkpoint:value.stage === "MAP" ? "structure" : "list", ...(resultRevision ? {resultRevision} : {}) }); if (window.innerWidth < 1300) setOpened(false); }}/>
          : <SourceItemAgentLoop embedded projectId={route.projectId} documentId={route.documentId} sourceSha256={sourceSha256}
            baselineSha256={baseline} baselineRevision={baseline === summary?.delivery?.baseline_sha256 ? summary.delivery.baseline_revision : undefined} selectedSourceItemId={activeBinding?.selectedSourceItemId || ""}
            selectedLabel={activeBinding?.selectedLabel} documentName={selectedDocument?.file_name}
            mode={baseline ? "review" : "extract"} onUpdated={updated} onTaskChange={receiveTask}
            openRequest={openRequest} initialGoal={initialGoal} onOpenStage={openStage} taskOverride={override}
            historyHostRef={setHistoryHost} primaryExtractionAction={Boolean(extractionActionsHost)} startReady={Boolean(summary && !summary.deliveryError && !summary.taskError)}
            onClose={() => { setOpened(false); trigger.current?.focus(); }} />}
        </aside>
      </div>
    </section>
  </DocumentAgentContext.Provider>;
}
