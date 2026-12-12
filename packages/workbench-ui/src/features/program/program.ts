export type Task = {
  id: string;
  name: string;
  phase: string;
  message: string;
  done: number;
  total: number;
  pages?: number;
  items?: number;
  warnings?: number;
  knowledge: { name: string }[];
  version?: string;
  versions?: string[];
};
export type RecordRow = {
  id: string;
  kind: string;
  label?: string | null;
  section_path?: string[];
  caption?: string;
  references?: {
    kind: string; label: string; id: string; page: number | null;
    parameter?: string; span?: [number, number];
  }[];
  table_caption?: string;
  logical_table?: string;
  previous_table?: string;
  shared_context?: string;
  shared_notes?: { id: string; text: string; page: number; rows: [number, number]; table: string }[];
  text: string;
  context?: string;
  page: number;
  section: string;
  method: string;
  continuation_of?: string;
  continuation_side?: "before" | "after";
  table_role?: string;
  pending_binding?: boolean;
  review_reason?: string;
  header_from?: string;
  header_rows?: [number, number];
  row_key?: string;
  table?: string;
  rows?: [number, number];
};
export type ScriptSpan = { kind: string; start: number; end: number };
export type TableGrid = {
  page: number;
  rows: number;
  cols: number;
  owner?: [number, number, number, number];
  children?: TableGrid[];
  caption?: string;
  caption_ids?: string[];
  logical_table?: string;
  previous_table?: string;
  header_from?: string;
  header_rows?: [number, number];
  header_bands?: [number, number][];
  shared_notes?: RecordRow["shared_notes"];
  cells: {
    script?: ScriptSpan;
    scripts?: ScriptSpan[];
    source_text?: string;
    review_reason?: string;
    deviation?: { nominal: string; unit: string; upper: string; lower: string };
    row: number; col: number; rs: number; cs: number; text: string;
  }[];
  continues: boolean;
};
export type Decision = {
  category: string;
  classification: string;
  status?: string;
  analysis?: string;
  citation?: string;
  quote?: string;
};
export type Assessment = { decision: string; note: string };
export const reviewOptions = ["已核对", "需修订", "待澄清"];
export type Results = {
  version?: string;
  extraction_version?: string;
  reviews?: Record<string, Assessment>;
  excluded?: [number, string][];
  items: RecordRow[];
  results: Record<string, Decision>;
  warnings: [number, string][];
  meta: { model?: string; analysis_model?: string };
};
export type Delivery = Results & { version: string };
export const busy = (task: Task) => ["queued", "extracting", "analyzing"].includes(task.phase);
export const endpoint = (task: Task) => "/api/v3/tasks/" + task.id;
export const message = (e: unknown) =>
  e instanceof TypeError ? "无法连接本地服务，请检查启动窗口后重试。" :
    e instanceof Error ? e.message : "无法完成请求。";
export const requirements = ["功能", "质量", "约束", "项目", "过程"];
export async function api<T>(url: string, body?: FormData | object): Promise<T> {
  const r = await fetch(url, body instanceof FormData
    ? { method: "POST", body }
    : body ? {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      } : { cache: "no-store" });
  if (!r.ok) {
    const msg = await r.json().catch(() => ({}));
    throw new Error(typeof msg.detail === "string" ? msg.detail : "请求失败，请检查本地服务。");
  }
  return r.json();
}
