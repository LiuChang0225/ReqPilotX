import { useEffect, useRef, useState } from "react";
import { Check, ChevronLeft, ChevronRight, ExternalLink, LoaderCircle, Minus, Plus, RefreshCw, X } from "lucide-react";
import { message, reviewOptions, type RecordRow, type Assessment } from "./program";

function Preview({ src, page, zoom }: { src: string; page: number; zoom: number }) {
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  return (
    <div className="pv-paper">
      {state === "loading" && <span role="status"><LoaderCircle className="pv-spin" />正在加载原页</span>}
      {state === "error" ? (
        <div className="pv-center">
          <p>原页预览暂不可用，可打开 PDF 原文核对。</p>
          <button onClick={() => setState("loading")}><RefreshCw />重试</button>
        </div>
      ) : (
        <img
          className={zoom === 0 ? "pv-fit" : ""}
          style={{ width: zoom ? zoom + "%" : "100%", visibility: state === "ready" ? "visible" : "hidden" }}
          src={src}
          alt={"PDF 第 " + page + " 页"}
          onLoad={() => setState("ready")}
          onError={() => setState("error")}
        />
      )}
    </div>
  );
}

export function ReviewDialog({ row, initial, onSave, onClose }: {
  row: RecordRow;
  initial?: Assessment;
  onSave: (draft: Assessment) => Promise<void>;
  onClose: () => void;
}) {
  const modal = useRef<HTMLDialogElement>(null);
  const [decision, setDecision] = useState(initial?.decision || "");
  const [note, setNote] = useState(initial?.note || "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const changed = decision !== (initial?.decision || "") || note.trim() !== (initial?.note || "");
  useEffect(() => {
    const el = modal.current!;
    el.showModal();
    return () => el.close();
  }, []);
  async function save() {
    setSaving(true);
    setError("");
    try {
      await onSave({ decision, note: note.trim() });
    } catch (e) {
      setSaving(false);
      setError(message(e));
    }
  }
  return (
    <dialog ref={modal} aria-label="人工复核" className="pv-modal"
      onCancel={(e) => { e.preventDefault(); if (!saving) onClose(); }}>
      <div className="pv-heading">
        <h2>人工复核</h2>
        <button aria-label="关闭" disabled={saving} onClick={onClose}><X /></button>
      </div>
      <div className="pv-excerpt">
        <strong>{row.id}　第 {row.page} 页</strong>
        {row.continuation_of && <p>{row.continuation_side === "before" ? "表尾归属次页" : "跨页续段"}，意见将保存到主项 {row.continuation_of}。</p>}
        {row.rows && <p>第 {row.rows[0]}{row.rows[0] !== row.rows[1] && "–" + row.rows[1]} 行{row.row_key && "　行键 " + row.row_key}</p>}
        <span>{row.table && row.kind === "表" ? row.table_caption || row.row_key || "按原表复核" : row.text || "查看原页图像"}</span>
      </div>
      <label>
        工程师决定
        <select value={decision} disabled={saving} onChange={(e) => setDecision(e.target.value)}>
          <option value="">未选择</option>
          {reviewOptions.map((item) => <option key={item}>{item}</option>)}
        </select>
      </label>
      <label>
        复核备注
        <textarea value={note} rows={3} maxLength={1000} disabled={saving}
          placeholder="可选，最多 1000 字" onChange={(e) => setNote(e.target.value)} />
      </label>
      <p>保存后生成新版本和对应的 Excel。复核意见单独记录，保留原文和模型判断。</p>
      {error && <div role="alert" className="pv-error">{error}</div>}
      <div className="pv-actions">
        {initial && (
          <button disabled={saving} onClick={() => { setDecision(""); setNote(""); }}>清空意见</button>
        )}
        <button className="pv-action" disabled={!changed || saving} onClick={save}>
          {saving ? <LoaderCircle className="pv-spin" /> : <Check />}
          {saving ? "正在生成新版本" : "保存复核"}
        </button>
      </div>
    </dialog>
  );
}


export function PdfPane({ base, page, id, last, go, excluded }: {
  base: string; page: number; id?: string; last: number; go: (p: number) => void; excluded?: string;
}) {
  const [zoom, setZoom] = useState(0);
  const src = base + "/page/" + page + (id ? "?item=" + encodeURIComponent(id) : "");
  return (
    <section className="pv-doc" aria-label="原文定位">
      <div className="pv-bar">
        <a href={base + "/source#page=" + page} target="_blank" rel="noreferrer">
          PDF 原文 <ExternalLink />
        </a>
        <div className="pv-pager">
          <button aria-label="上一页" disabled={page <= 1} onClick={() => go(page - 1)}><ChevronLeft /></button>
          <input
            key={page} aria-label="跳转页码" inputMode="numeric" defaultValue={page}
            onFocus={(e) => e.target.select()}
            onKeyDown={(e) => {
              if (e.key === "Enter") e.currentTarget.blur();
              if (e.key === "Escape") { e.currentTarget.value = String(page); e.currentTarget.blur(); }
            }}
            onBlur={(e) => {
              const value = Number(e.target.value);
              e.target.value = String(page);
              if (value && value !== page) go(value);
            }}
          />
          / {last}
          <button aria-label="下一页" disabled={page >= last} onClick={() => go(page + 1)}><ChevronRight /></button>
        </div>
        <div className="pv-pager pv-zoom">
          <button aria-label="缩小" disabled={!zoom} onClick={() => setZoom(zoom <= 100 ? 0 : zoom - 25)}><Minus /></button>
          <button title="适应整页" onClick={() => setZoom(0)}>{zoom ? zoom + "%" : "整页"}</button>
          <button aria-label="放大" disabled={zoom >= 250} onClick={() => setZoom(zoom ? zoom + 25 : 125)}><Plus /></button>
        </div>
      </div>
      <Preview key={src} src={src} page={page} zoom={zoom} />
      <div className="pv-location">
        {id ? <><i />{id}　原文定位</> : excluded || "本页没有匹配条目"}
      </div>
    </section>
  );
}
