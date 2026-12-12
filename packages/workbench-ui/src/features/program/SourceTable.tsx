import { useEffect, useMemo, useRef, useState } from "react";
import { ExternalLink, Maximize2, Table2, X } from "lucide-react";
import { api, message, type RecordRow, type TableGrid } from "./program";
import { fullWidth, gridKey, range, type Outline } from "./outline";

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

function nestedTables(grid: TableGrid) {
  const groups = new Map<Cell | undefined, { grid: TableGrid; title: string; index: number }[]>();
  grid.children?.forEach((child, i) => {
    const [r, c, rs, cs] = child.owner || [];
    const owner = child.page === grid.page ? grid.cells.find((cell) =>
      cell.row === r && cell.col === c && cell.rs === rs && cell.cs === cs) : undefined;
    const location = owner
      ? "原表第 " + range(owner.row + 1, owner.row + owner.rs) + " 行第 " +
        range(owner.col + 1, owner.col + owner.cs) + " 列"
      : "所属单元格待核对";
    const group = groups.get(owner) || [];
    group.push({ grid: child, title: "内表 " + (i + 1) + " · " + location, index: i });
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
};

function Cells({ grid, head, row, rows, pick, expanded, nested }: GridProps & { nested?: string }) {
  const container = useRef<HTMLDivElement>(null);
  const [start, end] = row.rows || [0, 0];
  const children = useMemo(() => nestedTables(grid), [grid]);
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
  useEffect(() => {
    const parent = container.current;
    const selected = parent?.querySelector<HTMLElement>('tr[aria-current="true"]');
    if (!selected || !parent) return;
    const bounds = parent.getBoundingClientRect();
    const target = selected.getBoundingClientRect();
    if (target.top < bounds.top + 32 || target.bottom > bounds.bottom) {
      parent.scrollTop += target.top - bounds.top - Math.min(80, bounds.height / 4);
    }
  }, [row, grid, head, expanded]);

  function innerTables(owner?: Cell) {
    return expanded && children.get(owner)?.map(({ grid: child, title, index }) => (
      <section key={title} className="pv-inner-grid" onClick={(event) => event.stopPropagation()}
        data-inner={nested ? undefined : index} aria-label={title} tabIndex={-1}>
        <p className={owner ? "" : "pv-caution"}>{title}　{child.rows} 行 × {child.cols} 列</p>
        <Cells grid={child} row={row} rows={[]} pick={pick} expanded nested={title} />
      </section>
    ));
  }

  function line(table: TableGrid, r: number, inherited = false) {
    const item = !inherited && !nested && rows.find((record) =>
      record.rows && record.rows[0] <= r + 1 && record.rows[1] >= r + 1);
    const active = !inherited && !nested && start <= r + 1 && r + 1 <= end;
    const band = inherited || nested ? table.header_rows : headerFor(row, table).band;
    const applies = band && band[0] <= r + 1 && r + 1 <= band[1];
    const header = inherited || applies || table.header_bands?.some(([a, b]) => a <= r + 1 && r + 1 <= b);
    return (
      <tr key={r} aria-current={active} data-header={inherited || applies || undefined} className={(header ? "pv-cell-heading" : "") + (item ? " pv-selectable" : "")}
        onClick={item ? () => pick(item) : undefined}>
        <th scope="row">
          {item && !expanded ? (
            <button aria-label={"定位第 " + (r + 1) + " 行"}>{r + 1}</button>
          ) : inherited ? "原表头" : r + 1}
        </th>
        {cells.get(table)?.[r]?.map((cell, i) => (
          <td key={i} rowSpan={cell?.rs || 1} colSpan={(inherited && cell && head?.spans?.get(cell)) || cell?.cs || 1}
            className={!inherited && !nested && !active && r + 1 < start && r + (cell?.rs || 1) >= start ? "pv-shared" : ""}
            title={cell && "第 " + (r + 1) + " 行 · 第 " + (cell.col + 1) + " 列 · 跨 " + cell.rs + " 行 " + cell.cs + " 列" +
              (cell.source_text ? " · 首读 " + cell.source_text : "")}>
            {value(cell)}
            {cell?.review_reason && <small className="pv-cell-issue">{cell.review_reason}</small>}
            {cell && !inherited && innerTables(cell)}
          </td>
        ))}
      </tr>
    );
  }
  return (
    <div className={nested ? "pv-inner-content" : "pv-table-scroll"} tabIndex={nested ? undefined : 0} ref={container}>
      <table aria-label={nested || "第 " + row.page + " 页原表" + (expanded ? "" : "预览")}>
        <thead>
          <tr>
            <th scope="col">行 / 列</th>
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
  const modal = useRef<HTMLDialogElement>(null);
  const { row, grid } = props;
  useEffect(() => {
    const el = modal.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog ref={modal} aria-label="原表数据" className="pv-modal pv-table-modal"
      onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <div className="pv-heading">
        <h2>{caption}</h2>
        <button aria-label="关闭原表" onClick={onClose}><X /></button>
      </div>
      <div className="pv-grid-location">
        <p>
          <strong>{row.id}　PDF 第 {row.page} 页{row.rows && " · 第 " + range(...row.rows) + " 行"}</strong>
          {"　" + grid.rows + " 行 × " + grid.cols + " 列" + (grid.continues ? " · 续表" : "")}
          {props.head && " · 沿用第 " + props.head.page + " 页表头"}
        </p>
        {grid.children?.map((child, i) => (
          <button key={i} title={child.rows + " 行 × " + child.cols + " 列"}
            onClick={() => modal.current?.querySelector<HTMLElement>('[data-inner="' + i + '"]')?.focus()}>
            <Table2 />定位内表 {i + 1}
          </button>
        ))}
      </div>
      <Cells {...props} expanded />
      {row.shared_context && <p>{row.shared_context}</p>}
      <div className="pv-heading">
        <p>绿色标出当前条目的物理行。表内图片和识别疑点请核对原件。</p>
        <a href={base + "/source#page=" + row.page} target="_blank" rel="noreferrer">PDF 原文 <ExternalLink /></a>
      </div>
    </dialog>
  );
}

type Props = {
  base: string;
  outline: Outline;
  rows: RecordRow[];
  selected?: RecordRow;
  pick: (r: RecordRow) => void;
  jump: (r: RecordRow) => void;
};

export function SourceTable({ base, outline, rows, selected, pick, jump }: Props) {
  const row = selected || rows[0];
  const [grid, setGrid] = useState<TableGrid>();
  const [remote, setRemote] = useState<{ url: string; grid?: TableGrid }>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const active = !!selected;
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
        if (local.page !== row.page) throw new Error("表格页码与条目不符，请核对 PDF 原文。");
        setGrid(local);
      } catch (e) {
        if (alive) setError(message(e));
      }
    })();
    return () => { alive = false; };
  }, [base, table, row.page, active, grid, attempt, embedded, expanded]);

  useEffect(() => {
    if (!url || remote?.url === url) return;
    let alive = true;
    void api<TableGrid>(url).then(
      (grid) => { if (alive) setRemote({ url, grid }); },
      () => { if (alive) setRemote({ url }); },
    );
    return () => { alive = false; };
  }, [url, remote?.url]);

  const caption = grid?.caption || objects?.title || "原表";
  const notes = row.shared_notes ?? grid?.shared_notes ?? [];
  if (embedded) return (
    <div className="pv-table-record">
      <small>
        {row.table_role === "section" ? "表内标题" : row.table_role === "section_figure" ? "表内图示" : "表内条款"}
        {row.rows && " · 第 " + range(...row.rows) + " 行"}
      </small>
      {row.context && !row.context.includes("|") && <small>{row.context}</small>}
      <button onClick={() => setExpanded(true)}><Maximize2 />查看原表</button>
      {expanded && (error ? (
        <div role="alert" className="pv-error">{error}<button onClick={() => setAttempt(attempt + 1)}>重试</button></div>
      ) : grid ? (
        <Original base={base} caption={caption} onClose={() => setExpanded(false)}
          grid={grid} head={band ? undefined : head} row={row} rows={rows} pick={pick} />
      ) : <p role="status">正在读取原表…</p>)}
    </div>
  );
  return (
    <div className="pv-logical-table">
      <div className="pv-grid-title">
        <button className="pv-table-title" aria-pressed={active} onClick={() => pick(row)}>
          <Table2 /><span>{caption}{row.table_role === "header" && " · 独立表头"}</span>
        </button>
        {grid && active && (
          <button className="pv-open-table" onClick={() => setExpanded(true)}><Maximize2 />查看原表</button>
        )}
      </div>
      {!active ? (
        <button className="pv-table-summary" onClick={() => pick(row)}>
          第 {row.page} 页　{rows.length > 1 ? rows.length + " 条记录 · " : ""}查看表格与共同条件
        </button>
      ) : (
        <>
          {objects && objects.parts.length > 1 && (
            <div className="pv-parts">
              {objects.parts.map((part) => (
                <button key={part.id} aria-pressed={part.table === table}
                  onClick={() => { if (part.table !== table) jump(part); }}>
                  第 {part.page} 页{part.table === table ? " · 当前" : ""}
                </button>
              ))}
            </div>
          )}
          {error ? (
            <div role="alert" className="pv-error">{error}<button onClick={() => setAttempt(attempt + 1)}>重试</button></div>
          ) : !grid ? (
            <p role="status">正在读取原表…</p>
          ) : (
            <>
              {head && !band && <p>沿用第 {head.page} 页表头</p>}
              {origin && !head && (remote?.url === url
                ? <p className="pv-caution">表头未能载入，请回原表核对。</p>
                : <p role="status">正在读取前页表头…</p>)}
              {!!grid.children?.length && <p>含 {grid.children.length} 张内表，查看原表可核对合并行列。</p>}
              {band && (row.header_rows || (grid.header_bands?.length || 0) > 1) && (
                <p>适用表头 · 第 {range(...band)} 行</p>
              )}
              <Cells grid={grid} head={band ? undefined : head} row={row} rows={rows} pick={pick} expanded={false} />
              {expanded && (
                <Original base={base} caption={caption} onClose={() => setExpanded(false)}
                  grid={grid} head={band ? undefined : head} row={row} rows={rows} pick={pick} />
              )}
            </>
          )}
          <div className="pv-table-extra">
            {row.rows && <p>第 {range(...row.rows)} 行{row.row_key && "　行键 " + row.row_key}</p>}
            {row.shared_context && <p><b>共同条件</b>　{row.shared_context}</p>}
            {!row.shared_context && !row.continuation_of && row.context && !row.context.includes("|") &&
              <p>{row.context}</p>}
            {!row.shared_context && row.context?.includes("|") && !grid?.header_rows && !head && (
              <p>请在原表及原页核实表头和共同条件。</p>
            )}
            {notes.map((note) => {
              const target = outline.records.get(note.id);
              return (
                <button key={note.id} disabled={!target} onClick={() => target && jump(target)}>
                  <span>第 {note.page} 页表注</span>　{note.text}
                </button>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
