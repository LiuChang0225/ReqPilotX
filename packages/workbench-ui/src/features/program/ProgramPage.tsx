import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  ArrowUpFromLine,
  BookOpen,
  Check,
  ChevronLeft,
  ChevronRight,
  Download,
  FileText,
  Layers3,
  LoaderCircle,
  Plus,
  Search,
  Settings2,
  X,
} from "lucide-react";
import "./program.css";

type Task = {
  id: string;
  name: string;
  phase: string;
  message: string;
  done: number;
  total: number;
  pages: number;
  items: number;
  warnings: number;
  knowledge: { name: string }[];
  version?: string;
  versions?: string[];
};
type RecordRow = {
  id: string;
  kind: string;
  text: string;
  context?: string;
  page: number;
  section: string;
  method: string;
  continuation_of?: string;
  pending_binding?: boolean;
  header_from?: string;
  row_key?: string;
};
type Decision = {
  category: string;
  classification: string;
  status?: string;
  analysis?: string;
  citation?: string;
  quote?: string;
};
type Results = {
  items: RecordRow[];
  results: Record<string, Decision>;
  warnings: [number, string][];
  meta: { model?: string; analysis_model?: string };
};
type Settings = {
  provider: string;
  model: string;
  analysis_model: string;
  key: string;
  resource: string;
};
const defaults: Settings = {
  provider: "qwen",
  model: "qwen-plus",
  analysis_model: "",
  key: "",
  resource: "",
};
const providers: Record<string, string> = {
  qwen: "阿里云百炼",
  go: "OpenCode Go",
  azure: "Azure OpenAI",
};
const busy = (t: Task) =>
  ["queued", "extracting", "analyzing"].includes(t.phase);
const message = (e: unknown) =>
  e instanceof Error ? e.message : "无法完成请求";
const endpoint = (t: Task) => "/api/v3/tasks/" + t.id;
async function api<T>(url: string, body?: FormData | object): Promise<T> {
  const r = await fetch(
    url,
    body instanceof FormData
      ? { method: "POST", body }
      : body
        ? {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          }
        : { cache: "no-store" },
  );
  if (!r.ok) {
    const msg = await r.json().catch(() => ({}));
    throw new Error(
      typeof msg.detail === "string"
        ? msg.detail
        : "请求失败，请检查本地服务。",
    );
  }
  return r.json();
}

