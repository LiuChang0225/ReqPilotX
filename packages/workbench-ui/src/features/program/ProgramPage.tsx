import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowRight, ArrowUpFromLine, BookOpen, Check, ChevronDown, FileText, Layers3,
  LoaderCircle, Pause, Play, Plus, RefreshCw, Settings2, X, ExternalLink,
} from "lucide-react";
import { api, busy, endpoint, message, type Task } from "./program";
import { Review } from "./ProgramReview";
import "./program.css";
import "./review.css";
import "./source.css";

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
function savedModel(): Settings {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey) || "{}");
    return providers[value.provider] ? { ...defaults, ...value, key: "" } : defaults;
  } catch {
    return defaults;
  }
}

type DialogName = "tasks" | "new" | "knowledge" | "model" | "confirm" | "";
const titles = { tasks: "文档任务", new: "新建任务", knowledge: "配置知识库", model: "模型设置", confirm: "确认在线处理" };

function FilePicker({ knowledge = false, files, change, disabled }: {
  knowledge?: boolean; files: File[]; change: (files: File[]) => void; disabled: boolean;
}) {
  return (
    <div>
      <label className="pv-drop">
        {knowledge ? <BookOpen /> : <ArrowUpFromLine />}
        <b>{knowledge ? "选择知识文件" : "选择客户 PDF"}</b>
        <span>{knowledge ? "PDF、DOCX、XLSX、TXT、MD · 最多 30 份" : "可多选，每份 PDF 创建一个独立任务"}</span>
        <input
          type="file" multiple disabled={disabled}
          aria-label={knowledge ? "知识库文件" : "客户 PDF"}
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
              <button aria-label={"移除 " + file.name} disabled={disabled} onClick={() => change(files.filter((f) => f !== file))}>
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
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [active, setActive] = useState("");
  const [revision, setRevision] = useState("");
  const [dialog, setDialog] = useState<DialogName>("");
  const [model, setModel] = useState<Settings>(savedModel);
  const [draft, setDraft] = useState(model);
  const [test, setTest] = useState("");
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
    if (kb.length > 30) throw new Error("最多选择 30 份知识文件。");
    for (const file of [...files, ...kb]) {
      if (!file.size || file.size > 100 * 1024 * 1024)
        throw new Error(file.name + " 为空文件或超过 100 MB。");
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
      <button aria-label="关闭提示" onClick={() => setError("")}><X /></button>
    </div>
  );
  const paused = job?.phase === "paused";
  const failed = job?.phase === "failed";
  const isStopping = job && stopping.includes(job.id);
  const action = !job?.version ? "拆解" : job.knowledge.length ? "分类与分析" : "判断分类";
  const nextAction = paused ? "继续" + action : failed ? "重试" + action : job?.phase === "done" ? "再次运行" : action;
  const historical = version && job?.version !== version;
  return (
    <div className="pv">
      <header className="pv-head">
        <div className="pv-brand"><Layers3 />ReqPilotX <small>V3</small></div>
        <button className="pv-flat pv-task-button" aria-label="文档任务" aria-expanded={dialog === "tasks"}
          onClick={() => open("tasks")}>
          文档任务 <ChevronDown />
        </button>
        <div className="pv-title">
          <h2 title={job?.name}>{job?.name || "文档工作台"}</h2>
          {job && <p>
            <i className={"pv-dot " + job.phase} />
            {phases[job.phase] || job.message}
            {job.pages ? "　" + job.pages + " 页" : ""}
            {" · " + job.knowledge.length + " 份知识文件"}
          </p>}
        </div>
        <div className="pv-actions">
          <button className="pv-flat pv-model" aria-label="模型设置" onClick={() => open("model")}
            title={providers[model.provider] + (model.key ? " · 已填密钥" : " · 未填密钥")}>
            <Settings2 /><span>模型设置</span>
          </button>
          <button className="pv-flat pv-new" aria-label="新建任务" onClick={() => open("new")}><Plus /><span>新建任务</span></button>
          {job && <>
                {job.version && !historical && !busy(job) && (
                  <button disabled={working} onClick={() => open("knowledge")}><BookOpen />配置知识库</button>
                )}
                {busy(job) ? (
                  <button disabled={working || isStopping} onClick={() => execute(stop)}>
                    <Pause />{isStopping ? "正在暂停" : "暂停任务"}
                  </button>
                ) : historical ? (
                  <button onClick={() => setRevision("")}>返回最新版 <ArrowRight /></button>
                ) : (
                  <button className="pv-action" disabled={working} onClick={requestRun}><Play />{nextAction}</button>
                )}
          </>}
        </div>
      </header>
      <main>
        {!dialog && notice}
        {connectionError && (
          <div className="pv-error" role="alert">
            {connectionError}
            <button onClick={refresh}><RefreshCw />重试</button>
          </div>
        )}
        {job ? (
          <>
            {busy(job) && (
              <div className="pv-progress" role="status">
                <LoaderCircle className="pv-spin" />
                {isStopping ? "已请求暂停，等待当前页或批次处理完毕" : job.message}
                <progress value={job.total > 1 ? job.done : undefined} max={Math.max(1, job.total)} />
              </div>
            )}
            {(paused || failed) && (
              <div className="pv-error" role="status">
                {job.message} {job.version ? "使用相同模型配置可复用已保存的结果。" : "原件已保留，可继续拆解。"}
              </div>
            )}
            {version ? (
              <Review
                key={job.id} job={job} version={version}
                changeVersion={setRevision}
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
                <h2>{paused ? "本地拆解已暂停" : failed ? "本地拆解未完成" : "正在本地拆解 PDF"}</h2>
                <p>{busy(job) ? "完成后将在这里显示原页和条目。此阶段不会调用在线模型。" : "可先核对原件，再从当前任务继续。"}</p>
                <a href={endpoint(job) + "/source"} target="_blank" rel="noreferrer">PDF 原文 <ExternalLink /></a>
              </div>
            )}
          </>
        ) : loaded ? (
          <div className="pv-center pv-start">
            <div className="pv-symbol"><FileText /></div>
            <h2>从一份客户 PDF 开始</h2>
            <p>在本机拆解文档，逐条核对原文，导出可填写的 Excel 需求矩阵。</p>
            <button className="pv-action" onClick={() => open("new")}><ArrowUpFromLine />上传 PDF</button>
            <small>无需密钥即可拆解。在线分类与知识库分析需另行确认。</small>
          </div>
        ) : !connectionError && (
          <div className="pv-center" role="status"><LoaderCircle className="pv-spin" />正在读取任务</div>
        )}
      </main>
      {dialog && (
        <dialog
          key={dialog} ref={modal} aria-label={titles[dialog]} className={"pv-modal" + (dialog === "tasks" ? " pv-tasks" : "")}
          onCancel={(event) => { event.preventDefault(); if (!working) open(""); }}
        >
          <div className="pv-heading">
            <h2>{titles[dialog]}</h2>
            <button aria-label="关闭" disabled={working} onClick={() => open("")}><X /></button>
          </div>
          {dialog === "tasks" ? (
            <>
              <button className="pv-action" onClick={() => open("new")}><Plus />新建任务</button>
        <nav aria-label="文档任务">
          {tasks.map((t) => (
            <button
              key={t.id} aria-current={job.id === t.id}
              onClick={() => { selectJob(t.id); open(""); }} title={t.name + " · " + t.message}
            >
              <FileText />
              <span className="pv-task-name">
                {t.name}
                <small className="pv-task-name">
                  <i className={"pv-dot " + t.phase} />
                  {phases[t.phase] || t.message}
                  {busy(t) && t.total > 1 ? " · " + t.done + "/" + t.total :
                    t.pages ? " · " + t.pages + " 页" : ""}
                  {!!t.knowledge.length && " · 知识库 " + t.knowledge.length}
                </small>
              </span>
            </button>
          ))}
          {loaded && !tasks.length && <p>还没有文档任务</p>}
        </nav>
            </>
          ) : dialog === "new" || dialog === "knowledge" ? (
            <>
              {dialog === "new" ? (
                <>
                  <FilePicker files={files} change={setFiles} disabled={working} />
                  <p>知识库可选。本次所有任务共用下方所选文件，也可以在拆解完成后配置。</p>
                </>
              ) : (
                <>
                  <p>当前知识库　{job.knowledge.map((k) => k.name).join("、") || "未配置"}</p>
                  <p>请选择完整的知识文件集合。沿用拆解稿新建任务，历史版本和人工复核意见保留在原任务中。</p>
                </>
              )}
              <FilePicker knowledge files={kb} change={setKb} disabled={working} />
              <p>单个文件最多 100 MB。本地处理不会向在线模型发送文档。</p>
            </>
          ) : dialog === "model" ? (
            <>
              {continueRun && <p>先填写模型配置，下一步确认本次发送的内容。</p>}
              <label>
                模型服务
                <select
                  value={draft.provider} disabled={working}
                  onChange={(e) => configure({
                    provider: e.target.value, key: "", resource: "", analysis_model: "",
                    model: e.target.value === "go" ? "deepseek-v4.1-flash" : e.target.value === "qwen" ? "qwen-plus" : "",
                  })}
                >
                  {Object.entries(providers).map(([v, k]) => <option value={v} key={v}>{k}</option>)}
                </select>
              </label>
              {draft.provider === "azure" && input("Azure 资源名", "resource", "不含 .openai.azure.com")}
              {draft.provider === "go" ? <p>{draft.model}</p> : (
                <>
                  {input("分类模型 / 部署名", "model", "请输入模型名称")}
                  {input("分析模型 / 部署名", "analysis_model", "留空沿用分类模型")}
                </>
              )}
              {input("API Key", "key", "仅当前页面有效")}
              <p>密钥不会保存到本机，刷新后需重新填写。测试连接只发送测试请求。</p>
              {test && <strong role="status">{test}</strong>}
            </>
          ) : (
            <>
              <strong>{job.name}</strong>
              <p>分类模型　{providers[model.provider]} · {model.model}</p>
              {job.knowledge.length > 0 && (
                <>
                  <p>分析模型　{model.analysis_model || model.model}</p>
                  <p>知识库　{job.knowledge.map((k) => k.name).join("、")}</p>
                </>
              )}
              <p>
                将向{providers[model.provider]}发送条目原文、章节和上下文
                {job.knowledge.length ? "，以及检索命中的知识片段和文件名" : ""}。请确认资料允许使用该服务。
              </p>
              <p>
                {job.knowledge.length ? "分析建议需工程师复核。" : "没有知识文件，本次仅分类。"}
                将复用相同配置下已验证的结果，完成后生成新版本，保留原文和本任务的人工复核意见。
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
                  setTest("连接成功，模型已返回有效响应。");
                })}>
                  {working ? "正在测试" : "测试连接"}
                </button>
                <button className="pv-action" disabled={working || !complete || (continueRun && !draft.key.trim())}
                  onClick={() => {
                    try {
                      localStorage.setItem(storageKey, JSON.stringify({ ...draft, key: undefined }));
                    } catch {
                      setError("浏览器无法保存配置，请允许本地存储后重试。");
                      return;
                    }
                    setModel(draft);
                    setError("");
                    setDialog(continueRun ? "confirm" : "");
                  }}>
                  <Check />{continueRun ? "保存并继续" : "保存配置"}
                </button>
              </>
            )}
            {dialog === "confirm" && (
              <>
                <button disabled={working} onClick={() => open("model", true)}>修改配置</button>
                <button className="pv-action" disabled={working} onClick={() => execute(run)}>确认运行 <ArrowRight /></button>
              </>
            )}
            {(dialog === "new" || dialog === "knowledge") && (
              <button
                className="pv-action" disabled={working || !(dialog === "new" ? files.length : kb.length)}
                onClick={() => execute(upload)}
              >
                {working ? "正在上传" : dialog === "new" ? "开始拆解" : "创建新任务"} <ArrowRight />
              </button>
            )}
          </div>
        </dialog>
      )}
    </div>
  );
}
