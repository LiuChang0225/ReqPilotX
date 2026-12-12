import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type SyntheticEvent } from "react";
import { ArrowUpRight, ChevronLeft, ChevronRight } from "lucide-react";
import { programAsset, type Delivery, type RecordRow } from "./program";
import { frontMatter, fullWidth, isTable, keyFor, sourceBlocks, type Outline, type Stage } from "./outline";
import { useProgramLanguage } from "./language";
import { pageText, sectionTitle, term } from "./programLabels";
import { PaperPreferences } from "./ProgramPaper";
import { SourceLinks } from "./SourceLinks";
import { SourceTable } from "./SourceTable";

type RowProps = {
  row: RecordRow;
  data: Delivery;
  stage: Stage;
  outline: Outline;
  jump: (r: RecordRow, origin?: RecordRow) => void;
};

function sourceText(row: RecordRow) {
  // The same offsets travel in both directions. They always refer to the
  // original paragraph, counted in Unicode code points, never to grid text.
  if (row.kind !== "正文" || !row.references?.some((ref) => ref.span)) return row.text;
  const chars = Array.from(row.text);
  const parts = [];
  let offset = 0;
  const refs = [...row.references].sort((a, b) => (a.span?.[0] || 0) - (b.span?.[0] || 0));
  for (const { parameter, span } of refs) {
    if (!parameter || !span) continue;
    const [start, end] = span;
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < offset || end <= start || end > chars.length) continue;
    const original = chars.slice(start, end).join("");
    if (original !== parameter) continue;
    parts.push(chars.slice(offset, start).join(""), <mark key={start}>{original}</mark>);
    offset = end;
  }
  return <>{parts}{chars.slice(offset).join("")}</>;
}

function Trace({ row, outline, jump }: Pick<RowProps, "row" | "outline" | "jump">) {
  const { t } = useProgramLanguage();
  const lines = row.kind === "正文" ? row.parts?.length : 0;
  const choices = Object.entries(row.parameter_candidates || {});
  const paused = row.review_reason || row.pending_binding;
  if (!row.split && !choices.length && !paused && !(lines && lines > 1)) return null;
  return (
    <div className="pv-trace" aria-label={t("原文依据", "Source context")} role="group">
      {row.split && <b>{t("同段共 " + row.split.count + " 条 · 当前第 " + row.split.index + " 条，可单独复核", "Item " + row.split.index + " of " + row.split.count + " in this paragraph · Review separately")}</b>}
      {lines && lines > 1 ? <span>{t("原页逐行高亮 · 共 " + lines + " 行", "Line highlights · " + lines + " lines")}</span> : null}
      {paused && <b className="pv-warn">{t("待核对 · 暂不自动判定", "Needs verification · Automatic decision on hold")}</b>}
      {choices.map(([key, ids]) => (
        <div key={key}>
          <span>{key}{t(" 尚未选定原表行，点击候选只查看原文。", " has no selected row. Click to inspect a candidate.")}</span>
          {ids.map((id) => {
            const target = outline.records.get(id);
            return target && <button key={id} onClick={() => jump(target, row)}>
              {t("候选", "Candidate")} · {pageText(t, target.page)} · {target.text} <ArrowUpRight />
            </button>;
          })}
        </div>
      ))}
    </div>
  );
}

function Findings({ row, data, stage, outline, jump, selected }: RowProps & { selected: boolean }) {
  const { t } = useProgramLanguage();
  const d = data.results[keyFor(row)];
  const review = data.reviews?.[keyFor(row)];
  return (
    <>
      {selected && <Trace row={row} outline={outline} jump={jump} />}
      <SourceLinks key={row.id} row={row} outline={outline} jump={jump} />
      {row.pending_binding && <small className="pv-caution">{t("归属待核对", "Verify parent item")}</small>}
      {row.binding_issue && <small className="pv-caution">{row.binding_issue}</small>}
      {row.review_reason && row.review_reason !== row.binding_issue && <small className="pv-caution">{row.review_reason}</small>}
      {!row.review_reason && row.method === "OCR" && <small className="pv-caution">{t("OCR 识别 · 请核对原页", "OCR · Check against the source page")}</small>}
      {review && (
        <div className="pv-assessment">
          <b>{row.continuation_of ? t("主项复核", "Primary review") : t("人工复核", "Review")} · {term(t, review.decision) || t("仅备注", "Note only")}</b>
          {review.note && <span>{review.note}</span>}
        </div>
      )}
      {d && (
        <div className="pv-decision">
          <b>{term(t, d.category)}</b>
          {(stage !== "source" || d.category === "待判定") && <span>{d.classification}</span>}
          {stage === "analysis" && (
            <div className="pv-analysis">
              <strong className={d.status === "符合" ? "pv-good" : d.status === "不符合" ? "pv-bad" : "pv-warn"}>
                {t("模型建议", "Model suggestion")} · {d.status && term(t, d.status)}
              </strong>
              {d.analysis && <span>{d.analysis}</span>}
              {d.quote && <blockquote>「{d.quote}」<cite>{d.citation}</cite></blockquote>}
            </div>
          )}
        </div>
      )}
    </>
  );
}

