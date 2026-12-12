import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  ArrowLeft, Check, ChevronLeft, ChevronRight, Download, LoaderCircle, PanelLeft, PanelRight,
  RefreshCw, Search, X,
} from "lucide-react";
import {
  api, busy, endpoint, message, requirements, reviewOptions, type Assessment,
  type Delivery, type RecordRow, type Results, type Task,
} from "./program";
import {
  buildOutline, frontMatter, keyFor, matches, stageMatches, type Section, type Stage,
} from "./outline";
import { OutlinePanel, Structure } from "./OutlinePanel";
import { PdfPane, ReviewDialog } from "./ReviewTools";
import { SourceList } from "./SourceList";

type Props = {
  job: Task;
  version: string;
  changeVersion: (v: string) => void;
  onPublished: (v: string) => void;
};

export function Review(props: Props) {
  const { job, version } = props;
  const base = endpoint(job);
  const [snapshot, setSnapshot] = useState<Delivery>();
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const data = snapshot?.version === version ? snapshot : undefined;
  useEffect(() => {
    if (data) return;
    let alive = true;
    setLoadError("");
    api<Results>(base + "/items?version=" + encodeURIComponent(version))
      .then((v) => {
        if (v.version && v.version !== version) throw new Error("条目版本与所选版本不一致，请重新加载。");
        if (alive) setSnapshot({ ...v, version });
      })
      .catch((e) => { if (alive) setLoadError(message(e)); });
    return () => { alive = false; };
  }, [base, version, data, attempt]);

  if (!data) return (
    <div className="pv-center">
      {loadError ? (
        <>
          <p role="alert">{loadError}</p>
          <button onClick={() => setAttempt(attempt + 1)}><RefreshCw />重新加载条目</button>
          {version !== job.version && <button onClick={() => props.changeVersion("")}>返回最新版</button>}
        </>
      ) : <span role="status"><LoaderCircle className="pv-spin" />正在读取条目</span>}
    </div>
  );
  return <Workbench {...props} data={data} setData={setSnapshot} />;
}

type Position = {
  scope: string;
  page: number;
  id?: string;
  search: string;
  filter: string;
  stage: Stage;
};

const preference = "reqpilotx-v3-split";
const clampWidth = (w: number) => Math.min(60, Math.max(32, w));
function initialWidth() {
  try { return clampWidth(Number(localStorage.getItem(preference)) || 46); }
  catch { return 46; }
}