export function ProgramPage() {
  const [tasks, setTasks] = useState<Task[]>([]),
    [active, setActive] = useState(""),
    [dialog, setDialog] = useState<"model" | "new" | "">("");
  const [model, setModel] = useState<Settings>(() => {
    try {
      return {
        ...defaults,
        ...JSON.parse(localStorage.getItem("reqpilotx-v3-model") || "{}"),
        key: "",
      };
    } catch {
      return defaults;
    }
  });
  const [error, setError] = useState(""),
    [working, setWorking] = useState(false),
    [test, setTest] = useState("");
  const [files, setFiles] = useState<File[]>([]),
    [kb, setKb] = useState<File[]>([]);
  const [data, setData] = useState<Results>(),
    [selected, setSelected] = useState(""),
    [search, setSearch] = useState(""),
    [filter, setFilter] = useState("全部");
  const [page, setPage] = useState(1),
    [revision, setRevision] = useState("");
  const job = tasks.find((t) => t.id === active) || tasks[0];
  const refresh = useCallback(async () => {
    try {
      setTasks(await api<Task[]>("/api/v3/tasks"));
    } catch (e) {
      setError(message(e));
    }
  }, []);
  const running = tasks.some(busy);
  useEffect(() => {
    void refresh();
    if (running) {
      const timer = setInterval(refresh, 1800);
      return () => clearInterval(timer);
    }
  }, [refresh, running]);
  const id = job?.id,
    version = revision || job?.version;
  useEffect(() => {
    let alive = true;
    setData(undefined);
    setPage(1);
    setSelected("");
    setFilter("全部");
    setSearch("");
    if (id && version)
      api<Results>("/api/v3/tasks/" + id + "/items?version=" + version)
        .then((v) => {
          if (alive) setData(v);
        })
        .catch((e) => setError(message(e)));
    return () => {
      alive = false;
    };
  }, [id, version]);
  const rows = useMemo(
    () =>
      data?.items.filter(
        (i) =>
          (filter === "全部" ||
            i.kind === filter ||
            (filter === "待核对" &&
              data.warnings.some((w) => w[0] === i.page)) ||
            (filter === "需求" &&
              ["功能", "质量", "约束", "项目", "过程"].includes(
                data.results[i.continuation_of || i.id]?.category,
              ))) &&
          (i.text + i.id + i.section)
            .toLowerCase()
            .includes(search.trim().toLowerCase()),
      ) ?? [],
    [data, search, filter],
  );
  async function execute(fn: () => Promise<void>) {
    setWorking(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(message(e));
    } finally {
      setWorking(false);
    }
  }
  async function upload() {
    let first = "";
    for (const pdf of files) {
      const form = new FormData();
      form.append("pdf", pdf);
      kb.forEach((x) => form.append("knowledge", x));
      const t = await api<Task>("/api/v3/tasks", form);
      if (!first) first = t.id;
      setFiles((f) => f.filter((x) => x !== pdf));
      setTasks((prev) => [t, ...prev]);
    }
    setRevision("");
    setActive(first);
    setDialog("");
    setKb([]);
    await refresh();
  }
  async function run() {
    if (job.version && !model.key) {
      open("model");
      return;
    }
    if (
      job.version &&
      !window.confirm(
        "将向" +
          providers[model.provider] +
          "发送拆解条目" +
          (job.knowledge.length ? "和检索命中的知识片段" : "") +
          "。请确认本次文档允许使用该服务。",
      )
    )
      return;
    await api(endpoint(job) + "/run", job.version ? model : {});
    setRevision("");
    await refresh();
  }
  function configure(change: Partial<Settings>) {
    setTest("");
    setModel({ ...model, ...change });
  }
  const input = (label: string, field: keyof Settings, hint: string) => (
    <label>
      {label}
      <input
        required={field === "model" || field === "key"}
        type={field === "key" ? "password" : "text"}
        autoComplete="off"
        placeholder={hint}
        value={model[field]}
        onChange={(e) => configure({ [field]: e.target.value })}
      />
    </label>
  );
  const open = (which: "model" | "new") => {
    setDialog(which);
    setError("");
    setTest("");
  };
  const uploadBox = (isKb: boolean) => (
    <label className="pv-drop">
      {isKb ? <BookOpen /> : <ArrowUpFromLine />}
      <b>{isKb ? "上传知识库（可选）" : "选择客户 PDF"}</b>
      <span>
        {isKb ? "PDF、DOCX、XLSX、TXT、MD" : "支持多选，每份创建独立任务"}
      </span>
      <input
        type="file"
        aria-label={isKb ? "知识库文件" : "客户 PDF"}
        multiple
        accept={isKb ? ".pdf,.docx,.xlsx,.txt,.md" : ".pdf"}
        onChange={(e) =>
          (isKb ? setKb : setFiles)(Array.from(e.target.files || []))
        }
      />
      <strong>{(isKb ? kb : files).map((x) => x.name).join(" · ")}</strong>
    </label>
  );
  const notice = error && (
    <div className="pv-error" role="alert">
      {error}
      <button onClick={() => setError("")}>
        <X />
      </button>
    </div>
  );
  return (
    <div className="pv">
      <aside>
        <div className="pv-brand">
          <Layers3 /> ReqPilotX <small>V3</small>
        </div>
        <button className="pv-action" onClick={() => open("new")}>
          <Plus />
          新建任务
        </button>
        <h4>文档任务 · {tasks.length}</h4>
        <nav>
          {tasks.map((t) => (
            <button
              key={t.id}
              className={job.id === t.id ? "picked" : ""}
              onClick={() => {
                setRevision("");
                setActive(t.id);
              }}
            >
              <FileText />
              <span title={t.name}>
                {t.name}
                <small>{t.message}</small>
              </span>
            </button>
          ))}
        </nav>
        <button className="pv-model" onClick={() => open("model")}>
          <Settings2 />
          <span>
            模型设置
            <small>
              {providers[model.provider]} ·{" "}
              {model.key ? "已填写密钥" : "未连接"}
            </small>
          </span>
        </button>
      </aside>
      <main>
        {!dialog && notice}
        {job ? (
          <>
            <header>
              <div>
                <h2 title={job.name}>{job.name}</h2>
                <p>
                  {job.message}　
                  {job.pages ? job.pages + " 页 · " + job.items + " 条" : ""}　
                  {job.knowledge.length} 份知识文件
                </p>
              </div>
              <div className="pv-actions">
                {job.versions && job.versions.length > 1 && (
                  <select
                    aria-label="交付版本"
                    value={version}
                    onChange={(e) => setRevision(e.target.value)}
                  >
                    {job.versions.map((v, i) => (
                      <option key={v} value={v}>
                        版本 {i + 1}
                      </option>
                    ))}
                  </select>
                )}
                {job.version && !busy(job) && (
                  <label
                    className="pv-kb"
                    title="保留原任务，复用相同拆解结果，使用本次选择的知识文件"
                  >
                    <BookOpen />
                    配置知识库
                    <input
                      type="file"
                      multiple
                      aria-label="配置知识库"
                      accept=".txt,.md,.docx,.xlsx,.pdf"
                      disabled={working}
                      onChange={(e) => {
                        const files = Array.from(e.target.files || []);
                        e.target.value = "";
                        if (!files.length) return;
                        void execute(async () => {
                          const form = new FormData();
                          files.forEach((f) => form.append("knowledge", f));
                          const next = await api<Task>(
                            endpoint(job) + "/knowledge",
                            form,
                          );
                          setRevision("");
                          setTasks((prev) => [next, ...prev]);
                          setActive(next.id);
                        });
                      }}
                    />
                  </label>
                )}
                {job.version && (
                  <a href={endpoint(job) + "/excel?version=" + version}>
                    <Download />
                    导出 Excel
                  </a>
                )}
                {busy(job) ? (
                  <button
                    disabled={working}
                    onClick={() =>
                      execute(async () => {
                        await api(endpoint(job) + "/stop", {});
                        await refresh();
                      })
                    }
                  >
                    停止任务
                  </button>
                ) : (
                  <button
                    className="pv-action"
                    disabled={working}
                    onClick={() => execute(run)}
                  >
                    {job.version
                      ? job.knowledge.length
                        ? "分类与分析"
                        : "判断分类"
                      : "继续拆解"}
                    <ArrowRight />
                  </button>
                )}
              </div>
            </header>
            {busy(job) && (
              <progress value={job.done} max={Math.max(1, job.total)} />
            )}
            {data ? (
              <div className="pv-grid">
                <section>
                  <div className="pv-bar">
                    <a
                      href={endpoint(job) + "/source"}
                      target="_blank"
                      rel="noreferrer"
                    >
                      PDF 原文 ↗
                    </a>
                    <div>
                      <button
                        aria-label="上一页"
                        disabled={page === 1}
                        onClick={() => setPage(page - 1)}
                      >
                        <ChevronLeft />
                      </button>
                      {page} / {job.pages}
                      <button
                        aria-label="下一页"
                        disabled={page === job.pages}
                        onClick={() => setPage(page + 1)}
                      >
                        <ChevronRight />
                      </button>
                    </div>
                  </div>
                  <div className="pv-paper">
                    <img
                      src={
                        endpoint(job) + "/page/" + page + "?item=" + selected
                      }
                      alt={"PDF 第 " + page + " 页"}
                    />
                  </div>
                </section>
                <section>
                  <div className="pv-bar">
                    <div>
                      <Search />
                      <input
                        aria-label="搜索"
                        placeholder="查找编号或原文"
                        value={search}
                        onChange={(e) => setSearch(e.target.value)}
                      />
                    </div>
                    <select
                      aria-label="筛选条目"
                      value={filter}
                      onChange={(e) => setFilter(e.target.value)}
                    >
                      {[
                        "全部",
                        "需求",
                        "正文",
                        "章节",
                        "表",
                        "图",
                        "公式",
                        "待核对",
                      ].map((v) => (
                        <option key={v}>{v}</option>
                      ))}
                    </select>
                  </div>
                  <div className="pv-list" key={search + filter}>
                    <details>
                      <summary>
                        {rows.length} 条记录　·　{data.warnings.length}{" "}
                        个复核提示　·　{data.meta.model || "尚未分类"}
                      </summary>
                      <p>
                        知识库　
                        {job.knowledge.map((k) => k.name).join(" · ") ||
                          "未上传，仅支持分类"}
                      </p>
                      {data.warnings.map(([p, w], i) => (
                        <button
                          key={i}
                          onClick={() => {
                            setPage(p);
                            setSelected("");
                          }}
                        >
                          P{p}　{w}
                        </button>
                      ))}
                    </details>
                    {rows.map((r) => {
                      const a = data.results[r.continuation_of || r.id];
                      return (
                        <button
                          key={r.id}
                          className={
                            "pv-row " + (selected === r.id ? "picked" : "")
                          }
                          onClick={() => {
                            setSelected(r.id);
                            setPage(r.page);
                          }}
                        >
                          <span>
                            <b>{r.id}</b>　P{r.page}　{r.kind}　
                            {r.method === "OCR" ? "OCR · 待核对" : ""}
                            {a && (
                              <em>
                                {a.category}　{a.status}
                              </em>
                            )}
                          </span>
                          {r.section && r.section !== r.text && (
                            <small>{r.section}</small>
                          )}
                          {r.header_from && (
                            <small>
                              表头 {r.header_from}
                              {r.row_key && "　行键 " + r.row_key}
                              {r.continuation_of && "　续接 " + r.continuation_of}
                              {r.pending_binding && "　归属待核对"}
                            </small>
                          )}
                          {r.context && <small>{r.context}</small>}
                          <span className="pv-body">
                            {r.text || "查看原页图像"}
                          </span>
                          {a && <small>{a.classification}</small>}
                          {a?.analysis && (
                            <span className="pv-find">{a.analysis}</span>
                          )}
                          {a?.quote && (
                            <small>
                              {a.citation}　「{a.quote}」
                            </small>
                          )}
                        </button>
                      );
                    })}
                  </div>
                </section>
              </div>
            ) : (
              <div className="pv-empty">
                {busy(job) && <LoaderCircle className="pv-spin" />}
                <h2>{job.message}</h2>
                {job.phase === "failed" && (
                  <p>原件已保留，检查后可从当前任务继续。</p>
                )}
              </div>
            )}
          </>
        ) : (
          <div className="pv-empty">
            <div className="pv-symbol">
              <Layers3 />
            </div>
            <h2>从客户文档开始</h2>
            <p>本地拆解 PDF，核对原文后再启动分类与知识库分析。</p>
            <button className="pv-action" onClick={() => open("new")}>
              上传 PDF <ArrowRight />
            </button>
          </div>
        )}
      </main>
      {dialog && (
        <div className="pv-shade">
          <section
            role="dialog"
            aria-modal="true"
            aria-label={dialog === "new" ? "新建任务" : "模型设置"}
            className="pv-modal"
          >
            <div className="pv-heading">
              <h2>{dialog === "new" ? "新建任务" : "模型设置"}</h2>
              <button
                aria-label="关闭"
                disabled={working}
                onClick={() => setDialog("")}
              >
                <X />
              </button>
            </div>
            {dialog === "new" ? (
              <>
                {uploadBox(false)}
                {uploadBox(true)}
                <p>
                  每份任务绑定本次选择的知识文件。本地拆解不会向在线模型发送文档。
                </p>
              </>
            ) : (
              <>
                <label>
                  模型服务
                  <select
                    value={model.provider}
                    onChange={(e) =>
                      configure({
                        provider: e.target.value,
                        key: "",
                        resource: "",
                        model:
                          e.target.value === "go"
                            ? "deepseek-v4.1-flash"
                            : e.target.value === "qwen"
                              ? "qwen-plus"
                              : "",
                        analysis_model: "",
                      })
                    }
                  >
                    {Object.entries(providers).map(([v, k]) => (
                      <option value={v} key={v}>
                        {k}
                      </option>
                    ))}
                  </select>
                </label>
                {model.provider === "azure" &&
                  input("Azure 资源名", "resource", "不含 .openai.azure.com")}
                {model.provider !== "go" ? (
                  <>
                    {input("分类模型 / 部署名", "model", "请输入模型名称")}
                    {input(
                      "分析模型 / 部署名",
                      "analysis_model",
                      "留空沿用分类模型",
                    )}
                  </>
                ) : (
                  <p>{model.model}</p>
                )}
                {input("API Key", "key", "仅当前页面有效")}
                <p>
                  只保存供应商和模型名称。密钥仅用于当前页面发起的任务，刷新后需重新填写。
                </p>
                {test && <strong role="status">{test}</strong>}
              </>
            )}
            {notice}
            <div className="pv-actions">
              {dialog === "model" && (
                <button
                  disabled={!model.key || working}
                  onClick={() =>
                    execute(async () => {
                      await api("/api/v3/test", model);
                      setTest("连接成功，模型已返回有效响应。");
                    })
                  }
                >
                  测试连接
                </button>
              )}
              {dialog === "model" ? (
                <button
                  className="pv-action"
                  disabled={working || !model.model}
                  onClick={() => {
                    localStorage.setItem(
                      "reqpilotx-v3-model",
                      JSON.stringify({ ...model, key: undefined }),
                    );
                    setDialog("");
                    setError("");
                  }}
                >
                  <Check />
                  保存配置
                </button>
              ) : (
                <button
                  disabled={working || !files.length}
                  className="pv-action"
                  onClick={() => execute(upload)}
                >
                  {working ? "正在上传" : "开始拆解"}
                  <ArrowRight />
                </button>
              )}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
