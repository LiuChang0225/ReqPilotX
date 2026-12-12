import { AccuracyPanel } from "./AccuracyPanel";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  ArrowLeft, ChevronLeft, ChevronRight, Download, FileSearch, ListChecks, LoaderCircle,
  PanelLeft, PanelRight, RefreshCw, Rows3, Search, SquarePen, TriangleAlert, X,
} from "lucide-react";
import {
  api, busy, endpoint, message, programAsset, requirements, reviewOptions, type Assessment,
  type Delivery, type RecordRow, type Results, type Task,
} from "./program";
import {
  buildOutline, frontMatter, keyFor, matches, range, stageMatches, type Section, type Stage,
} from "./outline";
import { useProgramLanguage } from "./language";
import { pageText, sectionTitle, term } from "./programLabels";
import { OutlinePanel } from "./OutlinePanel";
import { PdfPane, ReviewDialog } from "./ReviewTools";
import { SourceList } from "./SourceList";

type Props = {
  job: Task;
  version: string;
  changeVersion: (v: string) => void;
  onPublished: (v: string) => void;
  onReextract?: () => void;
  initialItemId?: string;
  initialPage?: number;
};

export function Review(props: Props) {
  const { t } = useProgramLanguage();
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
        if (v.version && v.version !== version) throw new Error(t("条目版本与所选版本不一致，请重新加载。", "The item version changed. Reload the document."));
        if (alive) setSnapshot({ ...v, version });
      })
      .catch((e) => { if (alive) setLoadError(message(e)); });
    return () => { alive = false; };
  }, [base, version, data, attempt, t]);

  if (!data) return (
    <div className="pv-center">
      {loadError ? (
        <>
          <p role="alert">{loadError}</p>
          <button onClick={() => setAttempt(attempt + 1)}><RefreshCw />{t("重新加载条目", "Reload items")}</button>
          {version !== job.version && <button onClick={() => props.changeVersion("")}>{t("返回最新版", "Latest version")}</button>}
        </>
      ) : <span role="status"><LoaderCircle className="pv-spin" />{t("正在读取条目", "Loading items…")}</span>}
    </div>
  );
  return <Workbench {...props} data={data} setData={setSnapshot} />;
}

type Position = {
  scope: string;
  // In section view id anchors the reader and pagination. It is not a review target.
  wholeSection?: boolean;
  page: number;
  id?: string;
  search: string;
  filter: string;
  stage: Stage;
};
type OutlineWarning = ReturnType<typeof buildOutline>["warningLocations"][number];

const preference = "reqpilotx-v3-split";
const stageIcons = { source: Rows3, requirements: ListChecks, analysis: FileSearch };
const clampWidth = (w: number) => Math.min(60, Math.max(32, w));
function initialWidth() {
  try { return clampWidth(Number(localStorage.getItem(preference)) || 46); }
  catch { return 46; }
}

