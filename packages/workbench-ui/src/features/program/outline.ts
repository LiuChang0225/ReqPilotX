import { requirements, type Delivery, type RecordRow } from "./program";

export type Stage = "source" | "requirements" | "analysis";
export type Section = {
  id: string;
  title: string;
  path: string[];
  ancestors: string[];
  start: number;
  end: number;
  from: number;
  to: number;
  children: Section[];
  front: boolean;
};
export type Visual = {
  id: string;
  title: string;
  kind: "图" | "表";
  // The first record on each distinct physical grid, in source order.
  parts: RecordRow[];
};
export const keyFor = (r: RecordRow) => r.continuation_of || r.id;
export const gridKey = (r: RecordRow) => r.logical_table || r.table || r.id;
export const range = (a: number, b: number) => a === b ? String(a) : a + "–" + b;
export const isRequirement = (doc: Delivery, r: RecordRow) =>
  requirements.includes(doc.results[keyFor(r)]?.category);
export const isTable = (row: RecordRow) => row.kind === "表" && !!row.table;
export const fullWidth = (row: RecordRow) =>
  ["section", "section_content", "section_figure"].includes(row.table_role || "");
export const frontMatter = (r: RecordRow) => ["封面", "目录", "文档标题", "前言"].includes(r.kind);

function sectionPath(row: RecordRow) {
  if (frontMatter(row)) return [row.kind];
  if (row.section_path) return row.section_path.filter(Boolean);
  // Earlier saved documents use an explicit path separator instead of an array.
  if (row.section && row.section !== "封面" && row.section !== "目录") return row.section.split(" / ");
  return row.kind === "章节" && row.text ? [row.text] : [];
}

export function buildOutline(data: Delivery) {
  const roots: Section[] = [];
  const sections: Section[] = [];
  const owner = new Map<string, Section>();
  const records = new Map<string, RecordRow>();
  const figures = new Map<string, Visual>();
  const tableNames = new Map<string, string>();
  const related = new Map<string, RecordRow[]>();
  const byPage = new Map<number, RecordRow[]>();
  const stack: Section[] = [];

  data.items.forEach((r, index) => {
    records.set(r.id, r);
    const page = byPage.get(r.page) || [];
    page.push(r);
    byPage.set(r.page, page);
    const parts = related.get(keyFor(r)) || [];
    parts.push(r);
    related.set(keyFor(r), parts);
    const path = sectionPath(r);
    // Never synthesize missing chapter levels from a printed number.
    const title = path.at(-1) || "第 " + r.page + " 页";
    const current = stack.at(-1);
    if (!current || current.title !== title || current.path.length !== path.length ||
        path.some((v, i) => current.path[i] !== v) || r.kind === "章节") {
      while (stack.length) {
        const parent = stack.at(-1)!;
        if (parent.path.length > 0 && parent.path.length < path.length &&
            parent.path.every((v, i) => v === path[i])) break;
        stack.pop();
      }
      const node: Section = {
        id: r.id, title, path, ancestors: stack.map((s) => s.id),
        start: index, end: index, from: r.page, to: r.page, children: [],
        front: frontMatter(r),
      };
      (stack.at(-1)?.children ?? roots).push(node);
      sections.push(node);
      stack.push(node);
    }
    for (const node of stack) {
      node.end = index;
      node.to = r.page;
    }
    owner.set(r.id, stack.at(-1)!);
    if (isTable(r) || r.kind === "图") {
      const id = gridKey(r);
      const table = isTable(r);
      const name = table ? r.table_caption : r.caption;
      const visual: Visual = figures.get(id) || {
        id, kind: table ? "表" : "图", title: name || (table ? "原表" : "原图") + " · 第 " + r.page + " 页",
        parts: [],
      };
      if (!visual.parts.length || visual.parts.at(-1)?.table !== r.table) visual.parts.push(r);
      figures.set(id, visual);
      if (r.table) tableNames.set(r.table, visual.title);
    }
  });
  const warningLocations = data.warnings.map(([page, warning]) => {
    const separator = " · ";
    const [key] = warning.split(separator, 1);
    const table = warning.includes(separator) ? tableNames.get(key) : undefined;
    const reason = table ? warning.slice(key.length + separator.length) : warning;
    const matches = (byPage.get(page) || []).filter((row) => (!table || row.table === key) &&
      (row.binding_issue === reason || row.review_reason?.split("\n").some((line) =>
        line === warning || line === reason)));
    return { page, text: table ? table + " · " + reason : warning, row: matches.length === 1 ? matches[0] : undefined };
  });
  const pending = data.items.filter((r) => needsCheck(r, records)).length;
  const primary = data.items.filter((r) => !r.continuation_of);
  const classified = primary.filter((r) => data.results[r.id]?.category);
  const undecided = classified.filter((r) => data.results[r.id].category === "待判定").length;
  const demands = classified.filter((r) => isRequirement(data, r));
  const analyzed = demands.filter((r) => !!data.results[r.id]?.status);
  const missing = primary.length - classified.length;
  const insufficient = analyzed.filter((r) => data.results[r.id].status === "证据不足").length;
  return {
    owner, roots, sections, records, figures, related, warningLocations, missing, pending, undecided,
    primary, demands, analyzed, insufficient, classified, reviews: Object.keys(data.reviews || {}).length,
  };
}
export type Outline = ReturnType<typeof buildOutline>;

