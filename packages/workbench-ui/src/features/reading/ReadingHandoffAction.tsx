import { useUiCopy } from "../../shared/i18n/locale";
import { useState } from "react";
import { storeReadingHandoffIntent, type ReadingFinding, type ReadingHandoff } from "../workspace/readingHandoff";
import { navigate } from "../../shared/navigation";

export function ReadingHandoffAction({ finding, handoff }: { finding: ReadingFinding; handoff: ReadingHandoff }) {
  const ui = useUiCopy();
  const [result, setResult] = useState(""), [error, setError] = useState("");
  const stale = finding.value.status !== "ACTIVE";
  return <div>
    <button type="button" disabled={Boolean(handoff.reason) || stale} title={stale ? ui("旧捕获内容不能转绑当前工作") : ui(handoff.reason) || ui("准备到原先查看的 v{0} 草稿，不会提交任务", [handoff.number])} onClick={() => {
      setError(""); try { setResult(handoff.prepare(finding)); } catch (cause) { setError(cause instanceof Error ? cause.message : "未能准备草稿。"); }
    }}>{ui("带到工作台草稿")}</button>
    {error && <p role="alert">{ui(error)}</p>}
    {result && <div role="status"><p>{ui("已准备核对版 v")}{handoff.number}{ui(" 的工作台草稿，尚未发送。")}{handoff.historical ? ui("这是历史查看版，保持只读；未改绑最新版本。") : ""}{!handoff.durable ? ui("本机存储不可用，草稿仅暂留当前页面会话。") : ""}</p>
      <button type="button" onClick={() => { try { if (handoff.target) { storeReadingHandoffIntent(handoff.target); navigate(handoff.target.url); } } catch (cause) { setError(cause instanceof Error ? cause.message : "请重试打开草稿。"); } }}>{ui("打开已准备草稿")}</button>
      <details><summary>{ui("查看已准备内容")}</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{result}</pre></details></div>}
  </div>;
}
