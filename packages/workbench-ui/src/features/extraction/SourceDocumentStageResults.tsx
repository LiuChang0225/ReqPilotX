import { useUiCopy } from "../../shared/i18n/locale";
import { useEffect, useRef, useState } from "react";
import { request } from "../../shared/api/client";
import { Icon } from "../../shared/ui/Icon";
import { sourcePageLabel } from "./sourcePageLabel";
import { retainedCommand, settleCommand } from "./agentTaskTransport";
import { decisionLabel } from "./SourceItemReasoning";
import { sourceStagePresentation, sourceStageVersion, type SourceStage } from "./sourceDocumentStagePresentation";

export type { SourceStage } from "./sourceDocumentStagePresentation";
type StageExcerpt = { text: string; page?: number };
type StageEvidence = { fact_id: string; quote: string; document_name?: string; document_version?: string; page?: number };
export type StageRow = { node_id?: string; parent_id?: string | null; source_record_id?: string; title?: string; label?: string; kind?: string;
  source_display_id?: string; requirement_display_id?: string; requirementness?: string; requirement_kinds?: string[];
  ancestor_path?: string[]; pages?: number[]; source_form?: string; logical_table_scope_id?: string; source_content?: StageExcerpt[]; text_bindings?: StageExcerpt[]; source_text?: string;
  action?: string | null; scope_reviewed?: boolean; unit_id?: string; decision?: string | null; reason?: string | null; clarification_question?: string | null;
  children?: { singular_requirement_id: string; requirement_display_id: string; text: string; group_logic?: string; source_excerpts?: StageExcerpt[] }[]; evidence?: StageEvidence[] };
type Preview = { artifact_sha256: string; stage_version_id?: string; source_sha256: string; current?: boolean; rows: StageRow[]; total: number; next_offset: number | null };
function rowLabel(row: StageRow) {
  const label = row.source_display_id || row.label || "";
  const title = row.title || row.label || "原文内容";
  return label === title ? title : `${label} ${title}`.trim();
}

function stagePreviewUrl(root: string, taskId: string, stage: SourceStage, revisionId?: string, offset?: number) {
  const query = new URLSearchParams();
  if (offset !== undefined) query.set("offset", String(offset));
  if (revisionId) query.set("revision", revisionId);
  else if (stage.stage_version_id) query.set("stage_version_id", stage.stage_version_id);
  else query.set("artifact_sha256", stage.artifact_sha256);
  return `${root}/${encodeURIComponent(taskId)}/stages/${stage.stage}?${query}`;
}

function samePreview(value: Preview, stage: SourceStage, sourceSha256: string) {
  return value.source_sha256 === sourceSha256 && value.artifact_sha256 === stage.artifact_sha256 &&
    (!stage.stage_version_id || value.stage_version_id === stage.stage_version_id);
}

function rowPages(row: StageRow) {
  return row.pages?.length ? row.pages : [...new Set([...(row.source_content || []), ...(row.text_bindings || [])]
    .map(content => content.page).filter((page): page is number => Boolean(page)))];
}

function reviewRowStatus(row: StageRow, stage: SourceStage["stage"]) {
  if (stage === "ASSESSMENT") return decisionLabel(row.decision || "UNKNOWN");
  if (stage === "DECOMPOSITION") {
    if (!row.scope_reviewed) return "待核对";
    return row.action === "SPLIT" ? "已拆分" : "保留整条";
  }
  return row.requirementness === "REQUIREMENT" ? "需求" : row.requirementness === "NON_REQUIREMENT" ? "非需求" : "待判定";
}

