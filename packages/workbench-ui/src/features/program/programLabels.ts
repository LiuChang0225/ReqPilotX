import type { Section, Visual } from "./outline";

export type Translate = (zh: string, en: string) => string;

// Use the original enum as the filter value and translate only the displayed label.
const terms: Record<string, string> = {
  "待核对": "Needs verification", "拆分条目": "Split items", "跨页关联": "Across pages",
  "仅供回查": "Reference only", "逐行定位": "Line highlights", "未复核": "Not reviewed",
  "有复核意见": "With reviews", "已核对": "Verified", "需修订": "Revision needed",
  "待澄清": "Clarification needed", "未分类": "Unclassified", "需求": "Requirements",
  "非需求": "Non-requirement", "待判定": "Undecided", "功能": "Function", "质量": "Quality",
  "约束": "Constraint", "项目": "Project", "过程": "Process", "符合": "Compliant",
  "部分符合": "Partially compliant", "不符合": "Non-compliant", "证据不足": "Insufficient evidence",
  "封面": "Cover", "目录": "Contents", "前言": "Foreword", "文档标题": "Title", "正文": "Text", "对照原文": "Parallel text", "同段对照原文": "Parallel text",
  "图": "Figure", "表": "Table", "图题": "Figure caption", "表题": "Table caption",
  "章节": "Section", "公式": "Formula", "表注": "Table note", "页眉": "Header",
  "页脚": "Footer", "页码": "Page number", "原页": "Page", "注": "Note", "列表": "List",
  "父项": "Parent", "子项": "Child", "状态下的条目": "Items in this state", "清单条目": "List item",
  "清单注释": "List note", "关联清单": "Related list", "同项独立条件": "Other condition",
  "所属清单项": "Parent list item", "同组后文": "Later in group", "清单引文": "List introduction", "所属状态": "Parent state", "同组前文": "Earlier in group",
};
export const term = (t: Translate, value: string) => t(value, terms[value] ?? value);
export const pageText = (t: Translate, n: string | number) => t("第 " + n + " 页", "Page " + n);
export const sectionTitle = (t: Translate, node: Section) =>
  !node.path.length ? pageText(t, node.from) : node.front ? term(t, node.title) : node.title;
export const visualTitle = (t: Translate, v: Visual) => {
  const first = v.parts[0];
  if (v.kind === "表" ? first.table_caption : first.caption) return v.title;
  return t(v.title, (v.kind === "表" ? "Original table" : "Original figure") + " · Page " + first.page);
};
