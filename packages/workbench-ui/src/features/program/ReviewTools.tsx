import { useEffect, useRef, useState } from "react";
import { Check, ChevronLeft, ChevronRight, ExternalLink, LoaderCircle, Minus, MoveHorizontal, Plus, X } from "lucide-react";
import { message, programAsset, reviewOptions, type RecordRow, type Assessment } from "./program";

import { term, pageText } from "./programLabels";
import { ProgramPaper } from "./ProgramPaper";
import { useProgramLanguage } from "./language";

export function ReviewDialog({ row, initial, onSave, onClose }: {
  row: RecordRow;
  initial?: Assessment;
  onSave: (draft: Assessment) => Promise<void>;
  onClose: () => void;
}) {
  const { t } = useProgramLanguage();
  const modal = useRef<HTMLDialogElement>(null);
  const [decision, setDecision] = useState(initial?.decision || "");
  const [note, setNote] = useState(initial?.note || "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const changed = decision !== (initial?.decision || "") || note.trim() !== (initial?.note || "");
  useEffect(() => {
    const el = modal.current!;
    el.showModal();
    return () => el.close();
  }, []);
  async function save() {
    setSaving(true);
    setError("");
    try {
      await onSave({ decision, note: note.trim() });
    } catch (e) {
      setSaving(false);
      setError(message(e));
    }
  }
  return (
    <dialog ref={modal} aria-label={t("人工复核", "Review")} className="pv-modal"
      onCancel={(e) => { e.preventDefault(); if (!saving) onClose(); }}>
      <div className="pv-heading">
        <h2>{t("人工复核", "Review")}</h2>
        <button aria-label={t("关闭", "Close")} disabled={saving} onClick={onClose}><X /></button>
      </div>
      <div className="pv-excerpt">
        <strong>{row.id}　{pageText(t, row.page)}</strong>
        {row.continuation_of && <p>{row.continuation_side === "before" ? t("表尾归属次页", "Table belongs to the next page") : t("跨页续段", "Continuation")}{t("，意见将保存到主项 ", ". Review saved to ")}{row.continuation_of}</p>}
        {row.rows && <p>{t("第 ", "Row ")}{row.rows[0]}{row.rows[0] !== row.rows[1] && "–" + row.rows[1]}{t(" 行", "")}{row.row_key && t("　行键 ", " · Key ") + row.row_key}</p>}
        <span>{row.table && row.kind === "表" ? row.table_caption || row.row_key || t("按原表复核", "Check original table") : row.text || t("查看原页图像", "View original page")}</span>
      </div>
      <label>
        {t("工程师决定", "Engineering decision")}
        <select value={decision} disabled={saving} onChange={(e) => setDecision(e.target.value)}>
          <option value="">{t("未选择", "No decision")}</option>
          {reviewOptions.map((item) => <option key={item} value={item}>{term(t, item)}</option>)}
        </select>
      </label>
      <label>
        {t("复核备注", "Review note")}
        <textarea value={note} rows={3} maxLength={1000} disabled={saving}
          placeholder={t("可选，最多 1000 字", "Optional, up to 1,000 characters")} onChange={(e) => setNote(e.target.value)} />
      </label>
      <p>{t("保存后生成新版本和对应的 Excel。复核意见单独记录，保留原文和模型判断。", "Saving creates a new version and workbook. Reviews are stored separately from source and model results.")}</p>
      {error && <div role="alert" className="pv-error">{error}</div>}
      <div className="pv-actions">
        {initial && (
          <button disabled={saving} onClick={() => { setDecision(""); setNote(""); }}>{t("清空意见", "Clear review")}</button>
        )}
        <button className="pv-action" disabled={!changed || saving} onClick={save}>
          {saving ? <LoaderCircle className="pv-spin" /> : <Check />}
          {saving ? t("正在生成新版本", "Creating version") : t("保存复核", "Save review")}
        </button>
      </div>
    </dialog>
  );
}


export function PdfPane({ items, regions, section, onSelect, base, page, id, last, go, excluded, inert }: {
  section?: { ids: ReadonlySet<string>; pages: string };
  items: RecordRow[]; regions?: import("./program").Regions; onSelect: (id: string) => void;
  base: string; page: number; id?: string; last: number; go: (p: number) => void; excluded?: string; inert?: boolean;
}) {
  const { t } = useProgramLanguage();
  const [zoom, setZoom] = useState(0);
  const src = programAsset(base + "/page/" + page + (!regions && id ? "?item=" + encodeURIComponent(id) : ""));
  return (
    <section className="pv-doc" aria-label={t("原文定位", "Source location")} tabIndex={-1} inert={inert}>
      <div className="pv-bar">
        <a href={programAsset(base + "/source#page=" + page)} target="_blank" rel="noreferrer">
          {t("PDF 原文", "Original PDF")} <ExternalLink />
        </a>
        <div className="pv-pager">
          <button aria-label={t("上一页", "Previous page")} disabled={page <= 1} onClick={() => go(page - 1)}><ChevronLeft /></button>
          <input
            key={page} aria-label={t("跳转页码", "Go to page")} inputMode="numeric" defaultValue={page}
            onFocus={(e) => e.target.select()}
            onKeyDown={(e) => {
              if (e.key === "Enter") e.currentTarget.blur();
              if (e.key === "Escape") { e.currentTarget.value = String(page); e.currentTarget.blur(); }
            }}
            onBlur={(e) => {
              const value = Number(e.target.value);
              e.target.value = String(page);
              if (value && value !== page) go(value);
            }}
          />
          / {last}
          <button aria-label={t("下一页", "Next page")} disabled={page >= last} onClick={() => go(page + 1)}><ChevronRight /></button>
        </div>
        <div className="pv-pager pv-zoom">
          <button aria-label={t("缩小", "Zoom out")} disabled={!zoom} onClick={() => setZoom(zoom <= 100 ? 0 : zoom - 25)}><Minus /></button>
          <button aria-pressed={!zoom} aria-label={t("适应整页", "Fit page")} title={t("适应整页", "Fit page")} onClick={() => setZoom(0)}>
            {zoom ? zoom + "%" : t("整页", "Fit")}
          </button>
          <button aria-label={t("放大", "Zoom in")} disabled={zoom >= 250} onClick={() => setZoom(zoom ? zoom + 25 : 125)}><Plus /></button>
          <button aria-label={t("适应页宽", "Fit width")} title={t("适应页宽", "Fit width")} aria-pressed={zoom === 100} onClick={() => setZoom(100)}>
            <MoveHorizontal />
          </button>
        </div>
      </div>
      <ProgramPaper key={src} id={id} sectionIds={section?.ids} items={items} regions={regions} onSelect={onSelect} src={src} page={page} zoom={zoom} />
      <div className="pv-location">
        {section && regions ? <>
          <i className="pv-section-key" />{t("整节", "Section")} · {pageText(t, section.pages)} · {section.ids.size}{t(" 条", " items")}
        </> : id ? <><i />{id}　{t("原文定位", "Location")}</> : excluded || t("第 " + page + " 页 · 原页对照", "Page " + page)}
      </div>
    </section>
  );
}