function DerivedReviewDetail({ row, stage }: { row: StageRow; stage: SourceStage["stage"] }) {
  const ui = useUiCopy();
  return <div className="stage-derived-review">
    <strong>{reviewRowStatus(row, stage)}</strong>
    {row.reason && <p>{row.reason}</p>}
    {row.clarification_question && <p>{row.clarification_question}</p>}
    {row.children?.some(child => child.group_logic === "ANY_OF") && <p>{ui("备选条件组 · 核对任一项可满足的原文条件")}</p>}
    {!!row.children?.length && <ol className="stage-derived-list">{row.children.map(child => <li key={child.singular_requirement_id}>
      <strong>{child.requirement_display_id}</strong><p>{child.text}</p>
      {!!child.source_excerpts?.length && <details><summary>{ui("原文摘录")}</summary>{child.source_excerpts.map((excerpt, index) =>
        <blockquote key={index}>{excerpt.text}{excerpt.page ? <small>{sourcePageLabel([excerpt.page])}</small> : null}</blockquote>)}</details>}
    </li>)}</ol>}
    {!!row.evidence?.length && <ul className="stage-derived-list" aria-label={ui("引用依据")}>{row.evidence.map((citation, index) =>
      <li key={`${citation.fact_id}:${index}`}>
        <strong>{citation.document_name || citation.fact_id}</strong>
        {(citation.document_version || citation.page) && <small>{[citation.document_version, citation.page ? sourcePageLabel([citation.page]) : ""].filter(Boolean).join(" · ")}</small>}
        <blockquote>{citation.quote}</blockquote>
      </li>)}</ul>}
  </div>;
}

