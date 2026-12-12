import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowRight, ArrowUpFromLine, BookOpen, Check, ChevronDown, FileText, FolderOpen,
  LoaderCircle, Pause, Play, Plus, RefreshCw, Settings2, X, ExternalLink,
} from "lucide-react";
import { ProductLogo } from "../../shared/ui/ProductLogo";
import { api, busy, endpoint, message, programAsset, type Task } from "./program";
import { Review } from "./ProgramReview";
import { EnsurePreferences } from "../../app/preferences";
import { useProgramLanguage } from "./language";
import { PaperPreferences } from "./ProgramPaper";
import { ProgramControls, usePaperPreferences } from "./ProgramControls";
import "./program.css";
import "./review.css";
import "./source.css";
import "./controls.css";

type Settings = {
  provider: string;
  model: string;
  analysis_model: string;
  key: string;
  resource: string;
};
const defaults: Settings = {
  provider: "qwen", model: "qwen-plus", analysis_model: "", key: "", resource: "",
};
const providers: Record<string, string> = {
  qwen: "阿里云百炼", go: "OpenCode Go", azure: "Azure OpenAI",
};
const phases: Record<string, string> = {
  queued: "准备中", extracting: "拆解中", analyzing: "运行中", ready: "拆解待核",
  done: "已生成审阅稿", failed: "运行失败", paused: "已暂停",
};
const storageKey = "reqpilotx-v3-model";
const goModel = "deepseek-v4.1-flash";
function savedModel(): Settings {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey) || "{}");
    if (value.provider === "go") return { ...defaults, provider: "go", model: goModel };
    return providers[value.provider] ? { ...defaults, ...value, key: "" } : defaults;
  } catch {
    return defaults;
  }
}

type DialogName = "tasks" | "new" | "knowledge" | "model" | "confirm" | "";
const english = { tasks: "Documents", new: "New task", knowledge: "Knowledge base", model: "Model settings", confirm: "Confirm online processing" };
const titles = { tasks: "文档任务", new: "新建任务", knowledge: "配置知识库", model: "模型设置", confirm: "确认在线处理" };

