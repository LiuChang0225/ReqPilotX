import { useRef, useState } from "react";
import { ClipboardCheck, X } from "lucide-react";
import { useProgramLanguage } from "./language";
import type { AuditCheck, ExtractionAudit } from "./program";

const percent = (value: number) => (value * 100).toFixed(2) + "%";

export function AccuracyPanel({ audit, locate, sectionIds }: {
  audit: ExtractionAudit;
  sectionIds?: ReadonlySet<string>;
  locate: (page: number, id?: string) => void;
}) {
  const { t } = useProgramLanguage();
  const modal = useRef<HTMLDialogElement>(null);
  const [focus, setFocus] = useState("");
  const [tag, setTag] = useState("");
  const [filter, setFilter] = useState("all");
  const title = t("开发核对", "Development checks");
  const [showReference, setShowReference] = useState(false);
  const types: Record<string, string> = {
    source: t("原文单元", "Source unit"), requirement: t("应评主项", "Obligation"), condition: t("条件", "Condition"),
    structure: t("结构", "Structure"), uncertain: t("争议", "Open question"), excluded: t("排除", "Excluded"),
  };
  const labels = {
    partial: t("部分匹配", "Partial"), missing: t("漏提", "Missing"), unchecked: t("待核对", "Pending"),
    complete: t("完整", "Complete"), excluded: t("排除", "Excluded"),
  };
  const { summary, scope } = audit;
  const { source } = summary;
  const reference = summary.expected != null && (!source || showReference);
  const sourceView = !!source && !reference;
  const sample = scope === "holdout" ? t("留出整文", "Held-out document") :
    scope === "development" ? t("开发样本", "Development sample") :
      scope === "structure" ? t("结构节选", "Structure excerpt") : "";
  const checks = audit.checks.filter(row => (row.type === "source") === sourceView);
  const shared = new Map<string, number>();
  for (const check of checks) {
    const key = check.source_ids[0];
    if (key && check.type === "requirement" && check.tags.includes("误合"))
      shared.set(key, (shared.get(key) || 0) + 1);
  }
  const tooltip = t("查看当前拆解版本的开发核对记录", "View development checks for this extraction");
  const ratio = (value: number | null) => value == null ? t("待核对", "Pending") : percent(value);
  const flagged = (row: AuditCheck) => ["partial", "missing", "unchecked"].includes(row.status);
  const issues = checks.filter(flagged);
  const gaps = issues.filter((item) => item.type === "requirement");
  const local = sectionIds ? checks.filter(row => row.source_ids.some(id => sectionIds.has(id))) : [];
  const visible = filter === "section" && sectionIds ? local : filter === "issues" ? issues : filter === "gaps" ? gaps : checks;
  const list = visible.filter((row) => !tag || row.tags.includes(tag));
  const tags = Array.from(new Set(checks.flatMap((r) => r.tags)));
  function selectView(wantReference: boolean) {
    setShowReference(wantReference);
    const hasLocal = audit.checks.some(row => (row.type === "source") === (!!source && !wantReference)
      && row.source_ids.some(id => sectionIds?.has(id)));
    setFilter(hasLocal ? "section" : "all");
    setTag("");
    modal.current?.querySelector(".pv-audit-list")?.scrollTo?.(0, 0);
  }
  function open() {
    selectView(false);
    modal.current?.showModal();
  }
  function go(row: AuditCheck, id = row.source_ids[0]) {
    setFocus(row.id);
    modal.current?.close();
    locate(row.page, id);
  }
  return <>
    <button className="pv-flat pv-score" aria-label={title} title={tooltip} onClick={open}>
      <ClipboardCheck /><span>{title}</span>
    </button>
    <dialog ref={modal} className="pv-modal pv-checks" aria-label={title}>
      <div className="pv-heading">
        <h2>{title} <small>{sample}</small></h2>
        <button aria-label={t("关闭核对", "Close checks")} onClick={() => modal.current?.close()}><X /></button>
      </div>
      {source && summary.expected != null && <div className="pv-audit-tabs">
        <button aria-pressed={sourceView} onClick={() => selectView(false)}>{t("原文拆解", "Source extraction")}</button>
        <button aria-pressed={reference} onClick={() => selectView(true)}>{t("需求参考", "Requirement reference")}</button>
      </div>}
      {sourceView && source ? <>
        <div className="pv-measures">
          <div>{t("原文还原率", "Source fidelity")}<b>{ratio(source.restoration)}</b>
            {source.restored != null && <small>{source.restored} / {source.units}</small>}</div>
          <div>{t("拆分召回率", "Split recall")}<b>{ratio(source.split_recall)}</b>
            {source.segmented != null && <small>{source.segmented} / {source.units}</small>}</div>
          <div>{t("拆分精确率", "Split precision")}<b>{ratio(source.split_precision)}</b>
            {source.segmented != null && <small>{source.segmented} / {source.items}</small>}</div>
        </div>
        <div className="pv-audit-explanation">
          <p>{t("全文按原 PDF 标注核对，三项各以 95% 为目标。还原查内容和位置，拆分查边界、顺序和层级。",
            "Whole PDF against annotated source units. Target 95% each for content and position, boundary recall and boundary precision.")}</p>
          <small>{t("召回率按原文单元数计算，精确率按输出条目数计算。", "Recall uses annotated units. Precision uses output items.")}</small>
        </div>
      </> : reference ? <>
        {!source && <p>{t("尚无整文原文标注，原文还原和条目拆分暂不计分。", "No full source annotations. Source fidelity and splitting are unscored.")}</p>}
        <div className="pv-measures">
          {summary.linked != null && <div>{t("已关联核对点", "Linked checks")}<b>{summary.linked}/{summary.expected}</b></div>}
          <div>{t("可独立评审", "Independent decisions")}<b>{summary.complete}/{summary.expected}</b></div>
          <div>{t("部分匹配", "Partial")}<b>{summary.partial ?? gaps.filter(c => c.status === "partial").length}</b></div>
          <div>{t("缺少原文", "Missing")}<b>{summary.missing ?? gaps.filter(c => c.status === "missing").length}</b></div>
        </div>
        <div className="pv-audit-explanation">
          <p>{t("以下是预先标注的需求核对点。多个核对点可对应同一段原文，不影响原文拆解得分。",
            "Pre-labelled requirement checks can share a paragraph without affecting extraction scores.")}</p>
          {!!summary.shared_checks && !!summary.shared_sources && <small>{t(
            summary.shared_checks + " 个核对点共用 " + summary.shared_sources + " 条原文。",
            summary.shared_checks + " checks share " + summary.shared_sources + " source items.")}</small>}
        </div>
      </> : <p>{t("仅核对文档结构与原文冲突，未计算整文准确率。", "Structure sample only. No whole-document score.")}</p>}
      <div className="pv-audit-tools">
        <button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>{t("全部", "All")} {checks.length}</button>
        <button aria-pressed={filter === "issues"} onClick={() => setFilter("issues")}>{t("问题与待核", "Issues")} {issues.length}</button>
        {reference && <button aria-pressed={filter === "gaps"} onClick={() => setFilter("gaps")}>
          {t("主项缺口", "Obligation gaps")} {gaps.length}
        </button>}
        {!!local.length && <button aria-pressed={filter === "section"} onClick={() => setFilter("section")}>
          {t("本节关联", "In section")} {local.length}
        </button>}
        <select aria-label={t("问题类型", "Issue type")} value={tag} onChange={(e) => setTag(e.target.value)}>
          <option value="">{t("全部类型", "All types")}</option>
          {tags.map((x) => <option key={x}>{x}</option>)}
        </select>
      </div>
      <div className="pv-audit-list">
        {list.map((r) => <div key={r.id}>
          <button aria-current={r.id === focus} onClick={() => go(r,
            filter === "section" ? r.source_ids.find(id => sectionIds?.has(id)) : undefined)}>
            <span>{r.id} · P{r.page} · {types[r.type]}<b>{r.section}</b></span>
            <span><b data-issue={flagged(r)}>{labels[r.status]}</b> {r.tags.join(" · ")}
              {r.review_point && <strong className="pv-audit-point">{r.review_point}</strong>}
              {r.type === "requirement" && r.tags.includes("误合") && (shared.get(r.source_ids[0]) || 0) > 1 &&
                <small>{t("同一条原文关联 " + shared.get(r.source_ids[0]) + " 个核对点", shared.get(r.source_ids[0]) + " checks share this source item")}</small>}
              {r.excerpt && <span className="pv-audit-source">{r.excerpt}</span>}
              <small>{r.reason}</small>
            </span>
          </button>
          {r.source_ids.length > 1 && <details className="pv-audit-sources">
            <summary>{t("关联原文", "Source references")} · {r.source_ids.length}</summary>
            {r.source_ids.map((id) => <button key={id} onClick={() => go(r, id)}>{id}</button>)}
          </details>}
        </div>)}
        {!list.length && <p>{t("此筛选下没有记录", "No matching checks")}</p>}
      </div>
    </dialog>
  </>;
}