function Workbench({ job, version, data, setData, changeVersion, onPublished, onReextract, initialItemId, initialPage }: Props & {
  data: Delivery; setData: (data: Delivery) => void;
}) {
  const base = endpoint(job);
  const { t } = useProgramLanguage();
  const latest = version === job.version;
  const versions = job.versions?.length ? job.versions : [version];
  const index = versions.indexOf(version) + 1;
  const outline = useMemo(() => buildOutline(data), [data]);
  const [position, setPosition] = useState<Position>(() => {
    const requested = initialItemId ? outline.records.get(initialItemId) : undefined;
    const page = initialPage && Number.isInteger(initialPage) && initialPage > 0 && initialPage <= (job.pages || 1)
      ? initialPage : undefined;
    const first = requested || (page ? data.items.find((r) => r.page === page)
      : data.items.find((r) => !frontMatter(r) && (r.kind === "章节" || !!r.label)) || data.items[0]);
    return { scope: "", page: first?.page || page || 1, id: first?.id, filter: "全部", search: "", stage: "source" };
  });
  const [back, setBack] = useState<Position[]>([]);
  const [editing, setEditing] = useState(false);
  const [published, setPublished] = useState("");
  const [warnings, setWarnings] = useState(false);
  const [pinned, setPinned] = useState(true);
  const [compact, setCompact] = useState(() => window.innerWidth <= 930);
  const [drawer, setDrawer] = useState(false);
  const showTree = compact ? drawer : pinned;
  const treeButton = useRef<HTMLButtonElement>(null);
  const [showPdf, setShowPdf] = useState(true);
  const [width, setWidth] = useState(initialWidth);
  const workspace = useRef<HTMLDivElement>(null);
  const focusDestination = useRef<"source" | "pdf" | undefined>(undefined);
  const { stage, search, filter, page } = position;
  const scope = position.scope ? outline.owner.get(position.scope) : undefined;
  const selected = position.id ? outline.records.get(position.id) : undefined;
  const section = position.wholeSection ? scope : undefined;
  const node = section || (selected && outline.owner.get(selected.id));
  const searchTerm = search.trim().toLowerCase();
  const rows = useMemo(() =>
    data.items.filter((r, i) => (!scope || (i >= scope.start && i <= scope.end)) &&
      stageMatches(stage, data, r) && matches(r, data, outline, filter, searchTerm)),
    [data, outline, scope, stage, filter, searchTerm]);
  const highlighted = useMemo(() => section ? {
    ids: new Set(rows.map((r) => r.id)), pages: range(section.from, section.to),
  } : undefined, [section, rows]);
  const current = selected ? rows.indexOf(selected) : -1;
  const kinds = useMemo(() => [...new Set(data.items.map((r) => r.kind))], [data]);
  const excluded = data.excluded?.find(([p]) => p === page)?.[1];
  const hasClassification = outline.classified.length > 0;
  const hasAnalysis = outline.analyzed.length > 0;
  const type = hasAnalysis ? t("分析稿", "Analysis") : hasClassification ? t("分类稿", "Classified") : t("拆解稿", "Extracted");

  useEffect(() => {
    const onResize = () => {
      const narrow = window.innerWidth <= 930;
      setCompact(narrow);
      if (!narrow) setDrawer(false);
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  useLayoutEffect(() => {
    if (drawer) workspace.current?.querySelector<HTMLElement>('.pv-outline-mode [aria-pressed="true"]')?.focus();
  }, [drawer]);
  function closeDrawer() {
    setDrawer(false);
    treeButton.current?.focus();
  }
  useEffect(() => {
    if (!published) return;
    const timer = setTimeout(() => setPublished(""), 3500);
    return () => clearTimeout(timer);
  }, [published]);

  useLayoutEffect(() => {
    const target = focusDestination.current;
    if (!target) return;
    focusDestination.current = undefined;
    const selector = target === "pdf" ? ".pv-doc" : '.pv-list [data-focus="true"]';
    const pane = workspace.current;
    (pane?.querySelector<HTMLElement>(selector) || pane?.querySelector<HTMLElement>(".pv-reading"))
      ?.focus({ preventScroll: true });
  }, [position]);

  function pinWhileReading() {
    if (busy(job) && latest) changeVersion(version);
  }
  function remember(from: Position) {
    setBack((prev) => [...prev.slice(-15), from]);
  }
  function pick(r: RecordRow) {
    pinWhileReading();
    if (section) remember(position);
    setPosition({ ...position, wholeSection: false, id: r.id, page: r.page });
  }
  function readFrom(r: RecordRow) {
    pinWhileReading();
    setPosition({ ...position, id: r.id, page: r.page });
  }
  function navigate(next: Partial<Position>, keep = true) {
    pinWhileReading();
    const state = { ...position, wholeSection: false, ...next };
    const section = outline.owner.get(state.scope);
    const term = state.search.trim().toLowerCase();
    const visible = data.items.filter((r, i) => (!section || (i >= section.start && i <= section.end)) &&
      stageMatches(state.stage, data, r) && matches(r, data, outline, state.filter, term));
    const target = keep && selected && visible.includes(selected) ? selected : visible[0];
    setPosition({ ...state, id: target?.id, page: target?.page || section?.from || page });
    setWarnings(false);
  }
  function chooseSection(section?: Section, action?: "preview" | "read") {
    if (action === "read" || (drawer && action !== "preview")) {
      setDrawer(false);
      focusDestination.current = "source";
    }
    if (section && (stage !== "source" || filter !== "全部" || search)) remember(position);
    navigate({
      scope: section?.id || "", wholeSection: !!section,
      stage: section ? "source" : stage, filter: "全部", search: "",
    }, !section);
  }
  function changeStage(next: Stage) {
    if (next !== stage) navigate({ stage: next, search: "", filter: "全部" });
  }
  function jump(row: RecordRow, origin?: RecordRow, preview = false) {
    pinWhileReading();
    if (!preview) setDrawer(false);
    const from = origin ? { ...position, page: origin.page, id: origin.id } : position;
    if (from.id !== row.id || from.stage !== "source" || from.scope || from.search || from.filter !== "全部")
      remember(from);
    if (!preview) focusDestination.current = "source";
    setPosition({
      scope: "", filter: "全部", search: "", stage: "source", page: row.page, id: row.id,
    });
    setShowPdf(true);
    setWarnings(false);
  }
  function selectAnchor(id: string, preview = false) {
    const target = outline.records.get(id);
    if (!target) return;
    if (rows.includes(target)) {
      pick(target);
      setWarnings(false);
    } else {
      // A filter or a later stage can hide a perfectly valid source anchor.
      // Give the original its own view, with a way back to the whole prior position.
      jump(target, undefined, preview);
    }
  }
  function openWarning({ page: target, row }: OutlineWarning) {
    if (row) {
      jump(row);
      return;
    }
    pinWhileReading();
    if (position.id || page !== target || section) remember(position);
    focusDestination.current = "pdf";
    setPosition({ ...position, wholeSection: false, page: target, id: undefined });
    setShowPdf(true);
    setWarnings(false);
  }
  function goBack() {
    const from = back.at(-1);
    if (!from) return;
    focusDestination.current = from.id ? "source" : "pdf";
    setPosition(from);
    setBack(back.slice(0, -1));
  }
  function goToPage(value: number) {
    if (drawer) {
      setDrawer(false);
      focusDestination.current = "pdf";
    }
    const next = Math.max(1, Math.min(job.pages || 1, Math.round(value) || page));
    const target = rows.find((r) => r.page === next);
    const anchor = data.items.find((r) => r.page === next);
    if (target) readFrom(target);
    else if (anchor) jump(anchor);
    else {
      pinWhileReading();
      const outside = section && (next < section.from || next > section.to);
      if (outside) remember(position);
      setPosition({ ...position, wholeSection: !!section && !outside, page: next, id: undefined });
    }
    setShowPdf(true);
    setWarnings(false);
  }
  function focusFilter(next: string, targetStage: Stage = "source") {
    navigate({ scope: "", stage: targetStage, filter: next, search: "" });
  }
  async function saveReview(review: Assessment) {
    if (!selected || section || !latest || busy(job)) throw new Error(t("请切换到最新版本再复核。", "Open the latest version to review."));
    const next = await api<Delivery>(base + "/review", { version, id: keyFor(selected), ...review });
    if (!next.version) throw new Error(t("保存响应缺少版本，请重新加载核查。", "Missing saved version. Reload and check."));
    if (!matches(selected, next, outline, filter, searchTerm)) {
      setPosition({ ...position, filter: "全部", search: "" });
    }
    setData(next);
    setPublished(next.version);
    setEditing(false);
    onPublished(next.version);
  }

  const stages: { id: Stage; label: string; detail: string; enabled: boolean; hint?: string }[] = [
    { id: "source", label: t("原文条目", "Source items"), detail: String(data.items.length), enabled: true,
      hint: t("全部提取内容，包括标题、正文、图表和跨页记录", "All extracted content, including titles, text, visuals and continuations") },
    { id: "requirements", label: t("需求清单", "Requirements"), enabled: hasClassification,
      detail: hasClassification ? String(outline.demands.length) : t("待分类", "Pending"),
      hint: hasClassification ? t("从原文条目中筛出的需求，续段随主项显示", "Source items classified as requirements, with their continuations") :
        t("先运行分类，再查看需求清单", "Classify the source items first") },
    { id: "analysis", label: t("需求分析", "Requirements analysis"), enabled: hasAnalysis,
      detail: hasAnalysis ? outline.analyzed.length + "/" + outline.demands.length :
        !job.knowledge.length ? t("无知识库", "No evidence") :
          hasClassification && !outline.demands.length ? t("无需求", "No requirements") : t("待分析", "Pending"),
      hint: hasAnalysis ? t("已分析的需求及其依据，数量为已分析主项 / 需求主项", "Analyzed requirements and supporting evidence. Count shows analyzed / total requirements.") :
        t("本版尚无需求分析结论", "No analysis available in this version") },
  ];
  const panel = { data, outline, selected: section ? undefined : selected, scope, onSection: chooseSection, jump, goToPage,
    preview: (row: RecordRow) => selectAnchor(row.id, true) };
  const hasFilters = !!scope || !!search || filter !== "全部";
  const isReadOnly = job.offline || busy(job) || !latest;
  const treeLabel = showTree ? t("收起文档结构", "Hide document structure") : t("展开文档结构", "Show document structure");
  const options = (values: string[]) => values.map((v) => <option key={v} value={v}>{term(t, v)}</option>);
  const saveWidth = (size: number) => {
    setWidth(clampWidth(size));
    try { localStorage.setItem(preference, String(clampWidth(size))); } catch { /* Session only. */ }
  };

  return (
    <>
      <div className="pv-stage-bar">
        <button className="pv-icon pv-nav-toggle" ref={treeButton} aria-label={treeLabel}
          title={treeLabel} aria-expanded={showTree}
          onClick={() => compact ? setDrawer(!drawer) : setPinned(!pinned)}>
          <PanelLeft /><span>{t("文档结构", "Document structure")}</span>
        </button>
        <nav aria-label={t("阶段成果", "Document views")} className="pv-stages">
          {stages.map((item) => {
            const Icon = stageIcons[item.id];
            return (
              <button key={item.id} disabled={!item.enabled} title={item.hint} aria-label={item.label}
                aria-description={item.detail} aria-current={item.id === stage} onClick={() => changeStage(item.id)}>
                <Icon />{item.label}<small>{item.detail}</small>
              </button>
            );
          })}
          <a className="pv-export" href={programAsset(base + "/excel?version=" + encodeURIComponent(version))}
            download={job.name.replace(/\.pdf$/i, "") + "-需求矩阵.xlsx"}
            title={"V" + index + " · " + (hasClassification
              ? t("按需求主项汇总，续段随主项显示", "Grouped by requirement, including its continuations")
              : t("尚未分类，导出工程预审稿", "Unclassified · Export a preliminary engineering review"))}>
            <Download />{t("矩阵导出", "Export matrix")}
          </a>
        </nav>
        <div className="pv-version">
          {data.accuracy && <AccuracyPanel key={job.id + version} audit={data.accuracy} sectionIds={highlighted?.ids} locate={(page, id) => openWarning({
            page, text: "", row: id ? outline.records.get(id) : undefined,
          })} />}
          <button className="pv-flat" aria-pressed={showPdf} aria-label={t("原件对照", "PDF view")}
            title={showPdf ? t("收起原件对照", "Hide PDF") : t("展开原件对照", "Show PDF")} onClick={() => setShowPdf(!showPdf)}>
            <PanelRight /><span>{t("原件对照", "PDF view")}</span>
          </button>
          <select aria-label={t("交付版本", "Version")} disabled={job.offline && versions.length === 1} value={version} onChange={(e) => changeVersion(e.target.value)}>
            {versions.map((v, n) => (
              <option key={v} value={v}>V{n + 1}{v === job.version ? t("（最新）", " (latest)") : t("（只读）", " (read-only)")}</option>
            ))}
          </select>
        </div>
      </div>
      <div className={"pv-grid" + (showTree ? "" : " pv-no-tree") + (showPdf ? "" : " pv-no-pdf")}
        ref={workspace} style={{ "--pdf": width + "fr", "--reading": (100 - width) + "fr" } as CSSProperties}
        onKeyDown={(e) => { if (drawer && e.key === "Escape") closeDrawer(); }}>
        {drawer && <button className="pv-scrim" tabIndex={-1} aria-label={t("关闭文档结构", "Close document structure")} onClick={closeDrawer} />}
        <OutlinePanel {...panel} />
        <section className="pv-reading" aria-label={t("审阅工作区", "Review workspace")} tabIndex={-1} inert={drawer}>
          <div className="pv-tools">
            <label>
              <Search />
              <input type="search" aria-label={t("搜索", "Search")} placeholder={scope ? t("在本节查找", "Search section") : t("查找编号、原文或依据", "Find ID, text or evidence")}
                value={search} onChange={(e) => navigate({ search: e.target.value })} />
            </label>
            <select aria-label={t("筛选条目", "Filter items")} value={filter} data-filtered={filter !== "全部"}
              onChange={(e) => navigate({ filter: e.target.value })}>
              <option value="全部">{t("全部条目", "All items")}</option>
              <option value="待核对">{t("待核对", "Needs verification")}</option>
              <optgroup label={t("原文依据", "Source links")}>
                {options(["拆分条目", "跨页关联", "仅供回查", "逐行定位"])}
              </optgroup>
              <optgroup label={t("人工复核", "Review")}>
                {options(["未复核", "有复核意见", ...reviewOptions])}
              </optgroup>
              <optgroup label={t("需求判断", "Classification")}>
                {options([...(stage === "source" ? ["未分类", "需求", "非需求", "待判定"] : []), ...requirements])}
              </optgroup>
              {hasAnalysis && (
                <optgroup label={t("分析结论", "Analysis")}>
                  {options(["符合", "部分符合", "不符合", "证据不足"])}
                </optgroup>
              )}
              <optgroup label={t("原文类型", "Source type")}>{options(kinds)}</optgroup>
            </select>
            <button className={data.warnings.length ? "pv-warn" : "pv-flat"} aria-label={t("复核提示 ", "Review alerts ") + data.warnings.length}
              title={data.warnings.length ? t("查看页级复核提示", "View page alerts") : t("没有页级复核提示", "No page alerts")}
              aria-expanded={warnings} disabled={!data.warnings.length} onClick={() => setWarnings(!warnings)}>
              {warnings ? <X /> : <TriangleAlert />}<span>{t("复核提示", "Alerts")}</span>{data.warnings.length}
            </button>
          </div>
          {warnings && (
            <div className="pv-warnings">
              {outline.warningLocations.map((warning, i) => (
                <button key={i} onClick={() => openWarning(warning)}>
                  {pageText(t, warning.page)}　{warning.text}{!warning.row && <small>{t("查看原页", "View page")}</small>}
                </button>
              ))}
            </div>
          )}
          <div className="pv-path">
            {back.length > 0 && (
              <button className="pv-back" onClick={goBack}><ArrowLeft />{t("返回", "Back")}</button>
            )}
            {hasFilters && <button title={t("返回全文并保留当前条目", "Show all and keep the current item")} onClick={() => chooseSection()}><X />{t("清除筛选", "Clear filters")}</button>}
            <span className="pv-crumbs" title={node?.path.join(" / ") || scope?.title}>
              {node && node.path.length > 1 && <>
                <span className="pv-truncate">{node.path.slice(0, -1).join(" / ")}</span><ChevronRight />
              </>}
              <b className="pv-truncate">{node ? sectionTitle(t, node) : scope ? sectionTitle(t, scope) : t("全文", "All")}</b>
            </span>
            <small>{rows.length}{t(" 条", rows.length === 1 ? " item" : " items")}</small>
          </div>
          <SourceList base={base} data={data} outline={outline} stage={stage}
            wholeSection={!!section} readFrom={readFrom} followPdf={showPdf && !drawer && !editing}
            rows={rows} selected={selected} pick={pick} jump={jump} clear={() => chooseSection()} />
          <div className="pv-review-bar">
            <div className="pv-pager">
              <button aria-label={t("上一条", "Previous item")} disabled={current <= 0} onClick={() => pick(rows[current - 1])}><ChevronLeft /></button>
              <span>{current < 0 ? "—" : current + 1} / {rows.length}</span>
              <button aria-label={t("下一条", "Next item")} disabled={current + 1 >= rows.length} onClick={() => pick(rows[current + 1])}>
                <ChevronRight />
              </button>
            </div>
            <span className="pv-truncate" title={section?.title || selected?.id}>
              {highlighted ? t("整节", "Section") + " · " + pageText(t, highlighted.pages) :
                selected && selected.id + " · " + pageText(t, page)}
            </span>
            {!latest ? <small>{t("历史版本只读", "Read-only version")}</small> : (
              <button className="pv-edit" disabled={isReadOnly || !selected || !!section}
                onClick={() => setEditing(true)} title={job.offline ? t("离线页只读，保存复核请使用本地工作台", "Read-only preview. Save reviews in the local workbench.") :
                  section ? t("选中单条原文后可复核", "Select an individual item to review") :
                  busy(job) ? t("暂停或完成后可复核", "Pause or finish before reviewing") : t("复核当前选中的原文", "Review selected source item")}>
                <SquarePen />{t("人工复核", "Review")}
              </button>
            )}
          </div>
        </section>
        {showPdf && (
          <>
            <div className="pv-split" role="separator" aria-label={t("调整原件宽度", "Resize PDF")} aria-orientation="vertical"
              title={t("拖动或用方向键调整原件宽度，双击恢复默认", "Drag or use arrow keys to resize. Double-click to reset.")}
              aria-valuenow={Math.round(width)} aria-valuemin={32} aria-valuemax={60} tabIndex={drawer ? -1 : 0}
              onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
              onPointerMove={(e) => {
                if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
                const container = workspace.current!.getBoundingClientRect();
                const rail = workspace.current!.querySelector(".pv-outline")?.getBoundingClientRect().width || 0;
                setWidth(clampWidth((container.right - e.clientX) * 100 / (container.width - rail)));
              }}
              onPointerUp={() => saveWidth(width)} onDoubleClick={() => saveWidth(46)}
              onKeyDown={(e) => {
                if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
                e.preventDefault();
                saveWidth(width + (e.key === "ArrowLeft" ? 2 : -2));
              }} />
            <PdfPane base={base} page={page} id={selected?.id} last={job.pages || 1}
              items={data.items} regions={data.regions} section={highlighted} onSelect={selectAnchor} go={goToPage} excluded={excluded} inert={drawer} />
          </>
        )}
      </div>
      <div className="pv-facts">
        <strong title={data.extraction_version}>V{index} · {type}</strong>
        {data.outdated_extraction && !isReadOnly && (
          <button disabled={!onReextract} title={t("用原件和知识文件在本机新建任务，保留旧任务的所有意见和版本", "Create a new task with the same input files and retain all previous reviews and versions")}
            onClick={onReextract}><RefreshCw />{t("用新版重新拆解", "Re-extract")}</button>
        )}
        {outline.pending > 0 && (
          <button className="pv-warn" onClick={() => focusFilter("待核对")}
            title={t("条目含原文疑点、未定位引用或 OCR 文字，人工备注不改变原始提示", "Source issues, unresolved links or OCR text. Reviews do not remove these flags.")}>{t("待核对", "Verify")} {outline.pending}</button>
        )}
        {outline.missing > 0 && (
          <button title={t("未分类主项，跨页续段不重复计数", "Unclassified items, excluding continuations")} onClick={() => focusFilter("未分类")}>{t("未分类", "Unclassified")} {outline.missing}</button>
        )}
        {outline.undecided > 0 && (
          <button className="pv-warn" title={t("分类待核实，尚未进入需求分析。点击查看原因", "Classification pending. Click to see why analysis is on hold.")}
            onClick={() => focusFilter("待判定")}>{t("待判定", "Undecided")} {outline.undecided}</button>
        )}
        {outline.insufficient > 0 && (
          <button className="pv-warn" title={t("证据不足必须复核，不能视为符合", "Insufficient evidence requires review")}
            onClick={() => focusFilter("证据不足", "analysis")}>{t("证据不足", "Insufficient evidence")} {outline.insufficient}</button>
        )}
        {outline.reviews > 0 && (
          <button onClick={() => focusFilter("有复核意见")}>{t("人工复核", "Reviews")} {outline.reviews}</button>
        )}
        <span className="pv-truncate" role="status">
          {published === version ? t("已保存复核 · V", "Review saved · V") + index :
            hasAnalysis ? t("分析模型 ", "Analysis model ") + (data.meta.analysis_model || data.meta.model || t("未记录", "unknown")) + t(" · 建议待复核", " · Review needed") :
            hasClassification ? t("分类模型 ", "Classification model ") + (data.meta.model || t("未记录", "unknown")) + (job.knowledge.length ? "" : t(" · 无知识库，未执行分析", " · No evidence files, analysis skipped")) :
            t("本地拆解稿 · 原文尚未分类", "Local extraction · Not classified")}
        </span>
      </div>
      {editing && selected && !isReadOnly && (
        <ReviewDialog row={selected} initial={data.reviews?.[keyFor(selected)]}
          onSave={saveReview} onClose={() => setEditing(false)} />
      )}
    </>
  );
}
