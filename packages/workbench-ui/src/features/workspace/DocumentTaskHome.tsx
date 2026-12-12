import { useUiCopy } from "../../shared/i18n/locale";
import { useDocumentAgent } from "./DocumentAgentContext";
import { isAgentTaskActive } from "./documentWorkSummary";

export function DocumentTaskHome() {
  const ui = useUiCopy();
  const task = useDocumentAgent()?.task;
  const message = isAgentTaskActive(task)
    ? "条目校验通过后会显示在这里。"
    : task?.task_id ? "已保存原件。继续构建后，可在这里核对需求。"
    : "开始构建后，可在这里核对需求。";
  return <section className="document-task-home" aria-label={ui("原文需求清单")}>
    <table>
      <thead><tr><th scope="col">{ui("原文条目")}</th><th scope="col">{ui("判定 / 类别")}</th><th scope="col">{ui("来源")}</th></tr></thead>
      <tbody><tr><td colSpan={3}>{ui(message)}</td></tr></tbody>
    </table>
  </section>;
}