function OriginalVisual({ row, base }: { row: RecordRow; base: string }) {
  const { t } = useProgramLanguage();
  const kind = row.table_role === "section_figure" ? t("表内图示", "Table figure") : term(t, row.kind);
  const [failed, setFailed] = useState(false);
  // The PDF figure extractor includes its caption both in the crop and as the first text line.
  const printedCaption = row.kind === "图" && row.method === "PDF" && row.caption &&
    (row.text === row.caption || row.text.startsWith(row.caption + "\n"));
  return (
    <span className="pv-inline-figure">
      {!failed ? (
        <img src={programAsset(base + "/crop/" + encodeURIComponent(row.id))} alt={kind + " · " + pageText(t, row.page)}
          title={row.caption} aria-description={row.caption} loading="lazy" onError={() => setFailed(true)} />
      ) : <span>{t("请在 PDF 原页查看" + kind, "View " + kind + " in the original PDF")}</span>}
      {row.caption && (!printedCaption || failed) && <b>{row.caption}</b>}
    </span>
  );
}

type ListProps = {
  base: string;
  data: Delivery;
  outline: Outline;
  stage: Stage;
  rows: RecordRow[];
  selected?: RecordRow;
  wholeSection: boolean;
  followPdf: boolean;
  readFrom: (r: RecordRow) => void;
  pick: (r: RecordRow) => void;
  jump: (r: RecordRow, origin?: RecordRow) => void;
  clear: () => void;
};

const limit = 50;

// Ignore layout shifts, item jumps and nested table scrolls. A page takes over only
// after the old selection leaves view and the reader stops moving the source list.
function readingTarget(pane: HTMLElement, selected: RecordRow, outline: Outline) {
  const view = pane.getBoundingClientRect();
  if (!view.height || pane.scrollHeight <= pane.clientHeight) return;
  const visible = [];
  for (const el of pane.querySelectorAll<HTMLElement>("article[data-source-id]")) {
    const rect = el.getBoundingClientRect();
    if (rect.bottom <= view.top || rect.top >= view.bottom) continue;
    if (el.dataset.sourceId === selected.id) return;
    const row = outline.records.get(el.dataset.sourceId!);
    if (row) visible.push({ row, rect });
  }
  const bottom = pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 1;
  const target = bottom ? visible.at(-1) : visible.find(({ rect }) => rect.bottom >= view.top + view.height / 3);
  if (target && target.row.page !== selected.page) {
    return bottom ? visible.find(({ row }) => row.page === target.row.page)?.row : target.row;
  }
}

