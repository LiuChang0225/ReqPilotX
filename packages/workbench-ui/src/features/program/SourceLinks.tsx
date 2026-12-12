import { useId, useState } from "react";
import { ArrowUpRight, ChevronDown, Link2 } from "lucide-react";
import { useProgramLanguage } from "./language";
import { keyFor, type Outline } from "./outline";
import type { RecordRow } from "./program";
import { pageText, term, type Translate } from "./programLabels";

type Link = {
  label: string;
  target?: RecordRow;
  navigationOnly?: boolean;
  context?: boolean;
  parameter?: string;
};

const contextLabels = new Set(["清单引文", "所属状态", "同组前文"]);
const listLabels = new Set([...contextLabels, "状态下的条目", "清单条目", "清单注释", "关联清单", "同项独立条件", "所属清单项", "同组后文"]);

function sourceLinks(row: RecordRow, outline: Outline, t: Translate) {
  const links = new Map<string, Link>();
  const targets = new Set<string>();
  // One jump per target and purpose. A parameter and its enclosing table remain distinct.
  function add(link: Link) {
    const id = link.target?.id;
    if (id === row.id) return;
    if (id) targets.add(id);
    const key = JSON.stringify([id || link.label, !!link.navigationOnly, link.parameter]);
    if (!links.has(key)) links.set(key, link);
  }
  for (const other of outline.related.get(keyFor(row)) || []) {
    if (row.id === other.id) continue;
    const label = row.continuation_side === "before" && other.id === row.continuation_of
      ? t("归属次页", "Next-page primary") : other.continuation_side === "before"
        ? t("前页表尾", "Previous-page ending") : other.continuation_of ? t("续段", "Continuation") : t("主项", "Primary");
    add({ target: other, label });
  }
  for (const ref of row.references || []) {
    const name = term(t, ref.label || ref.kind);
    const label = ref.parameter && !name.includes(ref.parameter) ? name + " · " + ref.parameter : name;
    add({
      label, target: outline.records.get(ref.id), navigationOnly: ref.navigation_only,
      parameter: ref.parameter, context: contextLabels.has(ref.label),
    });
  }
  // Organization alone grants navigation, never additional evidence for classification.
  const item = row.list_item;
  for (const [id, label] of [[item?.parent_id, "父项"], [item?.lead_id, "清单引文"]] as const) {
    if (id && !targets.has(id)) add({ label: term(t, label), target: outline.records.get(id), navigationOnly: true });
  }
  return [...links.values()];
}

export function SourceLinks({ row, outline, jump }: {
  row: RecordRow;
  outline: Outline;
  jump: (target: RecordRow, origin: RecordRow) => void;
}) {
  const { t } = useProgramLanguage();
  const [open, setOpen] = useState(false);
  const panel = useId();
  const links = sourceLinks(row, outline, t);
  const context = !row.table && row.context;
  const grouped = links.length > 2 || !!row.list_item ||
    row.references?.some((ref) => listLabels.has(ref.label) && (ref.navigation_only || !!context));
  if (!links.length) return context ? <small className="pv-context">{context}</small> : null;
  const unresolved = links.filter((link) => !link.target).length;
  const names = [...new Set(links.map((link) => link.label))].join(" · ");
  return (
    <>
      {grouped && (
        <button className="pv-links-toggle" aria-expanded={open} aria-controls={panel} aria-description={names}
          aria-label={t("原文关联 ", "Source links ") + links.length} title={names} onClick={() => setOpen(!open)}>
          <Link2 />{links.length}
          {!!unresolved && <span className="pv-warn">{t("待定位 ", "Unresolved ") + unresolved}</span>}
          <ChevronDown />
        </button>
      )}
      {(!grouped || open) && (
        <div className="pv-links" id={panel}>
          {context && <small className="pv-link-context">{context}</small>}
          {links.map(({ label, target, navigationOnly, context: fromContext }, index) => {
            if (!target) return <small key={index} className="pv-warn">{label} · {t("待定位", "Unresolved")}</small>;
            const showOrigin = fromContext && !navigationOnly && !grouped && target.text;
            const hint = navigationOnly ? t("仅供回查，不作为分析依据", "Navigation only. Excluded from analysis.") + " · " : "";
            return (
              <button key={index} className={navigationOnly ? "pv-backlink" : undefined} onClick={() => jump(target, row)}
                title={hint + target.id + " · " + (target.text || target.row_key || target.label || label)}>
                {showOrigin ? t("承接第 " + target.page + " 页", "From page " + target.page) + " · " + target.text :
                  label + " · " + pageText(t, target.page)}
                {grouped && target.list_item?.marker && " · " + target.list_item.marker}
                {navigationOnly && t(" · 仅供回查", " · Reference only")} <ArrowUpRight />
              </button>
            );
          })}
        </div>
      )}
    </>
  );
}
