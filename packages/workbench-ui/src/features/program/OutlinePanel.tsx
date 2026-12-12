import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, FileText, Image, ListTree, Table2 } from "lucide-react";
import { gridKey, range, type Outline, type Section } from "./outline";
import type { Delivery, RecordRow } from "./program";

type PanelProps = {
  outline: Outline;
  data: Delivery;
  selected?: RecordRow;
  scope?: Section;
  onSection: (node?: Section) => void;
  jump: (r: RecordRow) => void;
  goToPage: (page: number) => void;
};

export function OutlinePanel({ outline, data, selected, scope, onSection, jump, goToPage }: PanelProps) {
  const [visual, setVisual] = useState(false);
  const [closed, setClosed] = useState<Set<string>>(() => new Set());
  const tree = useRef<HTMLDivElement>(null);
  const current = selected ? outline.owner.get(selected.id) : scope;
  const entries = [...outline.figures.values()];
  useEffect(() => {
    if (!current) return;
    setClosed((old) => {
      if (!current.ancestors.some((id) => old.has(id))) return old;
      return new Set([...old].filter((id) => !current.ancestors.includes(id)));
    });
  }, [current]);
  useEffect(() => {
    const active = tree.current?.querySelector('[aria-current="true"]');
    active?.scrollIntoView?.({ block: "nearest" });
  }, [selected, visual, current, closed]);
  function branch(node: Section, depth: number) {
    const open = !closed.has(node.id);
    return (
      <li key={node.id}>
        <div className={"pv-node" + (current === node ? " pv-current" : "")}
          style={{ paddingLeft: Math.min(48, depth * 13) + 3 }}>
          {node.children.length ? (
            <button className="pv-twisty" aria-label={(open ? "收起 " : "展开 ") + node.title}
              aria-expanded={open} onClick={() => setClosed((old) => {
                const next = new Set(old);
                if (open) next.add(node.id);
                else next.delete(node.id);
                return next;
              })}>
              {open ? <ChevronDown /> : <ChevronRight />}
            </button>
          ) : <span className="pv-node-mark" />}
          <button aria-current={node === current} onClick={() => onSection(node)}
            title={node.title + " · 第 " + range(node.from, node.to) + " 页"}>
            <span>{node.title}</span><small>{range(node.from, node.to)}</small>
          </button>
        </div>
        {open && node.children.length > 0 && <ul>{node.children.map((child) => branch(child, depth + 1))}</ul>}
      </li>
    );
  }
  return (
    <aside className="pv-outline" aria-label="原文导航">
      <div className="pv-outline-mode">
        <button aria-pressed={!visual} onClick={() => setVisual(false)}><ListTree />章节</button>
        <button aria-pressed={visual} onClick={() => setVisual(true)}><Table2 />图表 {entries.length}</button>
      </div>
      <div className="pv-tree" ref={tree}>
        {!visual ? (
          <>
            <button className="pv-whole" onClick={() => onSection()} aria-pressed={!scope}>
              <FileText />全文<small>页码</small>
            </button>
            <ul>{outline.roots.map((node) => branch(node, 0))}</ul>
            {data.excluded?.map(([page, why]) => (
              <button key={page} className="pv-whole" onClick={() => goToPage(page)}>
                {why}<small>{page}</small>
              </button>
            ))}
          </>
        ) : (
          <>
            {entries.map((v) => {
              const active = selected && gridKey(selected) === v.id;
              const first = v.parts[0];
              return (
                <div key={v.id} className={"pv-visual" + (active ? " pv-current" : "")}>
                  <button title={v.title} aria-current={!!active} onClick={() => jump(first)}>
                    {v.kind === "表" ? <Table2 /> : <Image />}
                    <span>{v.title}</span><small>{range(first.page, v.parts.at(-1)!.page)}</small>
                  </button>
                  {v.parts.length > 1 && (
                    <div className="pv-parts">
                      {v.parts.map((part) => (
                        <button key={part.id} aria-pressed={selected?.table === part.table}
                          onClick={() => jump(part)}>第 {part.page} 页</button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
            {!entries.length && <p>未识别到独立的图或表。</p>}
          </>
        )}
      </div>
    </aside>
  );
}

export function Structure({ data, outline, selected, onSection, jump, goToPage }: PanelProps) {
  const current = selected && outline.owner.get(selected.id);
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    list.current?.querySelector('[aria-current="true"]')?.scrollIntoView?.({ block: "nearest" });
  }, [current]);
  return (
    <section className="pv-structure" aria-label="文档结构概览">
      <div className="pv-structure-heading">
        <b>文档结构</b>
        <span>原文记录</span><span>页码</span>
      </div>
      <div className="pv-structure-list" ref={list}>
        {outline.sections.map((s) => (
          <div key={s.id} aria-current={s === current}>
            <button className="pv-section-row" onClick={() => onSection(s)}>
              <span style={{ marginLeft: Math.min(50, s.ancestors.length * 16) }}>
                {s.title}
              </span>
              <small>{s.end - s.start + 1}</small>
              <small>{range(s.from, s.to)}</small>
            </button>
            {s === current && (
              <button className="pv-to-source" onClick={() => jump(selected || data.items[s.start])}>
                阅读本节原文 <ChevronRight />
              </button>
            )}
          </div>
        ))}
        {data.excluded?.map(([page, why]) => (
          <button key={page} className="pv-section-row" onClick={() => goToPage(page)}>
            <span>{why}</span><small>—</small><small>{page}</small>
          </button>
        ))}
      </div>
    </section>
  );
}