function FilePicker({ knowledge = false, files, change, disabled }: {
  knowledge?: boolean; files: File[]; change: (files: File[]) => void; disabled: boolean;
}) {
  const { t } = useProgramLanguage();
  return (
    <div>
      <label className="pv-drop">
        {knowledge ? <BookOpen /> : <ArrowUpFromLine />}
        <b>{knowledge ? t("选择知识文件", "Choose knowledge files") : t("选择客户 PDF", "Choose customer PDFs")}</b>
        <span>{knowledge ? t("PDF、DOCX、XLSX、TXT、MD · 最多 30 份", "PDF, DOCX, XLSX, TXT or MD \u00b7 up to 30 files") : t("可多选，每份 PDF 创建一个独立任务", "A separate task will be created for each PDF")}</span>
        <input
          type="file" multiple disabled={disabled}
          aria-label={knowledge ? t("知识库文件", "Knowledge files") : t("客户 PDF", "Customer PDF")}
          accept={knowledge ? ".pdf,.docx,.xlsx,.txt,.md" : ".pdf"}
          onChange={(e) => {
            const added = Array.from(e.target.files || []);
            e.target.value = "";
            change(files.concat(added.filter((f) => !files.some((x) =>
              x.name === f.name && x.size === f.size && x.lastModified === f.lastModified))));
          }}
        />
      </label>
      {files.length > 0 && (
        <div className="pv-files">
          {files.map((file, i) => (
            <div key={i}>
              <span>{file.name}</span>
              <button aria-label={t("移除 ", "Remove ") + file.name} disabled={disabled} onClick={() => change(files.filter((f) => f !== file))}>
                <X />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function ProgramPage() {
  return <EnsurePreferences><ProgramContent /></EnsurePreferences>;
}

function ProgramContent() {
  const { options, change } = usePaperPreferences();
  const { t, language } = useProgramLanguage();
  const labels = language === "en" ? english : titles;
  const phaseText = (job: Task) => {
    if (job.offline) return t("本地只读", "Read-only");
    const phasesEn: typeof phases = {
      queued: "Queued", extracting: "Extracting", analyzing: "Running", ready: "Ready to review",
      done: "Review available", failed: "Failed", paused: "Paused",
    };
    return (language === "en" ? phasesEn : phases)[job.phase] || job.message;
  };
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [active, setActive] = useState("");
  const [revision, setRevision] = useState("");
  const [dialog, setDialog] = useState<DialogName>("");
  const [model, setModel] = useState<Settings>(savedModel);
  const [draft, setDraft] = useState(model);
  const [test, setTest] = useState("");
  const [runtime, setRuntime] = useState<string>();
  useEffect(() => {
    if (dialog !== "model") return;
    let active = true;
    setRuntime(undefined);
    api<{pair: string | null}>("/api/v3/model-runtime")
      .then(({pair}) => { if (active) setRuntime(pair ? "PAIR · " + pair : t("本机直连", "Direct connection")); })
      .catch(() => { if (active) setRuntime(t("未能读取调用方式", "Connection details unavailable")); });
    return () => { active = false; };
  }, [dialog, t]);
  const [continueRun, setContinueRun] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [kb, setKb] = useState<File[]>([]);
  const [error, setError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const [working, setWorking] = useState(false);
  const [stopping, setStopping] = useState<string[]>([]);
  const modal = useRef<HTMLDialogElement>(null);
  const generation = useRef(0);
  const job = tasks.find((t) => t.id === active) || tasks[0];
  const version = job?.versions?.includes(revision) ? revision : job?.version;
  const running = tasks.some(busy);
  const refresh = useCallback(async () => {
    const request = ++generation.current;
    try {
      const next = await api<Task[]>("/api/v3/tasks");
      if (request !== generation.current) return;
      setTasks(next);
      setActive((id) => next.some((t) => t.id === id) ? id : next[0]?.id || "");
      setStopping((ids) => ids.filter((id) => next.some((t) => t.id === id && busy(t))));
      setConnectionError("");
      setLoaded(true);
    } catch (e) {
      if (request === generation.current) setConnectionError(message(e));
    }
  }, []);
  useEffect(() => {
    void refresh();
    const sync = () => { if (!document.hidden) void refresh(); };
    document.addEventListener("visibilitychange", sync);
    return () => { document.removeEventListener("visibilitychange", sync); generation.current++; };
  }, [refresh]);
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(refresh, 2000);
    return () => clearInterval(timer);
  }, [running, refresh]);
  useEffect(() => {
    const el = modal.current;
    if (!dialog || !el) return;
    el.showModal();
    return () => el.close();
  }, [dialog]);

  function selectJob(id: string) {
    setRevision("");
    setActive(id);
    setError("");
  }
  function updateTask(t: Task) {
    generation.current++;
    setTasks((previous) => [t, ...previous.filter((x) => x.id !== t.id)]);
  }
  async function execute(fn: () => Promise<void>) {
    setWorking(true);
    setError("");
    try { await fn(); }
    catch (e) { setError(message(e)); }
    finally { setWorking(false); }
  }
  function open(which: DialogName, afterSave = false) {
    setContinueRun(afterSave);
    setDraft(model);
    setFiles([]);
    setKb([]);
    setError("");
    setTest("");
    setDialog(which);
  }
  async function upload() {
    if (kb.length > 30) throw new Error(t("最多选择 30 份知识文件。", "Choose up to 30 knowledge files."));
    for (const file of [...files, ...kb]) {
      if (!file.size || file.size > 100 * 1024 * 1024)
        throw new Error(file.name + t(" 为空文件或超过 100 MB。", " is empty or larger than 100 MB."));
    }
    let first = "";
    for (const pdf of dialog === "knowledge" ? [null] : files) {
      const form = new FormData();
      if (pdf) form.append("pdf", pdf);
      kb.forEach((x) => form.append("knowledge", x));
      const task = await api<Task>(pdf ? "/api/v3/tasks" : endpoint(job) + "/knowledge", form);
      updateTask(task);
      if (!first) {
        first = task.id;
        selectJob(task.id);
      }
      setFiles((remaining) => remaining.filter((x) => x !== pdf));
    }
    open("");
    await refresh();
  }
  async function reextract() {
    const fresh = await api<Task>(endpoint(job) + "/reextract", {});
    updateTask(fresh);
    selectJob(fresh.id);
    await refresh();
  }
  async function run() {
    const t = await api<Task>(endpoint(job) + "/run", job.version ? model : {});
    updateTask(t);
    setRevision("");
    open("");
    await refresh();
  }
  function requestRun() {
    if (!job.version) void execute(run);
    else if (!model.key.trim()) open("model", true);
    else open("confirm");
  }
  async function stop() {
    await api(endpoint(job) + "/stop", {});
    setStopping((ids) => [...ids, job.id]);
    await refresh();
  }
  function configure(change: Partial<Settings>) {
    setTest("");
    setError("");
    setDraft({ ...draft, ...change });
  }
  const complete = draft.model.trim() && (draft.provider !== "azure" || draft.resource.trim());
  const input = (label: string, field: keyof Settings, hint: string) => (
    <label>
      {label}
      <input
        type={field === "key" ? "password" : "text"} disabled={working}
        autoComplete="off" spellCheck={false}
        placeholder={hint} value={draft[field]}
        onChange={(e) => configure({ [field]: e.target.value })}
      />
    </label>
  );
  const notice = error && (
    <div className="pv-error" role="alert">
      {error}
      <button aria-label={t("关闭提示", "Dismiss notice")} onClick={() => setError("")}><X /></button>
    </div>
  );
  const paused = job?.phase === "paused";
  const failed = job?.phase === "failed";
  const isStopping = job && stopping.includes(job.id);
  const action = !job?.version ? t("拆解", "Extract") : job.knowledge.length ? t("分类与分析", "Classify and analyze") : t("判断分类", "Classify");
  const nextAction = paused ? t("继续" + action, "Resume") : failed ? t("重试" + action, "Retry") : job?.phase === "done" ? t("再次运行", "Run again") : action;
  const historical = version && job?.version !== version;
  return (
    <PaperPreferences.Provider value={options}>
    <div className="pv" lang={language === "en" ? "en" : "zh-CN"}>
      <header className="pv-head">
        <div className="pv-brand" role="img" aria-label="ReqPilotX V3">
          <ProductLogo variant="lockup" />
          <ProductLogo variant="symbol" />
          <small>V3</small>
        </div>
        <button className="pv-flat pv-task-button" aria-label={labels.tasks} aria-expanded={dialog === "tasks"}
          title={t("切换文档任务", "Switch document")} onClick={() => open("tasks")}>
          <FolderOpen /><span>{labels.tasks}</span><ChevronDown />
        </button>
        <div className="pv-title">
          <h2 title={job?.name}>{job?.name || t("文档工作台", "Workspace")}</h2>
          {job && <p>
            <span className={"pv-phase " + job.phase}>{phaseText(job)}</span>
            {job.pages ? <span>{job.pages}{t(" 页", " pages")}</span> : null}
            <span>{job.offline ? t("未运行模型", "No model run") : job.knowledge.length ? job.knowledge.length + t(" 份知识文件", " knowledge files") : t("未配置知识库", "No knowledge base")}</span>
          </p>}
        </div>
        <div className="pv-actions">
          {job?.offline ? <a href={programAsset(endpoint(job) + "/source")} download={job.name} className="pv-flat pv-download">
            <FileText />{t("下载 PDF", "Download PDF")}
          </a> : <>
          <button className="pv-flat pv-model" aria-label={labels.model} onClick={() => open("model")}
            title={providers[model.provider] + (model.key ? t(" · 已填密钥", " · Key supplied") : t(" · 未填密钥", " · Key required"))}>
            <Settings2 /><span>{labels.model}</span>
          </button>
          <button className="pv-flat pv-new" aria-label={labels.new} title={labels.new} onClick={() => open("new")}><Plus /><span>{labels.new}</span></button>
          {job && <>
                {job.version && !historical && !busy(job) && (
                  <button className="pv-knowledge" aria-label={labels.knowledge} title={labels.knowledge}
                    disabled={working} onClick={() => open("knowledge")}><BookOpen /><span>{labels.knowledge}</span></button>
                )}
                {busy(job) ? (
                  <button disabled={working || isStopping} onClick={() => execute(stop)}>
                    <Pause />{isStopping ? t("正在暂停", "Pausing") : t("暂停任务", "Pause")}
                  </button>
                ) : historical ? (
                  <button onClick={() => setRevision("")}>{t("返回最新版", "Latest version")} <ArrowRight /></button>
                ) : (
                  <button className="pv-action" disabled={working} onClick={requestRun}><Play />{nextAction}</button>
                )}
          </>}
          </>}
        </div>
        <ProgramControls refresh={job?.offline ? undefined : refresh} change={change}
          configure={job?.offline ? undefined : () => open("model")} />
      </header>
      <main>
        {!dialog && notice}
        {connectionError && (
          <div className="pv-error" role="alert">
            {connectionError}
            <button onClick={refresh}><RefreshCw />{t("重试", "Retry")}</button>
          </div>
        )}
        {job ? (
          <>
            {busy(job) && (
              <div className="pv-progress" role="status">
                <LoaderCircle className="pv-spin" />
                {isStopping ? t("已请求暂停，等待当前页或批次处理完毕", "Pausing after the current page or batch") : job.message}
                <progress value={job.total > 1 ? job.done : undefined} max={Math.max(1, job.total)} />
              </div>
            )}
            {(paused || failed) && (
              <div className="pv-error" role="status">
                {job.message} {job.version ? t("使用相同模型配置可复用已保存的结果。", "Resume with the same model settings to reuse saved results.") : t("原件已保留，可继续拆解。", "The original is available. Resume extraction to continue.")}
              </div>
            )}
            {version ? (
              <Review
                key={job.id} job={job} version={version}
                changeVersion={setRevision}
                onReextract={working || job.offline ? undefined : () => execute(reextract)}
                onPublished={(v) => {
                  const history = job.versions || [version];
                  updateTask({ ...job, version: v, versions: history.includes(v) ? history : [...history, v] });
                  setRevision("");
                  void refresh();
                }}
              />
            ) : (
              <div className="pv-center">
                <div className="pv-symbol"><FileText /></div>
                <h2>{paused ? t("本地拆解已暂停", "Extraction paused") : failed ? t("本地拆解未完成", "Extraction incomplete") : t("正在本地拆解 PDF", "Extracting PDF locally")}</h2>
                <p>{busy(job) ? t("完成后将在这里显示原页和条目。此阶段不会调用在线模型。", "Pages and items will appear here. Extraction runs locally.") : t("可先核对原件，再从当前任务继续。", "Check the original before resuming this task.")}</p>
                <a href={endpoint(job) + "/source"} target="_blank" rel="noreferrer">{t("PDF 原文", "Original PDF")} <ExternalLink /></a>
              </div>
            )}
          </>
        ) : loaded ? (
          <div className="pv-center pv-start">
            <div className="pv-symbol"><FileText /></div>
            <h2>{t("从一份客户 PDF 开始", "Start with a customer PDF")}</h2>
            <p>{t("在本机拆解文档，逐条核对原文，导出可填写的 Excel 需求矩阵。", "Extract the document locally, check each item against the source and export the Excel matrix.")}</p>
            <button className="pv-action" onClick={() => open("new")}><ArrowUpFromLine />{t("上传 PDF", "Upload PDF")}</button>
            <small>{t("无需密钥即可拆解。在线分类与需求分析需另行确认。", "Extraction needs no key. Online classification and requirements analysis require separate confirmation.")}</small>
          </div>
        ) : !connectionError && (
          <div className="pv-center" role="status"><LoaderCircle className="pv-spin" />{t("正在读取任务", "Loading tasks")}</div>
        )}
      </main>
      {dialog && (
        <dialog
          key={dialog} ref={modal} aria-label={labels[dialog]} className={"pv-modal" + (dialog === "tasks" ? " pv-tasks" : "")}
          onCancel={(event) => { event.preventDefault(); if (!working) open(""); }}
        >
          <div className="pv-heading">
            <h2>{labels[dialog]}</h2>
            <button aria-label={t("关闭", "Close")} disabled={working} onClick={() => open("")}><X /></button>
          </div>
          {dialog === "tasks" ? (
            <>
              {!job?.offline && <button className="pv-action" onClick={() => open("new")}><Plus />{labels.new}</button>}
              <nav aria-label={labels.tasks}>
                {tasks.map((t) => (
                  <button
                    key={t.id} aria-current={job.id === t.id}
                    onClick={() => { selectJob(t.id); open(""); }} title={t.name + " · " + t.message}
                  >
                    <FileText />
                    <span className="pv-task-name">
                      {t.name}
                      <small>
                        <span className={"pv-phase " + t.phase}>{phaseText(t)}</span>
                        {busy(t) && t.total > 1 ? " · " + t.done + "/" + t.total :
                          t.pages ? " · " + t.pages + (language === "en" ? " pages" : " 页") : ""}
                        {!!t.knowledge.length && (language === "en" ? " · Knowledge " : " · 知识库 ") + t.knowledge.length}
                      </small>
                    </span>
                    {job.id === t.id && <Check />}
                  </button>
                ))}
                {loaded && !tasks.length && <p>{t("还没有文档任务", "No documents yet")}</p>}
              </nav>
            </>
          ) : dialog === "new" || dialog === "knowledge" ? (
            <>
              {dialog === "new" ? (
                <>
                  <FilePicker files={files} change={setFiles} disabled={working} />
                  <p>{t("知识库可选。本次所有任务共用下方所选文件，也可以在拆解完成后配置。", "All new tasks will share the optional knowledge files. You can also add them after extraction.")}</p>
                </>
              ) : (
                <>
                  <p>{t("当前知识库", "Current knowledge base")}　{job.knowledge.map((k) => k.name).join("、") || t("未配置", "Not configured")}</p>
                  <p>{t("请选择完整的知识文件集合。沿用拆解稿新建任务，历史版本和人工复核意见保留在原任务中。", "Choose the full set of knowledge files. The new task reuses this extraction. Previous versions and reviews remain in the original task.")}</p>
                </>
              )}
              <FilePicker knowledge files={kb} change={setKb} disabled={working} />
              <p>{t("单个文件最多 100 MB。本地处理不会向在线模型发送文档。", "Maximum 100 MB per file. Local processing sends no documents to online models.")}</p>
            </>
          ) : dialog === "model" ? (
            <>
              {continueRun && <p>{t("先填写模型配置，下一步确认本次发送的内容。", "Configure the model, then confirm what will be sent.")}</p>}
              <label>
                {t("模型服务", "Provider")}
                <select
                  value={draft.provider} disabled={working}
                  onChange={(e) => configure({
                    provider: e.target.value, key: "", resource: "", analysis_model: "",
                    model: e.target.value === "go" ? goModel : e.target.value === "qwen" ? "qwen-plus" : "",
                  })}
                >
                  {Object.entries(providers).map(([v, k]) => <option value={v} key={v}>{k}</option>)}
                </select>
              </label>
              {draft.provider === "azure" && input(t("Azure 资源名", "Azure resource name"), "resource", t("不含 .openai.azure.com", "Omit .openai.azure.com"))}
              {draft.provider === "go" ? (
                <label>{t("分类与分析模型", "Classification and analysis model")}<input readOnly value={draft.model} /></label>
              ) : (
                <>
                  {input(t("分类模型 / 部署名", "Classification model or deployment"), "model", t("请输入模型名称", "Enter model name"))}
                  {input(t("分析模型 / 部署名", "Analysis model or deployment"), "analysis_model", t("留空沿用分类模型", "Leave blank to use the classification model"))}
                </>
              )}
              {input("API Key", "key", t("仅当前页面有效", "Valid only on this page"))}
              <div>
                <small>{t("调用方式", "Connection")}　{draft.provider === "azure" ? "Azure API Key" : runtime || t("正在读取…", "Loading...")}</small>
                <small>{t("密钥只在当前页面有效。测试连接不会发送文档。", "The key is valid only on this page. Testing the connection sends no documents.")}</small>
              </div>
              {test && <strong role="status">{test}</strong>}
            </>
          ) : (
            <>
              <strong>{job.name}</strong>
              <p>{t("分类模型", "Classification model")}　{providers[model.provider]} · {model.model}</p>
              {job.knowledge.length > 0 && (
                <>
                  <p>{t("分析模型", "Analysis model")}　{model.analysis_model || model.model}</p>
                  <p>{t("知识库", "Knowledge base")}　{job.knowledge.map((k) => k.name).join("、")}</p>
                </>
              )}
              <p>
                {t("将向" + providers[model.provider] + "发送条目原文、章节和上下文" +
                  (job.knowledge.length ? "，以及检索命中的知识片段和文件名" : "") + "。请确认资料允许使用该服务。",
                  "This sends source items, sections and context" + (job.knowledge.length ? ", matched excerpts and file names" : "") +
                  " to " + providers[model.provider] + ". Confirm this service is approved for the material.")}
              </p>
              <p>
                {job.knowledge.length ? t("分析建议需工程师复核。", "An engineer must review the suggested findings. ") : t("没有知识文件，本次仅分类。", "No knowledge files selected. Only classification will run. ")}
                {t("超时后自动重试当前批次，最多两次。已验证的结果会保留，完成后生成新版本。", "Timed-out batches retry up to twice. Verified results are retained. Completion creates a new version.")}
              </p>
            </>
          )}
          {notice}
          <div className="pv-actions">
            {dialog === "model" && (
              <>
                <button disabled={!draft.key.trim() || !complete || working} onClick={() => execute(async () => {
                  setTest("");
                  await api("/api/v3/test", draft);
                  setTest(t("连接成功，模型已返回有效响应。", "The model returned a valid response."));
                })}>
                  {working ? t("正在测试", "Testing") : t("测试连接", "Test connection")}
                </button>
                <button className="pv-action" disabled={working || !complete || (continueRun && !draft.key.trim())}
                  onClick={() => {
                    try {
                      localStorage.setItem(storageKey, JSON.stringify({ ...draft, key: undefined }));
                    } catch {
                      setError(t("浏览器无法保存配置，请允许本地存储后重试。", "Allow local storage to save these settings and try again."));
                      return;
                    }
                    setModel(draft);
                    setError("");
                    setDialog(continueRun ? "confirm" : "");
                  }}>
                  <Check />{continueRun ? t("保存并继续", "Save and continue") : t("保存配置", "Save settings")}
                </button>
              </>
            )}
            {dialog === "confirm" && (
              <>
                <button disabled={working} onClick={() => open("model", true)}>{t("修改配置", "Edit settings")}</button>
                <button className="pv-action" disabled={working} onClick={() => execute(run)}>{t("确认运行", "Confirm run")} <ArrowRight /></button>
              </>
            )}
            {(dialog === "new" || dialog === "knowledge") && (
              <button
                className="pv-action" disabled={working || !(dialog === "new" ? files.length : kb.length)}
                onClick={() => execute(upload)}
              >
                {working ? t("正在上传", "Uploading") : dialog === "new" ? t("开始拆解", "Start extraction") : t("创建新任务", "Create task")} <ArrowRight />
              </button>
            )}
          </div>
        </dialog>
      )}
    </div>
    </PaperPreferences.Provider>
  );
}