export function SourceList({ base, data, outline, stage, rows, selected, wholeSection, followPdf, readFrom, pick, jump, clear }: ListProps) {
  const { t } = useProgramLanguage();
  const list = useRef<HTMLDivElement>(null);
  const focusMove = useRef(false);
  const { syncPages } = useContext(PaperPreferences);
  const reading = useRef({ until: 0, timer: 0, id: "" });
  const { blocks, byId } = useMemo(() => sourceBlocks(rows, outline), [rows, outline]);
  const index = selected && byId.get(selected.id);
  const offset = Math.floor((index || 0) / limit) * limit;
  function stopFollowing() {
    window.clearTimeout(reading.current.timer);
    reading.current.until = 0;
  }
  useLayoutEffect(() => stopFollowing, [selected, rows, wholeSection, followPdf, syncPages]);
  function signalScroll(event: SyntheticEvent) {
    stopFollowing();
    if (!followPdf || !syncPages || !selected || (event.target as HTMLElement).closest(
      "dialog, input, textarea, select, [contenteditable], .pv-table-scroll",
    )) return;
    reading.current.until = Date.now() + 450;
  }
  function followScroll() {
    const pane = list.current;
    if (!pane || !selected || reading.current.until < Date.now()) return;
    window.clearTimeout(reading.current.timer);
    reading.current.timer = window.setTimeout(() => {
      stopFollowing();
      if (pane.ownerDocument.querySelector("dialog[open]")) return;
      const next = readingTarget(pane, selected, outline);
      if (!next) return;
      reading.current.id = next.id;
      readFrom(next);
    }, 125);
  }
  function move(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === "PageDown" || e.key === "PageUp") signalScroll(e);
    const target = e.target as HTMLElement;
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.nativeEvent.isComposing ||
        !["Home", "End", "ArrowUp", "ArrowDown", "Enter", " "].includes(e.key) ||
        target.closest("input, textarea, select, dialog, [contenteditable]") ||
        !target.matches(".pv-entry, .pv-row, .pv-table-title, .pv-selectable th button")) return;
    const id = target.closest<HTMLElement>("[data-source-id]")?.dataset.sourceId;
    const position = rows.findIndex((r) => r.id === (id || selected?.id));
    if (position < 0) return;
    if (e.key === "Enter" || e.key === " ") {
      if (wholeSection && target.matches(".pv-entry")) {
        e.preventDefault();
        pick(rows[position]);
      }
      return;
    }
    e.preventDefault();
    const next = e.key === "Home" ? 0 : e.key === "End" ? rows.length - 1 : position + (e.key === "ArrowDown" ? 1 : -1);
    if (!rows[next] || (!wholeSection && rows[next] === selected)) return;
    focusMove.current = true;
    pick(rows[next]);
  }
  useLayoutEffect(() => {
    if (focusMove.current) {
      list.current?.querySelector<HTMLElement>('[data-focus="true"]')?.focus({ preventScroll: true });
      focusMove.current = false;
    }
  }, [selected, wholeSection]);
  useEffect(() => {
    const parent = list.current;
    if (!parent) return;
    if (reading.current.id && reading.current.id === selected?.id) {
      reading.current.id = "";
      return;
    }
    const active = parent.querySelector<HTMLElement>('[data-focus="true"]');
    if (!active) {
      parent.scrollTop = 0;
      return;
    }
    const pane = parent.getBoundingClientRect();
    const item = active.getBoundingClientRect();
    if (wholeSection && index === 0) {
      parent.scrollTop = 0;
    } else if (item.top < pane.top || item.bottom > pane.bottom) {
      parent.scrollTop += item.top - pane.top - 8;
    }
  }, [selected, rows, offset, wholeSection, index]);
  return (
    <>
      <div className="pv-list" ref={list} onScroll={followScroll} onTouchMove={signalScroll}
        onWheel={(e) => { if (e.deltaY && !e.ctrlKey && !e.shiftKey) signalScroll(e); }}
        onPointerDown={(e) => { if (e.target === e.currentTarget) signalScroll(e); else stopFollowing(); }}
        onPointerMove={(e) => { if (e.buttons === 1 && e.target === e.currentTarget) signalScroll(e); }} aria-label={t("原文内容", "Source content")} onKeyDown={move}
        aria-description={t("↑↓ 切换条目，Home / End 到首尾", "Use ↑↓ to move, Home / End for first and last")}>
        {blocks.slice(offset, offset + limit).map(({ first, rows: members, node }, j) => {
          const active = offset + j === index;
          const record = active && selected ? selected : first;
          const previous = j ? blocks[offset + j - 1].first : undefined;
          const boundary = !j || blocks[offset + j - 1]?.node !== node;
          const title = first.kind === "章节" || first.table_role === "section";
          const front = frontMatter(first);
          const table = isTable(first) && !fullWidth(first);
          const issues = (r: RecordRow) => (
            <Findings row={r} selected={!wholeSection && selected?.id === r.id} data={data} stage={stage} outline={outline} jump={jump} />
          );
          return (
            <div key={first.id} className={"pv-unit" + (front ? " pv-front" : "")}>
              {boundary && !title && (front || (node.path.length > 0 && !first.label)) && (
                <div className="pv-section-title">
                  <b>{sectionTitle(t, node)}</b><small>{pageText(t, first.page)}</small>
                </div>
              )}
              {table ? (
                <article className="pv-entry" data-in-section={wholeSection || undefined} data-source-id={record.id} data-focus={active} tabIndex={active ? -1 : undefined}
                  aria-label={active ? record.id + " · " + pageText(t, record.page) : undefined}>
                  <SourceTable base={base} outline={outline} rows={members} wholeSection={wholeSection}
                    precedingCaption={!boundary && previous?.kind === "表题" && previous.page === first.page ? previous.text : undefined}
                    selected={active ? record : undefined} pick={pick} jump={jump} />
                  {active && issues(record)}
                </article>
              ) : members.map((row) => {
                const visual = row.kind === "图" || row.kind === "公式" || row.table_role === "section_figure" ||
                  (fullWidth(row) && row.text.includes("|"));
                const marked = row.id === selected?.id;
                const item = row.list_item;
                const parent = item?.parent_id && outline.records.get(item.parent_id);
                const parentIndex = parent ? byId.get(parent.id) : undefined;
                const showParent = parent && (parent.page !== row.page || parentIndex === undefined || parentIndex < offset) &&
                  (previous?.page !== row.page || previous.list_item?.parent_id !== parent.id);
                const path = item?.path.join(" › ");
                const depth = item && Number.isInteger(item.depth) && item.depth > 0 ? item.depth : undefined;
                const caption = row.kind === "表题" || row.kind === "图题";
                return (
                  <article key={row.id} data-in-section={wholeSection || undefined} data-source-id={row.id} data-focus={marked} tabIndex={marked ? -1 : undefined}
                    data-list-depth={depth} data-list-continuation={item?.continuation || undefined}
                    style={depth ? { "--list-depth": Math.min(6, depth) } as CSSProperties : undefined}
                    className={"pv-entry pv-text-entry" + (title ? " pv-chapter" : caption ? " pv-caption" : "")}>
                    <button className="pv-row" aria-pressed={marked && !wholeSection} tabIndex={marked || !selected ? 0 : -1}
                      aria-description={path || undefined} title={[row.id, pageText(t, row.page), path].filter(Boolean).join(" · ")}
                      onClick={(e) => { e.currentTarget.focus({ preventScroll: true }); pick(row); }}>
                      {!front && <span className="pv-page-tag" title={pageText(t, row.page)} aria-hidden="true">P{row.page}</span>}
                      {depth && <span className="pv-list-guides" aria-hidden="true" />}
                      {visual ? <OriginalVisual key={row.id} row={row} base={base} /> : (
                        <span className="pv-copy">
                          {showParent && <small className="pv-list-parent" title={parent.text}>
                            {t("承接 ", "From ")}{parent.list_item?.path.join(" › ") || parent.text} · P{parent.page}
                          </small>}
                          <span className="pv-body">{row.text ? sourceText(row) : t("查看原页图像", "View original page")}</span>
                        </span>
                      )}
                    </button>
                    {fullWidth(row) && marked && (
                      <SourceTable base={base} outline={outline} rows={[row]} selected={row} pick={pick} jump={jump} />
                    )}
                    {visual && row.text && !row.table && (row.text !== row.caption || row.kind === "图") && (
                      <details className="pv-caption-text">
                        <summary>{t(row.kind + "内识别文字", "Recognized text")}</summary>
                        <span>{row.text}</span>
                      </details>
                    )}
                    {issues(row)}
                  </article>
                );
              })}
            </div>
          );
        })}
        {!rows.length && (
          <div className="pv-center">
            <p>{t("当前范围没有匹配条目", "No matching items in this section")}</p>
            <button onClick={clear}>{t("查看全文", "View all")}</button>
          </div>
        )}
      </div>
      {blocks.length > limit && (
        <div className="pv-pager pv-batch">
          <button aria-label={t("上一组条目", "Previous group")} disabled={!offset} onClick={() => readFrom(blocks[offset - limit].first)}>
            <ChevronLeft />
          </button>
          {t("第 ", "Group ")}{Math.floor(offset / limit) + 1} / {Math.ceil(blocks.length / limit)}{t(" 组", "")}
          <button aria-label={t("下一组条目", "Next group")} disabled={offset + limit >= blocks.length}
            onClick={() => readFrom(blocks[offset + limit].first)}><ChevronRight /></button>
        </div>
      )}
    </>
  );
}
