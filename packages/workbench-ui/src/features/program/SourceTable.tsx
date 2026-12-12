import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ExternalLink, Maximize2, Table2, X } from "lucide-react";
import { api, message, programAsset, type RecordRow, type TableGrid } from "./program";
import { fullWidth, gridKey, range, type Outline } from "./outline";
import { useProgramLanguage } from "./language";
import { pageText, type Translate } from "./programLabels";

type Cell = TableGrid["cells"][number];

function value(cell?: Cell) {
  if (!cell) return null;
  const scripts = cell.scripts?.length ? cell.scripts : cell.script ? [cell.script] : [];
  if (!scripts.length) return cell.text;
  const chars = Array.from(cell.text);
  const pieces = [];
  let offset = 0;
  for (const { kind, start, end } of scripts) {
    if (start < offset || start >= end || end > chars.length) return cell.text;
    const Script = kind === "subscript" ? "sub" : "sup";
    pieces.push(chars.slice(offset, start).join(""),
      <Script key={start}>{chars.slice(start, end).join("")}</Script>);
    offset = end;
  }
  return <>{pieces}{chars.slice(offset).join("")}</>;
}

function headerFor(row: RecordRow, grid?: TableGrid) {
  // Row ranges for an inherited heading are in the origin's coordinates.
  // A later heading on the same form must never label an unbound leading row.
  if (!grid || fullWidth(row) || (row.pending_binding && !row.header_rows)) return {};
  // A repeated heading can keep its original reference. A mixed form, in
  // contrast, supplies an explicit band for each separately bound item.
  if (grid.header_rows && !row.header_rows && !grid.header_bands?.length)
    return { band: grid.header_rows };
  const origin = row.header_from || (!row.header_rows && !grid.header_rows && grid.header_from);
  if (origin && origin !== row.table) return { origin };
  return { band: row.header_rows || grid.header_rows };
}

type Header = TableGrid & { spans?: Map<Cell, number> };

function inheritedHeader(grid: TableGrid, width: number, band = grid.header_rows): Header | undefined {
  if (!band || band[0] < 1 || band[1] > grid.rows || band[1] < band[0]) return;
  if (grid.cols === width) return { ...grid, header_rows: band };

  // Unrelated sections can introduce extra tracks on the source page. Collapse
  // only boundaries that no cell of this complete heading band actually uses.
  const first = band[0] - 1;
  const cells = grid.cells.filter((cell) => cell.row < band[1] && cell.row + cell.rs > first);
  const cuts = [...new Set(cells.flatMap((cell) => [cell.col, cell.col + cell.cs]))].sort((a, b) => a - b);
  if (cuts.length !== width + 1 || cuts[0] !== 0 || cuts[width] !== grid.cols) return;
  const occupied = Array.from({ length: band[1] - first }, () => Array<boolean>(width).fill(false));
  const spans = new Map<Cell, number>();
  for (const cell of cells) {
    if (cell.row < first || cell.row + cell.rs > band[1]) return;
    const left = cuts.indexOf(cell.col);
    const right = cuts.indexOf(cell.col + cell.cs);
    for (let r = cell.row; r < cell.row + cell.rs; r++) {
      const row = occupied[r - first];
      if (row.slice(left, right).some(Boolean)) return;
      row.fill(true, left, right);
    }
    spans.set(cell, right - left);
  }
  if (occupied.some((row) => row.includes(false))) return;
  return { ...grid, header_rows: band, spans };
}

function nestedTables(grid: TableGrid, t: Translate) {
  const groups = new Map<Cell | undefined, { grid: TableGrid; title: string; index: number }[]>();
  grid.children?.forEach((child, i) => {
    const [r, c, rs, cs] = child.owner || [];
    const owner = child.page === grid.page ? grid.cells.find((cell) =>
      cell.row === r && cell.col === c && cell.rs === rs && cell.cs === cs) : undefined;
    const rLabel = owner && range(owner.row + 1, owner.row + owner.rs);
    const cLabel = owner && range(owner.col + 1, owner.col + owner.cs);
    const location = owner
      ? t("原表第 " + rLabel + " 行第 " + cLabel + " 列", "Row " + rLabel + ", column " + cLabel)
      : t("所属单元格待核对", "Check parent cell");
    const group = groups.get(owner) || [];
    group.push({ grid: child, title: t("内表 ", "Nested table ") + (i + 1) + " · " + location, index: i });
    groups.set(owner, group);
  });
  return groups;
}