export function SourceDocumentStageResults({ root, taskId, sourceSha256, stages, confirmationRequired, onConfirmed, initialStage, workspace = false, sourceFileUrl, revisionId, onSelectionChange, confirmationDescription, confirmationLabel }: {
  root: string; taskId: string; sourceSha256: string; stages: SourceStage[]; confirmationRequired: boolean;
  onConfirmed: (value: unknown) => void;
  initialStage?: SourceStage["stage"]; workspace?: boolean; sourceFileUrl?: string;
  revisionId?: string; onSelectionChange?: (row: StageRow | null) => void;
  confirmationDescription?: string; confirmationLabel?: string;
}) {
  const ui = useUiCopy();
  const [selected, setSelected] = useState<SourceStage | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [sourcePage, setSourcePage] = useState(1);
  const [selectedRow, setSelectedRow] = useState(0);
  const pinned = stages.find(stage => stage.stage === initialStage);
  const pinnedVersion = pinned ? sourceStageVersion(pinned) : "";
  const key = `${root}:${taskId}:${sourceSha256}:${revisionId || ""}`;
  const selectionIdentity = `${key}:${selected?.stage || ""}:${selected ? sourceStageVersion(selected) : ""}`;
  const selectedIdentity = useRef(selectionIdentity); selectedIdentity.current = selectionIdentity;
  const select = (stage: SourceStage | null) => {
    setSelected(stage); setPreview(null); setSelectedRow(0); setError(""); setPending(false);
  };
  useEffect(() => { select(pinned || null); }, [key, initialStage, pinnedVersion]);
  useEffect(() => { onSelectionChange?.(preview?.rows[selectedRow] || null); }, [preview, selectedRow, onSelectionChange]);
  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    setPending(true); setError(""); setPreview(null);
    void request<Preview>(stagePreviewUrl(root, taskId, selected, revisionId), { signal: controller.signal })
      .then(value => {
        if (controller.signal.aborted) return;
        if (!samePreview(value, selected, sourceSha256)) throw new Error("阶段已更新，请重新同步后打开。");
        setSourcePage(value.rows[0] ? rowPages(value.rows[0])[0] || 1 : 1);
        setPreview(value);
      }).catch(cause => { if (!controller.signal.aborted) setError(cause.message); })
      .finally(() => { if (!controller.signal.aborted) setPending(false); });
    return () => controller.abort();
  }, [root, taskId, selected, sourceSha256, revisionId]);
  const more = async () => {
    if (!selected || preview?.next_offset == null) return;
    const current = selectionIdentity;
    setPending(true);
    try {
      const next = await request<Preview>(stagePreviewUrl(root, taskId, selected, revisionId, preview.next_offset));
      if (selectedIdentity.current !== current) return;
      if (!samePreview(next, selected, sourceSha256)) throw new Error("阶段已更新，请重新打开。");
      setPreview({ ...next, rows: [...preview.rows, ...next.rows] });
    } catch (cause) { if (selectedIdentity.current === current) setError(cause instanceof Error ? cause.message : "暂时无法读取。"); }
    finally { if (selectedIdentity.current === current) setPending(false); }
  };
  const confirm = async () => {
    if (!selected || selected.stage !== "MAP" || !preview) return;
    const current = selectionIdentity;
    setPending(true); setError("");
    const storageKey = `reqpilotx:confirm-map:${root}:${taskId}`;
    const signature = `${sourceSha256}:${preview.artifact_sha256}`;
    const commandId = retainedCommand(storageKey, signature);
    try {
      const value = await request(`${root}/${encodeURIComponent(taskId)}/confirm-map`, { method: "POST", body: JSON.stringify({
        command_id: commandId, expected_source_sha256: sourceSha256, expected_map_sha256: preview.artifact_sha256,
        ...(revisionId ? { expected_revision_id: revisionId } : {}),
      }) });
      settleCommand(storageKey, commandId);
      if (selectedIdentity.current === current) onConfirmed(value);
    } catch (cause) { settleCommand(storageKey, commandId, cause); if (selectedIdentity.current === current) setError(cause instanceof Error ? cause.message : "确认未保存。"); }
    finally { if (selectedIdentity.current === current) setPending(false); }
  };
  const stageRowsById = new Map((preview?.rows || []).map(row => [row.node_id, row]));
  const depthFor = (row: StageRow) => {
    if (row.ancestor_path?.length) return row.ancestor_path.length;
    let parent = row.parent_id, depth = 0;
    const seen = new Set<string>();
    while (parent && !seen.has(parent)) { seen.add(parent); depth += 1; parent = stageRowsById.get(parent)?.parent_id; }
    return depth;
  };
  const stageName = selected?.stage || "MAP";
  const derived = stageName === "DECOMPOSITION" || stageName === "ASSESSMENT";
  const region = sourceStagePresentation[stageName].region;
  const selectedRecord = preview?.rows[selectedRow];
  const canConfirm = stageName === "MAP" && confirmationRequired && preview?.current !== false;
  if (!stages.length) return null;
  return <section className="agent-stage-results" aria-label={ui("阶段成果")}>
    {!workspace && <strong>{ui("已可核对的成果")}</strong>}
    {(!workspace || stages.length > 1) && <div className="agent-stage-result-list">{stages.map(stage => {
      const showing = selected?.stage === stage.stage && sourceStageVersion(selected) === sourceStageVersion(stage);
      const presentation = sourceStagePresentation[stage.stage];
      return <button key={stage.stage} type="button" className="agent-stage-result"
        aria-pressed={showing} onClick={() => { if (!showing) select(stage); }}>
        <Icon name={presentation.icon} size={17} />
        <span>{presentation.action}<small>{ui("已保存 · 可核对")}</small></span>
        <em>{stage.count}{ui(" 项")}</em><Icon name="chevron" size={14} />
      </button>;
    })}</div>}
    {confirmationRequired && !preview && <p role="status">{ui("文档结构已形成，确认后继续提取条目；可先补充结构修改意见。")}</p>}
    {error && <p role="alert">{error}</p>}
    {workspace && preview ? <>
      {canConfirm && <section className="stage-approval-card" aria-label={ui("确认文档结构")}>
        <Icon name="requirement" size={19} /><div><strong>{ui("这一版结构是否可以继续？")}</strong><p>{confirmationDescription || ui("核对下面的结构与原页。确认后继续提取原文条目；有问题可在 Agent 协作中补充修改意见。")}</p></div>
        <button type="button" className="button primary" disabled={pending} onClick={() => void confirm()}>{confirmationLabel || ui("确认此结构并继续")}</button>
      </section>}
      <p className="stage-scope-note">
        {preview.current === false ? ui("历史阶段草稿") : ui("阶段草稿")}{ui(" · 已显示 ")}{preview.rows.length} / {preview.total}{ui(" 项")}
        {derived ? ui(" · 待工程师核对") : ui(" · 内容可核对，不代表全文或人工响应已完成")}
      </p>
      <div className="stage-review-layout">
        <div className={`stage-records${stageName === "ITEMS" ? " is-items" : ""}`} aria-label={region}>
          <table><thead><tr><th>{derived ? ui("需求") : ui("原文结构与内容")}</th>{stageName !== "MAP" && <th>{derived ? ui("核对状态") : ui("判定 / 类别")}</th>}<th>{ui("来源")}</th></tr></thead>
          <tbody>{preview.rows.map((row, index) => {
            const pages = rowPages(row);
            const depth = derived ? 0 : Math.min(depthFor(row), 6);
            return <tr key={row.unit_id || row.source_record_id || row.node_id || index} className={selectedRow === index ? "is-selected" : ""}>
              <td><button type="button" aria-pressed={selectedRow === index} style={{ paddingLeft: `${10 + depth * 12}px` }}
                onClick={() => { setSelectedRow(index); if (pages[0]) setSourcePage(pages[0]); }}>
                <Icon name={row.kind?.includes("TABLE") ? "matrix" : "document"} size={14} /><span>{rowLabel(row)}</span>
              </button></td>
              {stageName !== "MAP" && <td className="stage-item-classification">
                <strong>{row.requirement_display_id || row.source_display_id}</strong><span>{reviewRowStatus(row, stageName)}</span>
                {!derived && <small>{row.requirement_kinds?.map(kind => ({ FUNCTIONAL: "功能", QUALITY: "质量", CONSTRAINT: "约束", PROJECT: "项目", PROCESS: "过程" }[kind] || kind)).join(" / ")}</small>}
              </td>}
              <td>{sourcePageLabel(pages)}</td>
            </tr>;
          })}</tbody></table>
          {preview.next_offset !== null && <button type="button" className="button ghost compact" disabled={pending} onClick={() => void more()}>{ui("显示更多")}</button>}
        </div>
        <div className="stage-source-detail">
          {selectedRecord && <div className="stage-original-copy"><strong>{selectedRecord.title || selectedRecord.label || ui("原文内容")}</strong>
            {derived ? <DerivedReviewDetail row={selectedRecord} stage={stageName} /> : <p>{
              Boolean(selectedRecord.logical_table_scope_id || selectedRecord.source_form?.startsWith("TABLE"))
                ? ui("表格请对照原页核对表头、共享单元格与完整内容。")
                : selectedRecord.source_text || [...(selectedRecord.source_content || []), ...(selectedRecord.text_bindings || [])].map(c => c.text).join("\n")
            }</p>}
          </div>}
          {sourceFileUrl && (!derived || !!selectedRecord && rowPages(selectedRecord).length > 0) && <iframe title={ui("阶段原文 PDF 对照")} src={`/pdf-viewer?embedded=1&fit=page&pdf=${encodeURIComponent(sourceFileUrl)}&page=${sourcePage}`} />}
        </div>
      </div>
    </> : preview && <div aria-label={region}>
      <p>{preview.current === false ? ui("历史草稿") : ui("草稿")}{ui(" · 已显示 ")}{preview.rows.length} / {preview.total}{ui(" 项")}</p>
      {preview.rows.map((row, index) => <details key={row.unit_id || row.source_record_id || row.node_id || index}
        style={{ marginInlineStart: `${Math.min(depthFor(row), 6) * 12}px` }}>
        <summary>{rowLabel(row)}{row.requirement_display_id ? ` · ${row.requirement_display_id}` : ""}</summary>
        <p>{row.ancestor_path?.join(" / ")}{row.pages?.length ? ` · P${row.pages.join("、")}` : ""}</p>
        {derived ? <DerivedReviewDetail row={row} stage={stageName} /> : <>
          {row.requirementness && <p>{row.requirementness === "REQUIREMENT" ? ui("需求") : ui("非需求")} · {row.requirement_kinds?.map(kind => ({ FUNCTIONAL: "功能", QUALITY: "质量", CONSTRAINT: "约束", PROJECT: "项目", PROCESS: "过程" }[kind] || kind)).join(" / ")}</p>}
          <div style={{ whiteSpace: "pre-wrap" }}>{row.source_text || [...(row.source_content || []), ...(row.text_bindings || [])].map(c => c.text).join("\n")}</div>
        </>}
      </details>)}
      {preview.next_offset !== null && <button type="button" className="button ghost compact" disabled={pending} onClick={() => void more()}>{ui("显示更多")}</button>}
      {canConfirm && <button type="button" className="button primary compact" disabled={pending} onClick={() => void confirm()}>{ui("确认此结构并继续")}</button>}
    </div>}
    {pending && <p role="status">{ui("正在同步阶段成果…")}</p>}
  </section>;
}
