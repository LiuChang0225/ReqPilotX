import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowUpRight, ChevronLeft, ChevronRight, Link2 } from "lucide-react";
import { type Delivery, type RecordRow } from "./program";
import { frontMatter, fullWidth, isTable, keyFor, sourceBlocks, type Outline, type Stage } from "./outline";
import { SourceTable } from "./SourceTable";

type RowProps = {
  row: RecordRow;
  data: Delivery;
  stage: Stage;
  outline: Outline;
  jump: (r: RecordRow, origin?: RecordRow) => void;
};

function sourceText(row: RecordRow) {
  if (!row.text) return "查看原页图像";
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

function Links({ row, outline, jump }: Pick<RowProps, "row" | "outline" | "jump">) {
  const related = outline.related.get(keyFor(row)) || [];
  if (!row.references?.length && related.length < 2) return null;
  return (
    <div className="pv-links">
      {related.map((other) => row.id !== other.id && (
        <button key={other.id} onClick={() => jump(other, row)}>
          <Link2 />{row.continuation_side === "before" && other.id === row.continuation_of
            ? "归属次页" : other.continuation_side === "before"
              ? "前页表尾" : other.continuation_of ? "续段" : "主项"} · 第 {other.page} 页
        </button>
      ))}
      {row.references?.map((ref, i) => {
        const target = outline.records.get(ref.id);
        const name = ref.label || ref.kind;
        const label = ref.parameter && !name.includes(ref.parameter) ? name + " · " + ref.parameter : name;
        return target ? (
          <button key={i} onClick={() => jump(target, row)} title={target.row_key || target.label || undefined}>
            {label} · 第 {target.page} 页 <ArrowUpRight />
          </button>
        ) : <small key={i} className="pv-warn">{label} · 待定位</small>;
      })}
    </div>
  );
}

function Findings({ row, data, stage, outline, jump }: RowProps) {
  const d = data.results[keyFor(row)];
  const review = data.reviews?.[keyFor(row)];
  return (
    <>
      <Links row={row} outline={outline} jump={jump} />
      {row.pending_binding && <small className="pv-caution">归属待核对</small>}
      {row.review_reason && <small className="pv-caution">{row.review_reason}</small>}
      {!row.review_reason && row.method === "OCR" && <small className="pv-caution">OCR 识别 · 请核对原页</small>}
      {review && (
        <div className="pv-assessment">
          <b>{row.continuation_of ? "主项复核" : "人工复核"} · {review.decision || "仅备注"}</b>
          {review.note && <span>{review.note}</span>}
        </div>
      )}
      {d && (
        <div className="pv-decision">
          <b>{d.category}</b>
          {stage !== "source" && <span>{d.classification}</span>}
          {stage === "analysis" && (
            <div className="pv-analysis">
              <strong className={d.status === "符合" ? "pv-good" : d.status === "不符合" ? "pv-bad" : "pv-warn"}>
                模型建议 · {d.status}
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
  const [failed, setFailed] = useState(false);
  return (
    <span className="pv-inline-figure">
      {!failed ? (
        <img src={base + "/crop/" + encodeURIComponent(row.id)} alt={(row.table_role === "section_figure" ? "表内图示" : row.kind) + " · 第 " + row.page + " 页"}
          loading="lazy" onError={() => setFailed(true)} />
      ) : <span>请在 PDF 原页查看{row.table_role === "section_figure" ? "表内图示" : row.kind}</span>}
      {row.caption && <b>{row.caption}</b>}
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
  pick: (r: RecordRow) => void;
  jump: (r: RecordRow, origin?: RecordRow) => void;
  clear: () => void;
};

const limit = 50;

export function SourceList({ base, data, outline, stage, rows, selected, pick, jump, clear }: ListProps) {
  const list = useRef<HTMLDivElement>(null);
  const { blocks, byId } = useMemo(() => sourceBlocks(rows, outline), [rows, outline]);
  const index = selected && byId.get(selected.id);
  const offset = Math.floor((index || 0) / limit) * limit;
  useEffect(() => {
    const parent = list.current;
    if (!parent) return;
    const active = parent.querySelector<HTMLElement>('[data-focus="true"]');
    if (!active) {
      parent.scrollTop = 0;
      return;
    }
    const pane = parent.getBoundingClientRect();
    const item = active.getBoundingClientRect();
    if (item.top < pane.top || item.bottom > pane.bottom) {
      parent.scrollTop += item.top - pane.top - 8;
    }
  }, [selected, rows, offset]);
  return (
    <>
      <div className="pv-list" ref={list} aria-label="原文内容">
        {blocks.slice(offset, offset + limit).map(({ first, rows: members, node }, j) => {
          const active = offset + j === index;
          const record = active && selected ? selected : first;
          const boundary = !j || blocks[offset + j - 1]?.node !== node;
          const title = first.kind === "章节" || first.table_role === "section";
          const front = frontMatter(first);
          const table = isTable(first) && !fullWidth(first);
          const issues = (r: RecordRow) => (
            <Findings row={r} data={data} stage={stage} outline={outline} jump={jump} />
          );
          return (
            <div key={first.id} className={"pv-unit" + (front ? " pv-front" : "")}>
              {boundary && !title && (front || (node.path.length > 0 && !first.label)) && (
                <div className="pv-section-title">
                  <b>{node.title}</b><small>第 {first.page} 页</small>
                </div>
              )}
              {table ? (
                <article className="pv-entry" data-focus={active}>
                  <SourceTable base={base} outline={outline} rows={members}
                    selected={active ? record : undefined} pick={pick} jump={jump} />
                  {active && issues(record)}
                </article>
              ) : members.map((row) => {
                const visual = row.kind === "图" || row.kind === "公式" || row.table_role === "section_figure" ||
                  (fullWidth(row) && row.text.includes("|"));
                const marked = row.id === selected?.id;
                const caption = row.kind === "表题" || row.kind === "图题";
                return (
                  <article key={row.id} data-focus={marked}
                    className={"pv-entry" + (title ? " pv-chapter" : caption ? " pv-caption" : "")}>
                    <button className="pv-row" aria-pressed={marked}
                      onClick={() => pick(row)} title={row.id + " · 第 " + row.page + " 页"}>
                      {!front && <span className="pv-page-tag">{row.page}</span>}
                      {visual ? <OriginalVisual key={row.id} row={row} base={base} /> : (
                        <span className="pv-body">{sourceText(row)}</span>
                      )}
                    </button>
                    {fullWidth(row) && marked && (
                      <SourceTable base={base} outline={outline} rows={[row]} selected={row} pick={pick} jump={jump} />
                    )}
                    {visual && row.text && !row.table && row.text !== row.caption && (
                      <details className="pv-caption-text">
                        <summary>{row.kind}内识别文字</summary>
                        <span>{row.text}</span>
                      </details>
                    )}
                    {row.context && !row.table && <small className="pv-context">{row.context}</small>}
                    {issues(row)}
                  </article>
                );
              })}
            </div>
          );
        })}
        {!rows.length && (
          <div className="pv-center">
            <p>当前范围没有匹配条目</p>
            <button onClick={clear}>查看全文</button>
          </div>
        )}
      </div>
      {blocks.length > limit && (
        <div className="pv-pager pv-batch">
          <button aria-label="上一组条目" disabled={!offset} onClick={() => pick(blocks[offset - limit].first)}>
            <ChevronLeft />
          </button>
          第 {Math.floor(offset / limit) + 1} / {Math.ceil(blocks.length / limit)} 组
          <button aria-label="下一组条目" disabled={offset + limit >= blocks.length}
            onClick={() => pick(blocks[offset + limit].first)}><ChevronRight /></button>
        </div>
      )}
    </>
  );
}