type GridProps = {
  grid: TableGrid;
  head?: Header;
  row: RecordRow;
  rows: RecordRow[];
  pick: (r: RecordRow) => void;
  expanded: boolean;
  wholeSection?: boolean;
};

function Cells({ grid, head, row, rows, pick, expanded, wholeSection, nested }: GridProps & { nested?: string }) {
  const { t } = useProgramLanguage();
  const container = useRef<HTMLDivElement>(null);
  const columnLabels = useRef<HTMLTableSectionElement>(null);
  const [start, end] = row.rows || [0, 0];
  const children = useMemo(() => nestedTables(grid, t), [grid, t]);
  const cells = useMemo(() => {
    // A covered cell consumes no additional position. Sparse cells stay empty.
    const result = new Map<TableGrid, (Cell | undefined)[][]>();
    for (const table of head ? [head, grid] : [grid]) {
      const byPosition = new Map(table.cells.map((c) => [c.row * table.cols + c.col, c]));
      const until = Array<number>(table.cols).fill(0);
      const lines = Array.from({ length: table.rows }, (_, r) => {
        const values = [];
        for (let c = 0; c < table.cols; c++) {
          if (until[c] > r) continue;
          const cell = byPosition.get(r * table.cols + c);
          const rs = cell?.rs || 1;
          const cs = cell?.cs || 1;
          until.fill(r + rs, c, c + cs);
          values.push(cell);
          c += cs - 1;
        }
        return values;
      });
      result.set(table, lines);
    }
    return result;
  }, [grid, head]);
  useLayoutEffect(() => {
    const parent = container.current;
    const selected = parent?.querySelector<HTMLElement>('tr[aria-current="true"]');
    if (!selected || !parent) return;
    const top = parent.getBoundingClientRect().top + parent.clientTop;
    const bottom = top + parent.clientHeight;
    const visibleTop = top + (columnLabels.current?.getBoundingClientRect().height || 0);
    const target = selected.getBoundingClientRect();
    if (target.top < visibleTop || target.height > bottom - visibleTop) {
      parent.scrollTop += target.top - visibleTop;
    } else if (target.bottom > bottom) {
      parent.scrollTop += target.bottom - bottom;
    }
  }, [row, grid, head, expanded]);

  function innerTables(owner?: Cell) {
    return expanded && children.get(owner)?.map(({ grid: child, title, index }) => (
      <section key={title} className="pv-inner-grid" onClick={(event) => event.stopPropagation()}
        data-inner={nested ? undefined : index} aria-label={title} tabIndex={-1}>
        <p className={owner ? "" : "pv-caution"}>{title}　{child.rows}{t(" 行 × ", " rows × ")}{child.cols}{t(" 列", " columns")}</p>
        <Cells grid={child} row={row} rows={[]} pick={pick} expanded nested={title} />
      </section>
    ));
  }

  function line(table: TableGrid, r: number, inherited = false) {
    const item = inherited || nested ? undefined : rows.find((record) =>
      record.rows && record.rows[0] <= r + 1 && record.rows[1] >= r + 1);
    const active = !wholeSection && !inherited && !nested && start <= r + 1 && r + 1 <= end;
    const band = inherited || nested ? table.header_rows : headerFor(row, table).band;
    const applies = band && band[0] <= r + 1 && r + 1 <= band[1];
    const header = inherited || applies || table.header_bands?.some(([a, b]) => a <= r + 1 && r + 1 <= b);
    return (
      <tr key={r} data-source-id={item?.id} data-in-section={wholeSection && item ? true : undefined} aria-current={active} data-header={inherited || applies || undefined} className={(header ? "pv-cell-heading" : "") + (item ? " pv-selectable" : "")}
        onClick={item ? () => pick(item) : undefined}>
        <th scope="row">
          {item?.rows?.[0] === r + 1 ? (
            <button aria-label={t("定位第 " + range(...item.rows) + " 行", "Go to row " + range(...item.rows))} aria-pressed={active}>{r + 1}</button>
          ) : inherited ? t("原表头", "Header") : r + 1}
        </th>
        {cells.get(table)?.[r]?.map((cell, i) => (
          <td key={i} rowSpan={cell?.rs || 1} colSpan={(inherited && cell && head?.spans?.get(cell)) || cell?.cs || 1}
            className={!inherited && !nested && !active && r + 1 < start && r + (cell?.rs || 1) >= start ? "pv-shared" : ""}
            title={cell && t(
              "第 " + (r + 1) + " 行 · 第 " + (cell.col + 1) + " 列 · 跨 " + cell.rs + " 行 " + cell.cs + " 列",
              "Row " + (r + 1) + " · Column " + (cell.col + 1) + " · Span " + cell.rs + " × " + cell.cs,
            ) + (cell.source_text ? t(" · 首读 ", " · Initial reading ") + cell.source_text : "")}>
            {value(cell)}
            {cell?.review_reason && <small className="pv-cell-issue">{cell.review_reason}</small>}
            {cell && !inherited && innerTables(cell)}
          </td>
        ))}
      </tr>
    );
  }
  return (
    <div className={nested ? "pv-inner-content" : "pv-table-scroll"} tabIndex={nested ? undefined : 0}
      role={nested ? undefined : "region"} aria-label={nested ? undefined : t("滚动原表行列", "Scroll original table")} ref={container}>
      <table aria-label={nested || pageText(t, row.page) + t("原表", " table") + (expanded ? "" : t("预览", " preview"))}>
        <thead ref={columnLabels}>
          <tr>
            <th scope="col">{t("行 / 列", "Row / Col")}</th>
            {Array.from({ length: grid.cols }, (_, c) => <th scope="col" key={c}>{c + 1}</th>)}
          </tr>
        </thead>
        {head?.header_rows && (
          <tbody className="pv-inherited">
            {Array.from({ length: head.header_rows[1] - head.header_rows[0] + 1 },
              (_, i) => line(head, head.header_rows![0] + i - 1, true))}
          </tbody>
        )}
        <tbody>{Array.from({ length: grid.rows }, (_, r) => line(grid, r))}</tbody>
      </table>
      {innerTables()}
    </div>
  );
}