export function stageMatches(stage: Stage, data: Delivery, row: RecordRow) {
  if (stage === "requirements") return isRequirement(data, row);
  if (stage === "analysis") return isRequirement(data, row) && !!data.results[keyFor(row)]?.status;
  return true;
}

function needsCheck(r: RecordRow, records: Map<string, RecordRow>) {
  return r.pending_binding || r.binding_issue || r.review_reason || r.method === "OCR" ||
    r.references?.some((ref) => !records.has(ref.id));
}

export function matches(
  r: RecordRow, data: Delivery, outline: Outline, filter: string, term: string,
) {
  const d = data.results[keyFor(r)];
  const review = data.reviews?.[keyFor(r)];
  const match = filter === "全部" || filter === r.kind ||
    (filter === "待核对" && needsCheck(r, outline.records)) ||
    (filter === "拆分条目" && r.split) ||
    (filter === "跨页关联" && (r.continuation_of || r.references?.some((ref) => ref.page && ref.page !== r.page))) ||
    (filter === "仅供回查" && r.references?.some((ref) => ref.navigation_only)) ||
    (filter === "逐行定位" && r.kind === "正文" && (r.parts?.length || 0) > 1) ||
    (filter === "未复核" && !review) || (filter === "有复核意见" && !!review) ||
    filter === review?.decision || (filter === "未分类" && !d?.category) ||
    (filter === "需求" && isRequirement(data, r)) || filter === d?.category || filter === d?.status;
  return match && (!term || [
    r.id, r.text, r.section, r.context, r.row_key, r.continuation_of, r.binding_issue, r.review_reason, r.caption,
    r.table_caption, r.shared_context, r.shared_notes?.map((n) => n.text).join(" "),
    d?.classification, d?.analysis, d?.quote, d?.citation, review?.note,
  ].join("\n").toLowerCase().includes(term));
}

// Keep each physical grid intact across list pagination. A collapsed cover or
// contents block still references each underlying record independently.
export type SourceBlock = { first: RecordRow; rows: RecordRow[]; node: Section };
export function sourceBlocks(rows: RecordRow[], outline: Outline) {
  const blocks: SourceBlock[] = [];
  const byId = new Map<string, number>();
  for (const row of rows) {
    const node = outline.owner.get(row.id)!;
    const prev = blocks.at(-1);
    const sameBlock = prev && prev.node === node &&
      ((isTable(row) && isTable(prev.first) && row.table === prev.first.table &&
        !fullWidth(row) && !fullWidth(prev.first) &&
        row.table_role !== "header" && prev.first.table_role !== "header") ||
        (node.front && frontMatter(row) && frontMatter(prev.first)));
    if (sameBlock) prev.rows.push(row);
    else blocks.push({ first: row, rows: [row], node });
    byId.set(row.id, blocks.length - 1);
  }
  return { blocks, byId };
}
