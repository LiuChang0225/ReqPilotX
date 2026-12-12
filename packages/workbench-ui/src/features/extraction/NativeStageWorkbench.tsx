import { useEffect, useMemo, useState } from "react";
import { request } from "../../shared/api/client";
import type { SourceRequirementRecordDetailV1 } from "../../shared/api/contracts";
import { useUiCopy } from "../../shared/i18n/locale";
import { useWorkbenchHost, WorkbenchHostContext } from "../workspace/WorkbenchHostContext";
import { NativeStructureReferenceDock } from "./NativeStructureReferenceDock";
import { confirmSavedStageMap } from "./SourceDocumentStageResults";
import type { SourceStage } from "./sourceDocumentStagePresentation";
import type { SourceWorkbenchReadModel, SourceWorkbenchReader } from "./SourceWorkbenchReader";

type Props = {
  root: string;
  taskId: string;
  stage: SourceStage;
  projectId: string;
  documentId: string;
  sourceSha256: string;
  sourceFileUrl: string;
  activePage: number;
  onPageChange: (page: number) => void;
  confirmationRequired: boolean;
  onConfirmed: (value: unknown) => void;
};

export function NativeStageWorkbench({ root, taskId, stage, projectId, documentId, sourceSha256, sourceFileUrl,
  activePage, onPageChange, confirmationRequired, onConfirmed }: Props) {
  const ui = useUiCopy();
  const host = useWorkbenchHost();
  const readerHost = useMemo(() => ({ ...host, readOnly: true }), [host]);
  const [model, setModel] = useState<SourceWorkbenchReadModel | null>(null);
  const [error, setError] = useState("");
  const [confirming, setConfirming] = useState(false);
  const path = `${root}/${encodeURIComponent(taskId)}/stages/${stage.stage}`;
  const query = stage.stage_version_id
    ? `stage_version_id=${encodeURIComponent(stage.stage_version_id)}`
    : `artifact_sha256=${encodeURIComponent(stage.artifact_sha256)}`;
  useEffect(() => {
    const controller = new AbortController();
    setModel(null);
    setError("");
    void request<SourceWorkbenchReadModel & { artifact_sha256: string }>(`${path}/reader?${query}`, { signal: controller.signal })
      .then(value => {
        if (controller.signal.aborted) return;
        if (value.source_sha256 !== sourceSha256 || value.artifact_sha256 !== stage.artifact_sha256
          || stage.stage_version_id && value.revision_id !== stage.stage_version_id) throw new Error("阶段已更新，请重新同步后打开。");
        setModel(value);
      }).catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [path, query, sourceSha256, stage.artifact_sha256, stage.stage_version_id]);

  const reader = useMemo<SourceWorkbenchReader | null>(() => model && ({
    ...model,
    loadRecord: (sourceId: string, signal?: AbortSignal) =>
      request<SourceRequirementRecordDetailV1>(`${path}/records/${encodeURIComponent(sourceId)}?${query}`, { signal }),
    feedbackCapability: { supported: false, enabled: false },
    saveFeedback: async () => { throw new Error("请在任务详情中提交意见。"); },
  }), [model, path, query]);
  const confirm = async () => {
    setConfirming(true);
    setError("");
    try {
      onConfirmed(await confirmSavedStageMap(root, taskId, sourceSha256, stage.artifact_sha256));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "确认未保存。");
    } finally {
      setConfirming(false);
    }
  };
  return <>
    {confirmationRequired && reader && <button type="button" className="button primary compact"
      disabled={confirming} onClick={() => void confirm()}>{ui("确认此结构并继续")}</button>}
    {error && <p role="alert">{ui(error)}</p>}
    {!reader && !error && <p role="status">{ui("正在同步阶段成果…")}</p>}
    {reader && <WorkbenchHostContext.Provider value={readerHost}>
      <NativeStructureReferenceDock
        sourceReader={reader} projectId={projectId} documentId={documentId} sourceSha256={sourceSha256}
        sourceFileUrl={sourceFileUrl} activePage={activePage} onPageChange={onPageChange}
        pageCount={reader.reference.visual_summary.page_count} showSourcePreview
        mode={stage.stage === "MAP" ? "STRUCTURE" : "SOURCE_REQUIREMENTS"} purpose={stage.stage === "ASSESSMENT" ? "analysis" : "review"} />
    </WorkbenchHostContext.Provider>}
  </>;
}