function Original({ base, caption, onClose, ...props }: Omit<GridProps, "expanded"> & {
  base: string; caption: string; onClose: () => void;
}) {
  const { t } = useProgramLanguage();
  const modal = useRef<HTMLDialogElement>(null);
  const { row, grid } = props;
  useEffect(() => {
    const el = modal.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog ref={modal} aria-label={t("原表数据", "Original table")} className="pv-modal pv-table-modal"
      onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <div className="pv-heading">
        <h2>{caption}</h2>
        <button aria-label={t("关闭原表", "Close original table")} onClick={onClose}><X /></button>
      </div>
      <div className="pv-grid-location">
        <p>
          <strong>{row.id}　PDF {pageText(t, row.page)}{row.rows && t(" · 第 " + range(...row.rows) + " 行", " · Row " + range(...row.rows))}</strong>
          {"　" + grid.rows + t(" 行 × ", " rows × ") + grid.cols + t(" 列", " columns") + (grid.continues ? t(" · 续表", " · Continued") : "")}
          {props.head && t(" · 沿用第 " + props.head.page + " 页表头", " · Header from page " + props.head.page)}
        </p>
        {grid.children?.map((child, i) => (
          <button key={i} title={child.rows + t(" 行 × ", " rows × ") + child.cols + t(" 列", " columns")}
            onClick={() => modal.current?.querySelector<HTMLElement>('[data-inner="' + i + '"]')?.focus()}>
            <Table2 />{t("定位内表", "Go to nested table")} {i + 1}
          </button>
        ))}
      </div>
      <Cells {...props} expanded />
      {row.shared_context && <p>{row.shared_context}</p>}
      <div className="pv-heading">
        <p>{props.wholeSection
          ? t("绿色标出本节内的表格行。选择一行可单独定位。", "Green rows belong to this section. Select a row to locate it.")
          : t("绿色标出当前条目的物理行。表内图片和识别疑点请核对原件。", "The selected rows are highlighted in green. Check images and uncertain text against the PDF.")}</p>
        <a href={programAsset(base + "/source#page=" + row.page)} target="_blank" rel="noreferrer">{t("PDF 原文", "Original PDF")} <ExternalLink /></a>
      </div>
    </dialog>
  );
}

type Props = {
  base: string;
  outline: Outline;
  rows: RecordRow[];
  selected?: RecordRow;
  precedingCaption?: string;
  wholeSection?: boolean;
  pick: (r: RecordRow) => void;
  jump: (r: RecordRow) => void;
};

export function SourceTable({ base, outline, rows, selected, precedingCaption, wholeSection, pick, jump }: Props) {
  const { t } = useProgramLanguage();
  const row = selected || rows[0];
  const [grid, setGrid] = useState<TableGrid>();
  const [remote, setRemote] = useState<{ url: string; grid?: TableGrid }>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const active = !!selected || !!wholeSection;
  const embedded = fullWidth(row);
  const table = row.table!;
  const objects = outline.figures.get(gridKey(row));
  const { band, origin } = headerFor(row, grid);
  const url = active && origin ? base + "/tables/" + encodeURIComponent(origin) : "";
  const source = remote?.url === url ? remote.grid : undefined;
  const head = useMemo(() => source && grid && inheritedHeader(source, grid.cols, row.header_rows),
    [source, grid, row.header_rows]);
  useEffect(() => {
    if (!active || grid || (embedded && !expanded)) return;
    let alive = true;
    setError("");
    void (async () => {
      try {
        const local = await api<TableGrid>(base + "/tables/" + encodeURIComponent(table));
        if (!alive) return;
        if (local.page !== row.page) throw new Error(t("表格页码与条目不符，请核对 PDF 原文。", "Page mismatch. Check the original PDF."));
        setGrid(local);
      } catch (e) {
        if (alive) setError(message(e));
      }
    })();
    return () => { alive = false; };
  }, [base, table, row.page, active, grid, attempt, embedded, expanded, t]);

  useEffect(() => {
    if (!url || remote?.url === url) return;
    let alive = true;
    void api<TableGrid>(url).then(
      (grid) => { if (alive) setRemote({ url, grid }); },
      () => { if (alive) setRemote({ url }); },
    );
    return () => { alive = false; };
  }, [url, remote?.url]);

  const caption = grid?.caption || row.table_caption || objects?.parts[0]?.table_caption ||
    t(objects?.title || "原表", "Original table · Page " + (objects?.parts[0]?.page || row.page));
  const compactTitle = precedingCaption && precedingCaption.replace(/\s+/g, "") === caption.replace(/\s+/g, "");
  const notes = row.shared_notes ?? grid?.shared_notes ?? [];
  if (embedded) return (
    <div className="pv-table-record">
      <small>
        {row.table_role === "section" ? t("表内标题", "Table heading") : row.table_role === "section_figure" ? t("表内图示", "Table figure") : t("表内条款", "Table clause")}
        {row.rows && t(" · 第 " + range(...row.rows) + " 行", " · Row " + range(...row.rows))}
      </small>
      {row.context && !row.context.includes("|") && <small>{row.context}</small>}
      <button onClick={() => setExpanded(true)}><Maximize2 />{t("查看原表", "Open table")}</button>
      {expanded && (error ? (
        <div role="alert" className="pv-error">{error}<button onClick={() => setAttempt(attempt + 1)}>{t("重试", "Retry")}</button></div>
      ) : grid ? (
        <Original base={base} caption={caption} onClose={() => setExpanded(false)}
          grid={grid} head={band ? undefined : head} row={row} rows={rows} pick={pick} wholeSection={wholeSection} />
      ) : <p role="status">{t("正在读取原表…", "Loading table…")}</p>)}
    </div>
  );
  return (
    <div className="pv-logical-table">
      <div className="pv-grid-title">
        <button className="pv-table-title" aria-pressed={active && !wholeSection} onClick={() => pick(row)}
          title={compactTitle ? caption : undefined}>
          <Table2 /><span>{compactTitle ? <>
            {active ? t("表格", "Table") : t("查看表格", "Show table")} · {pageText(t, row.page)} · {rows.length}{t(" 条记录", rows.length === 1 ? " item" : " items")}
          </> : caption}{row.table_role === "header" && t(" · 独立表头", " · Separate header")}</span>
        </button>
        {grid && active && (
          <button className="pv-open-table" onClick={() => setExpanded(true)}><Maximize2 />{t("查看原表", "Open table")}</button>
        )}
      </div>
      {!active && !compactTitle && (
        <button className="pv-table-summary" onClick={() => pick(row)}>
          {pageText(t, row.page)}　{rows.length > 1 ? rows.length + t(" 条记录 · ", " items · ") : ""}{t("查看表格与共同条件", "Show table and shared conditions")}
        </button>
      )}
      {active && (
        <>
          {objects && objects.parts.length > 1 && (
            <div className="pv-parts">
              {objects.parts.map((part) => (
                <button key={part.id} aria-pressed={part.table === table}
                  onClick={() => { if (part.table !== table) jump(part); }}>
                  {pageText(t, part.page)}{part.table === table ? t(" · 当前", " · Current") : ""}
                </button>
              ))}
            </div>
          )}
          {error ? (
            <div role="alert" className="pv-error">{error}<button onClick={() => setAttempt(attempt + 1)}>{t("重试", "Retry")}</button></div>
          ) : !grid ? (
            <p role="status">{t("正在读取原表…", "Loading table…")}</p>
          ) : (
            <>
              {head && !band && <p>{t("沿用第 " + head.page + " 页表头", "Header from page " + head.page)}</p>}
              {origin && !head && (remote?.url === url
                ? <p className="pv-caution">{t("表头未能载入，请回原表核对。", "Header unavailable. Check the original table.")}</p>
                : <p role="status">{t("正在读取前页表头…", "Loading prior header…")}</p>)}
              {!!grid.children?.length && <p>{t("含 " + grid.children.length + " 张内表，查看原表可核对合并行列。", "Nested tables · " + grid.children.length + ". Check merged cells in the original table.")}</p>}
              {band && (row.header_rows || (grid.header_bands?.length || 0) > 1) && (
                <p>{t("适用表头 · 第 " + range(...band) + " 行", "Header · Row " + range(...band))}</p>
              )}
              <Cells grid={grid} head={band ? undefined : head} row={row} rows={rows} pick={pick} expanded={false} wholeSection={wholeSection} />
              {expanded && (
                <Original base={base} caption={caption} onClose={() => setExpanded(false)}
                  grid={grid} head={band ? undefined : head} row={row} rows={rows} pick={pick} wholeSection={wholeSection} />
              )}
            </>
          )}
          <div className="pv-table-extra">
            {!wholeSection && row.rows && <p>{t("第 " + range(...row.rows) + " 行", "Row " + range(...row.rows))}{row.row_key && t("　行键 ", "　Row key ") + row.row_key}</p>}
            {row.shared_context && <p><b>{t("共同条件", "Shared conditions")}</b>　{row.shared_context}</p>}
            {!row.shared_context && !row.continuation_of && row.context && !row.context.includes("|") &&
              <p>{row.context}</p>}
            {!row.shared_context && row.context?.includes("|") && !grid?.header_rows && !head && (
              <p>{t("请在原表及原页核实表头和共同条件。", "Check the header and shared conditions against the source page.")}</p>
            )}
            {notes.map((note) => {
              const target = outline.records.get(note.id);
              return (
                <button key={note.id} disabled={!target} onClick={() => target && jump(target)}>
                  <span>{t("第 " + note.page + " 页表注", "Table note · Page " + note.page)}</span>　{note.text}
                </button>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
