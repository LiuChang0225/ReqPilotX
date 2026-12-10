import { useUiCopy } from "../../shared/i18n/locale";
import type {
  EntryClassificationResponse,
  EntryClassificationType,
  RequirementTreeNode,
} from "../../shared/api/contracts";
import {
  ENTRY_CLASSIFICATION_OPTIONS,
  effectiveEntryClassificationType,
  entryClassificationForNode,
  entryClassificationLabel,
} from "./entryClassificationModel";

export function EntryClassificationInspector({
  node,
  classification,
  busy,
  onChange,
}: {
  node: RequirementTreeNode | null;
  classification: EntryClassificationResponse | null;
  busy: boolean;
  onChange: (
    workflowNodeId: string,
    entryType: EntryClassificationType | null,
  ) => void;
}) {
  const ui = useUiCopy();
  const entry = entryClassificationForNode(classification, node?.id || "");
  if (!node) {
    return (
      <section className="entry-classification-inspector" aria-label={ui("需求基线判断")}>
        <p>{ui("选择一条原文内容后，可核对它是否属于需求以及需求类型。")}</p>
      </section>
    );
  }
  if (!classification) {
    return (
      <section
        className="entry-classification-inspector is-unavailable"
        aria-label={ui("需求基线判断")}
      >
        <header>
          <div>
            <span>{ui("需求基线判断")}</span>
            <strong>{ui("判断结果暂不可用")}</strong>
          </div>
        </header>
        <p>{ui("当前原文仍可浏览；同步判断结果后即可继续核对，不会改写来源内容。")}</p>
      </section>
    );
  }
  if (!entry) {
    return (
      <section className="entry-classification-inspector is-structure" aria-label={ui("需求基线判断")}>
        <header>
          <div>
            <span>{ui("需求基线判断")}</span>
            <strong>{ui("结构标题不作为需求判断")}</strong>
          </div>
        </header>
        <p>{ui("该标题仍会完整保留在基线和导出矩阵中，用于呈现原文件层级。")}</p>
      </section>
    );
  }

  const currentType = effectiveEntryClassificationType(entry);
  const accepted = classification?.snapshot.status === "ACCEPTED";
  return (
    <section className="entry-classification-inspector" aria-label={ui("需求基线判断")}>
      <header>
        <div>
          <span>{ui("需求基线判断")}</span>
          <strong>{entryClassificationLabel(currentType)}</strong>
        </div>
        <small>
          {accepted
            ? ui("本轮分类已接受")
            : entry.human_override
              ? ui("人工指定 · 已保存")
              : entry.suggestion_source === "NONE"
                ? ui("尚未判断 · 等待人工选择")
                : ui("Agent 建议 · 可人工修改")}
        </small>
      </header>
      <p>
        {ui("技术需求和非技术需求纳入需求基线；信息 / 参考保留原文但不进入后续需求分析。本步骤不改写、摘要或拆分原文。")}
      </p>
      <div className="entry-classification-options">
        {ENTRY_CLASSIFICATION_OPTIONS.map((option) => (
          <button
            key={option.value}
            type="button"
            aria-label={option.label}
            aria-pressed={currentType === option.value}
            disabled={busy || accepted}
            onClick={() => onChange(entry.workflow_node_id, option.value)}
          >
            <strong>{option.label}</strong>
            <small>{option.description}</small>
          </button>
        ))}
      </div>
      <footer>
        <span>{accepted ? ui("分类已锁定") : ui("修改会自动保存")}</span>
        {entry.human_override && !accepted ? (
          <button
            type="button"
            className="text-button"
            disabled={busy}
            onClick={() => onChange(entry.workflow_node_id, null)}
          >
            {ui("清除人工分类")}
          </button>
        ) : null}
      </footer>
    </section>
  );
}