function Workbench({ job, version, data, setData, changeVersion, onPublished }: Props & {
  data: Delivery; setData: (data: Delivery) => void;
}) {
  const base = endpoint(job);
  const latest = version === job.version;
  const versions = job.versions?.length ? job.versions : [version];
  const index = versions.indexOf(version) + 1;
  const outline = useMemo(() => buildOutline(data), [data]);
  const [position, setPosition] = useState<Position>(() => {
    const first = data.items.find((r) => !frontMatter(r) && (r.kind === "章节" || !!r.label)) || data.items[0];
    return { scope: "", page: first?.page || 1, id: first?.id, filter: "全部", search: "", stage: "source" };
  });
  const [back, setBack] = useState<Position[]>([]);
  const [editing, setEditing] = useState(false);
  const [published, setPublished] = useState("");
  const [warnings, setWarnings] = useState(false);
  const [showTree, setShowTree] = useState(() => window.innerWidth > 930);
  const [showPdf, setShowPdf] = useState(true);
  const [width, setWidth] = useState(initialWidth);
  const workspace = useRef<HTMLDivElement>(null);
  const { stage, search, filter, page } = position;
  const structure = stage === "structure";
  const scope = position.scope ? outline.owner.get(position.scope) : undefined;
  const selected = position.id ? outline.records.get(position.id) : undefined;
  const node = selected && outline.owner.get(selected.id);
  const searchTerm = search.trim().toLowerCase();
  const rows = useMemo(() =>
    data.items.filter((r, i) => (!scope || (i >= scope.start && i <= scope.end)) &&
      stageMatches(stage, data, r) && matches(r, data, outline, filter, searchTerm)),
    [data, outline, scope, stage, filter, searchTerm]);
  const current = selected ? rows.indexOf(selected) : -1;
  const kinds = useMemo(() => [...new Set(data.items.map((r) => r.kind))], [data]);
  const excluded = data.excluded?.find(([p]) => p === page)?.[1];
  const hasClassification = outline.classified.length > 0;
  const hasAnalysis = outline.analyzed.length > 0;
  const type = hasAnalysis ? "分析稿" : hasClassification ? "分类稿" : "拆解稿";

  useEffect(() => {
    if (!published) return;
    const timer = setTimeout(() => setPublished(""), 3500);
    return () => clearTimeout(timer);
  }, [published]);

  function pinWhileReading() {
    if (busy(job) && latest) changeVersion(version);
  }
  function pick(r: RecordRow) {
    pinWhileReading();
    setPosition((prev) => ({ ...prev, id: r.id, page: r.page }));
  }
  function navigate(next: Partial<Position>, keep = true) {
    pinWhileReading();
    const state = { ...position, ...next };
    const section = outline.owner.get(state.scope);
    const term = state.search.trim().toLowerCase();
    const visible = data.items.filter((r, i) => (!section || (i >= section.start && i <= section.end)) &&
      stageMatches(state.stage, data, r) && matches(r, data, outline, state.filter, term));
    const target = keep && selected && visible.includes(selected) ? selected : visible[0];
    setPosition({ ...state, id: target?.id, page: target?.page || section?.from || page });
    setWarnings(false);
  }
  function chooseSection(section?: Section) {
    if (window.innerWidth <= 930) setShowTree(false);
    navigate({ scope: section?.id || "", filter: "全部", search: "" }, !section);
  }
  function changeStage(next: Stage) {
    if (next !== stage) navigate({ stage: next, search: "", filter: "全部" });
  }
  function jump(row: RecordRow, origin?: RecordRow) {
    pinWhileReading();
    if (window.innerWidth <= 930) setShowTree(false);
    const from = origin ? { ...position, page: origin.page, id: origin.id } : position;
    if (structure || from.id !== row.id)
      setBack((prev) => [...prev.slice(-15), from]);
    setPosition({
      scope: "", filter: "全部", search: "", stage: "source", page: row.page, id: row.id,
    });
    setWarnings(false);
  }
  function goToPage(value: number) {
    pinWhileReading();
    const next = Math.max(1, Math.min(job.pages || 1, Math.round(value) || page));
    const target = rows.find((r) => r.page === next);
    const anchor = data.items.find((r) => r.page === next);
    if (!target && anchor) jump(anchor);
    else setPosition({ ...position, page: next, id: target?.id });
    setShowPdf(true);
    setWarnings(false);
  }
  function focusFilter(next: string, targetStage: Stage = "source") {
    navigate({ scope: "", stage: targetStage, filter: next, search: "" });
  }
  async function saveReview(review: Assessment) {
    if (!selected || !latest || busy(job)) throw new Error("请切换到最新版本再复核。");
    const next = await api<Delivery>(base + "/review", { version, id: keyFor(selected), ...review });
    if (!next.version) throw new Error("保存响应缺少版本，请重新加载核查。");
    if (!matches(selected, next, outline, filter, searchTerm)) {
      setPosition({ ...position, filter: "全部", search: "" });
    }
    setData(next);
    setPublished(next.version);
    setEditing(false);
    onPublished(next.version);
  }

  const stages: { id: Stage; label: string; detail: string; enabled: boolean; hint?: string }[] = [
    { id: "structure", label: "文档结构", detail: String(outline.sections.length), enabled: true,
      hint: "按来源顺序显示章节与文档分区" },
    { id: "source", label: "原文条目", detail: String(data.items.length), enabled: true,
      hint: "包括文控内容、标题、图表和跨页记录" },
    { id: "requirements", label: "需求清单", enabled: hasClassification,
      detail: hasClassification ? String(outline.demands.length) : "待分类",
      hint: hasClassification ? "只显示分类为需求的主项和相应续段" : "本版尚无分类结果" },
    { id: "analysis", label: "知识分析", enabled: hasAnalysis,
      detail: hasAnalysis ? outline.analyzed.length + "/" + outline.demands.length :
        !job.knowledge.length ? "无知识库" : hasClassification && !outline.demands.length ? "无需求" : "待分析",
      hint: hasAnalysis ? "已分析主项 / 需求主项" : "仅在本版存在知识分析结论时开放" },
  ];
  const panel = { data, outline, selected, scope, onSection: chooseSection, jump, goToPage };
  const hasFilters = !!scope || !!search || filter !== "全部";
  const isReadOnly = busy(job) || !latest;
  const saveWidth = (size: number) => {
    setWidth(clampWidth(size));
    try { localStorage.setItem(preference, String(clampWidth(size))); } catch { /* Session only. */ }
  };

  return (
    <>
      <div className="pv-stage-bar">
        <button className="pv-icon" aria-label={showTree ? "收起导航" : "展开导航"} title="切换原文导航"
          aria-pressed={showTree} onClick={() => setShowTree(!showTree)}><PanelLeft /></button>
        <nav aria-label="阶段成果" className="pv-stages">
          {stages.map((item) => (
            <button key={item.id} disabled={!item.enabled} title={item.hint} aria-label={item.label}
              aria-current={item.id === stage} onClick={() => changeStage(item.id)}>
              {item.label}<small>{item.detail}</small>
            </button>
          ))}
        </nav>
        <div className="pv-version">
          <button className="pv-flat" aria-pressed={showPdf} aria-label="原件对照" onClick={() => setShowPdf(!showPdf)}>
            <PanelRight /><span>原件对照</span>
          </button>
          <select aria-label="交付版本" value={version} onChange={(e) => changeVersion(e.target.value)}>
            {versions.map((v, n) => (
              <option key={v} value={v}>V{n + 1}{v === job.version ? "（最新）" : "（只读）"}</option>
            ))}
          </select>
          <a href={base + "/excel?version=" + encodeURIComponent(version)} title={"下载当前查看的 V" + index + " 需求矩阵"}>
            <Download />导出 Excel
          </a>
        </div>
      </div>
      <div className={"pv-grid" + (showTree ? "" : " pv-no-tree") + (showPdf ? "" : " pv-no-pdf")}
        ref={workspace} style={{ "--pdf": width + "fr", "--reading": (100 - width) + "fr" } as CSSProperties}>
        <OutlinePanel {...panel} />
        <section className="pv-reading" aria-label="审阅工作区">
          {structure ? (
            <Structure {...panel} />
          ) : (
            <>
              <div className="pv-tools">
                <label>
                  <Search />
                  <input type="search" aria-label="搜索" placeholder={scope ? "在本节查找" : "查找编号、原文或依据"}
                    value={search} onChange={(e) => navigate({ search: e.target.value })} />
                </label>
                <select aria-label="筛选条目" value={filter} onChange={(e) => navigate({ filter: e.target.value })}>
                  <option value="全部">全部条目</option>
                  <option value="待核对">待核对</option>
                  <optgroup label="人工复核">
                    {["未复核", "有复核意见", ...reviewOptions].map((v) => <option key={v}>{v}</option>)}
                  </optgroup>
                  <optgroup label="需求判断">
                    {[...(stage === "source" ? ["未分类", "需求", "非需求", "待判定"] : []), ...requirements]
                      .map((v) => <option key={v}>{v}</option>)}
                  </optgroup>
                  {hasAnalysis && (
                    <optgroup label="分析结论">
                      {["符合", "部分符合", "不符合", "证据不足"].map((v) => <option key={v}>{v}</option>)}
                    </optgroup>
                  )}
                  <optgroup label="原文类型">
                    {kinds.map((v) => <option key={v}>{v}</option>)}
                  </optgroup>
                </select>
                <button className={data.warnings.length ? "pv-warn" : "pv-flat"}
                  aria-expanded={warnings} disabled={!data.warnings.length} onClick={() => setWarnings(!warnings)}>
                  复核提示 {data.warnings.length}{warnings && <X />}
                </button>
              </div>
              {warnings && (
                <div className="pv-warnings">
                  {data.warnings.map(([p, warning], i) => {
                    const key = warning.split(" · ")[0];
                    const table = outline.tableNames.get(key);
                    const row = table && data.items.find((r) => r.table === key);
                    const text = table ? table + warning.slice(key.length) : warning;
                    return (
                      <button key={i} onClick={() => row ? jump(row) : goToPage(p)}>第 {p} 页　{text}</button>
                    );
                  })}
                </div>
              )}
              <div className="pv-path">
                {back.length > 0 && (
                  <button className="pv-back" onClick={() => {
                    setPosition(back.at(-1)!);
                    setBack(back.slice(0, -1));
                  }}><ArrowLeft />返回</button>
                )}
                {hasFilters && <button onClick={() => chooseSection()}>全文 <X /></button>}
                <span className="pv-truncate" title={node?.path.join(" / ") || scope?.title}>
                  {node?.path.join(" / ") || scope?.title || node?.title || "全文"}
                </span>
                <small>{rows.length} 条</small>
              </div>
              <SourceList base={base} data={data} outline={outline} stage={stage}
                rows={rows} selected={selected} pick={pick} jump={jump} clear={() => chooseSection()} />
              <div className="pv-review-bar">
                <div className="pv-pager">
                  <button aria-label="上一条" disabled={current <= 0} onClick={() => pick(rows[current - 1])}><ChevronLeft /></button>
                  <span>{current < 0 ? "—" : current + 1} / {rows.length}</span>
                  <button aria-label="下一条" disabled={current + 1 >= rows.length} onClick={() => pick(rows[current + 1])}>
                    <ChevronRight />
                  </button>
                </div>
                <span className="pv-truncate" title={selected?.id}>
                  {selected && selected.id + " · 第 " + page + " 页"}
                </span>
                {!latest ? <small>历史版本只读</small> : (
                  <button className="pv-edit" disabled={isReadOnly || !selected}
                    onClick={() => setEditing(true)} title={busy(job) ? "暂停或完成后可复核" : "复核当前选中的原文"}>
                    <Check />人工复核
                  </button>
                )}
              </div>
            </>
          )}
        </section>
        {showPdf && (
          <>
            <div className="pv-split" role="separator" aria-label="调整原件宽度" aria-orientation="vertical"
              aria-valuenow={Math.round(width)} aria-valuemin={32} aria-valuemax={60} tabIndex={0}
              onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
              onPointerMove={(e) => {
                if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
                const container = workspace.current!.getBoundingClientRect();
                const rail = workspace.current!.querySelector(".pv-outline")?.getBoundingClientRect().width || 0;
                setWidth(clampWidth((container.right - e.clientX) * 100 / (container.width - rail)));
              }}
              onPointerUp={() => saveWidth(width)} onDoubleClick={() => saveWidth(46)}
              onKeyDown={(e) => {
                if (e.key === "ArrowLeft") saveWidth(width + 2);
                if (e.key === "ArrowRight") saveWidth(width - 2);
              }} />
            <PdfPane base={base} page={page} id={selected?.id} last={job.pages || 1} go={goToPage} excluded={excluded} />
          </>
        )}
      </div>
      <div className="pv-facts">
        <strong title={data.extraction_version}>V{index} · {type}</strong>
        {outline.missing > 0 && (
          <button title="未分类主项，跨页续段不重复计数" onClick={() => focusFilter("未分类")}>未分类 {outline.missing}</button>
        )}
        {outline.insufficient > 0 && (
          <button className="pv-warn" title="证据不足必须复核，不能视为符合"
            onClick={() => focusFilter("证据不足", "analysis")}>证据不足 {outline.insufficient}</button>
        )}
        {outline.reviews > 0 && (
          <button onClick={() => focusFilter("有复核意见")}>人工复核 {outline.reviews}</button>
        )}
        <span className="pv-truncate" role="status">
          {published === version ? "已保存复核 · V" + index :
            hasAnalysis ? "分析模型 " + (data.meta.analysis_model || data.meta.model || "未记录") + " · 建议待复核" :
            hasClassification ? "分类模型 " + (data.meta.model || "未记录") + (job.knowledge.length ? "" : " · 无知识库，未执行分析") :
            "本地拆解稿 · 原文尚未分类"}
        </span>
      </div>
      {editing && selected && latest && (
        <ReviewDialog row={selected} initial={data.reviews?.[keyFor(selected)]}
          onSave={saveReview} onClose={() => setEditing(false)} />
      )}
    </>
  );
}
