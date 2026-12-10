import type { IconName } from "../../shared/ui/Icon";

export type SourceStage = {
  stage: "MAP" | "ITEMS" | "DECOMPOSITION" | "ASSESSMENT";
  artifact_sha256: string;
  stage_version_id?: string;
  count: number;
};

type StagePresentation = { title: string; action: string; region: string; icon: IconName };

export const sourceStagePresentation: Record<SourceStage["stage"], StagePresentation> = {
  MAP: { title: "核对文档结构", action: "查看文档结构", region: "阶段文档结构", icon: "tree" },
  ITEMS: { title: "核对原文条目", action: "查看条目与分类", region: "阶段原文条目", icon: "requirement" },
  DECOMPOSITION: { title: "核对需求拆分", action: "查看需求拆分", region: "阶段需求拆分", icon: "split" },
  ASSESSMENT: { title: "核对符合性建议", action: "查看符合性建议", region: "阶段符合性建议", icon: "evidence" },
};

export const sourceStageVersion = (stage: SourceStage) => stage.stage_version_id || stage.artifact_sha256;

export function focusedSourceStage(stages: SourceStage[], phase?: string, confirmationRequired = false) {
  const candidates: SourceStage["stage"][] = ["MAP", "ITEMS", "DECOMPOSITION", "ASSESSMENT"];
  const preferred = confirmationRequired ? "MAP" : phase === "STRUCTURE" ? "MAP"
    : phase === "SOURCE_ITEMS" ? "ITEMS" : phase === "PARSER" ? undefined : phase;
  const end = candidates.findIndex(stage => stage === preferred);
  if (end >= 0) candidates.splice(end + 1);
  return candidates.reverse().map(stage => stages.find(item => item.stage === stage)).find(Boolean);
}
