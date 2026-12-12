import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import {
  ChevronDown, ChevronRight, ChevronsDownUp, ChevronsUpDown, FileText, Image, ListTree, LocateFixed, Table2,
} from "lucide-react";
import { gridKey, range, type Outline, type Section } from "./outline";
import type { Delivery, RecordRow } from "./program";
import { useProgramLanguage } from "./language";
import { pageText, sectionTitle, visualTitle } from "./programLabels";

type PanelProps = {
  outline: Outline;
  data: Delivery;
  selected?: RecordRow;
  scope?: Section;
  onSection: (node?: Section, action?: "preview" | "read") => void;
  jump: (r: RecordRow) => void;
  preview: (r: RecordRow) => void;
  goToPage: (page: number) => void;
};

export function OutlinePanel({ outline, data, selected, scope, onSection, jump, preview, goToPage }: PanelProps) {
  const { t } = useProgramLanguage();
  const [visual, setVisual] = useState(false);
  const [closed, setClosed] = useState<Set<string>>(() => new Set());
  const tree = useRef<HTMLDivElement>(null);
  const current = (selected && outline.owner.get(selected.id)) || scope;
  const visible = useMemo(() => outline.sections.filter(
    (s) => !s.ancestors.some((id) => closed.has(id)),
  ), [outline, closed]);
  const activeId = current?.ancestors.find((id) => closed.has(id)) || current?.id;
  const entries = [...outline.figures.values()];
  const canCollapse = visible.some((s) => s.children.length && !closed.has(s.id));
  const shortcut = t("↑↓ 切换　←→ 收展　Enter 阅读", "↑↓ Move　←→ Fold　Enter Read");
  const help = t("Home / End 到首尾，Shift + ← / → 收展整支", "Home / End for first or last, Shift + ← / → to fold or expand a branch");
  useEffect(() => {
    if (selected && !outline.figures.has(gridKey(selected))) setVisual(false);
    if (!current) return;
    setClosed((old) => {
      if (!current.ancestors.some((id) => old.has(id))) return old;
      return new Set([...old].filter((id) => !current.ancestors.includes(id)));
    });
  }, [selected, current, outline]);
  useEffect(() => {
    tree.current?.querySelector('[aria-current="true"]')?.scrollIntoView?.({ block: "nearest" });
  }, [selected, visual, current, closed]);

  function expand(node: Section, open: boolean, recursive = false) {
    setClosed((old) => {
      const next = new Set(old);
      const branch = recursive ? outline.sections.filter((s) => s === node || s.ancestors.includes(node.id)) : [node];
      for (const s of branch) {
        if (open) next.delete(s.id);
        else if (s.children.length) next.add(s.id);
      }
      return next;
    });
  }

  function keyDown(e: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.nativeEvent.isComposing ||
        !["Home", "End", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter", " "].includes(e.key)) return;
    e.preventDefault();
    const node = visible[index];
    const open = !closed.has(node.id);
    if (e.key === "Enter" || e.key === " ") {
      onSection(node, e.key === "Enter" ? "read" : "preview");
      return;
    }
    if (e.shiftKey && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
      expand(node, e.key === "ArrowRight", true);
      return;
    }
    let next = index;
    if (e.key === "ArrowRight") {
      if (!node.children.length) return;
      if (!open) return expand(node, true);
      next++;
    } else if (e.key === "ArrowLeft") {
      if (open && node.children.length) return expand(node, false);
      next = visible.findIndex((s) => s.id === node.ancestors.at(-1));
    } else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = visible.length - 1;
    else next += e.key === "ArrowDown" ? 1 : -1;
    if (!visible[next]) return;
    tree.current?.querySelectorAll<HTMLButtonElement>('[role="treeitem"]')[next]?.focus();
    onSection(visible[next], "preview");
  }

  function visualKeyDown(e: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.nativeEvent.isComposing ||
        !["Home", "End", "ArrowUp", "ArrowDown"].includes(e.key)) return;
    e.preventDefault();
    const next = e.key === "Home" ? 0 : e.key === "End" ? entries.length - 1 :
      index + (e.key === "ArrowDown" ? 1 : -1);
    if (!entries[next]) return;
    tree.current?.querySelectorAll<HTMLButtonElement>(".pv-visual > button")[next]?.focus();
    preview(entries[next].parts[0]);
  }

  function enterOutline(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key !== "ArrowDown" || e.altKey || e.ctrlKey || e.metaKey || e.nativeEvent.isComposing) return;
    e.preventDefault();
    const active = tree.current?.querySelector<HTMLButtonElement>('[aria-current="true"]');
    (active || tree.current?.querySelector<HTMLButtonElement>('[role="treeitem"], .pv-visual > button'))?.focus();
  }

  function locate() {
    if (!current) return;
    setClosed((old) => new Set([...old].filter((id) => !current.ancestors.includes(id))));
    requestAnimationFrame(() => {
      const el = tree.current?.querySelector<HTMLButtonElement>('[aria-current="true"]');
      el?.focus();
      el?.scrollIntoView?.({ block: "nearest" });
    });
  }

  return (
    <aside className="pv-outline" aria-label={t("文档结构", "Document structure")}>
      <div className="pv-outline-mode" onKeyDown={enterOutline}>
        <button aria-pressed={!visual} onClick={() => setVisual(false)}><ListTree />{t("章节", "Sections")}</button>
        <button aria-pressed={visual} onClick={() => setVisual(true)}><Table2 />{t("图表", "Visuals")} {entries.length}</button>
      </div>
      {!visual && (
        <div className="pv-tree-tools">
          <button className="pv-whole" onClick={() => onSection()} aria-pressed={!scope}>
            <FileText />{t("全文", "All")}
          </button>
          <button aria-label={canCollapse ? t("全部收起", "Collapse all") : t("全部展开", "Expand all")}
            title={canCollapse ? t("全部收起", "Collapse all") : t("全部展开", "Expand all")}
            disabled={!outline.sections.some((s) => s.children.length)}
            onClick={() => setClosed(new Set(canCollapse ? outline.sections.filter((s) => s.children.length).map((s) => s.id) : []))}>
            {canCollapse ? <ChevronsDownUp /> : <ChevronsUpDown />}
          </button>
          <button aria-label={t("定位当前条目", "Locate current item")} title={t("定位当前条目", "Locate current item")}
            disabled={!current} onClick={locate}><LocateFixed /></button>
          <small>{t("页码", "Page")}</small>
        </div>
      )}
      <div className="pv-tree" ref={tree}>
        {!visual ? (
          <>
            <div role="tree" aria-label={t("章节目录", "Section tree")} aria-description={shortcut + " · " + help}>
              {visible.map((node, i) => {
                const open = !closed.has(node.id);
                const level = node.ancestors.length;
                const title = sectionTitle(t, node);
                const pages = range(node.from, node.to);
                const count = node.end - node.start + 1;
                const branch = node.children.length > 0;
                const active = activeId === node.id;
                return (
                  <div key={node.id} className={"pv-node" + (active ? " pv-current" : "")}
                    role="none" style={{ paddingLeft: Math.min(48, level * 13) + 3 }}>
                    {branch ? (
                      <button className="pv-twisty" aria-label={(open ? t("收起 ", "Collapse ") : t("展开 ", "Expand ")) + title}
                        tabIndex={-1} aria-expanded={open} onClick={(e) => {
                          e.currentTarget.parentElement?.querySelector<HTMLButtonElement>('[role="treeitem"]')?.focus();
                          expand(node, !open);
                        }}>
                        {open ? <ChevronDown /> : <ChevronRight />}
                      </button>
                    ) : <span className="pv-node-mark" />}
                    <button role="treeitem" aria-level={level + 1} aria-expanded={branch ? open : undefined}
                      aria-label={title} aria-current={active} aria-selected={active} tabIndex={active || (!activeId && !i) ? 0 : -1}
                      title={title + " · " + pageText(t, pages) + " · " + count + t(" 条原文", " source items")}
                      onClick={(e) => { e.currentTarget.focus(); onSection(node); }} onKeyDown={(event) => keyDown(event, i)}>
                      <span>{title}</span><small>{pages}</small>
                    </button>
                  </div>
                );
              })}
            </div>
            {data.excluded?.map(([page, why]) => (
              <button key={page} className="pv-whole" onClick={() => goToPage(page)}>
                {why}<small>{page}</small>
              </button>
            ))}
          </>
        ) : (
          <>
            {entries.map((v, index) => {
              const active = selected && gridKey(selected) === v.id;
              const first = v.parts[0];
              const title = visualTitle(t, v);
              return (
                <div key={v.id} className={"pv-visual" + (active ? " pv-current" : "")}>
                  <button title={title} aria-current={!!active} onClick={() => jump(first)} onKeyDown={(e) => visualKeyDown(e, index)}>
                    {v.kind === "表" ? <Table2 /> : <Image />}
                    <span>{title}</span><small>{range(first.page, v.parts.at(-1)!.page)}</small>
                  </button>
                  {v.parts.length > 1 && (
                    <div className="pv-parts">
                      {v.parts.map((part) => (
                        <button key={part.id} aria-pressed={selected?.table === part.table}
                          onClick={() => jump(part)}>{pageText(t, part.page)}</button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
            {!entries.length && <p>{t("未识别到独立的图或表。", "No separate figures or tables found.")}</p>}
          </>
        )}
      </div>
      {!visual && <small className="pv-tree-keys" title={help}>{shortcut}</small>}
    </aside>
  );
}
