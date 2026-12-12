import { createContext, useContext, useLayoutEffect, useMemo, useRef, useState } from "react";
import { LoaderCircle, RefreshCw } from "lucide-react";
import { useProgramLanguage } from "./language";
import type { RecordRow, Regions } from "./program";

export const PaperPreferences = createContext({ outlines: true, follow: true, syncPages: true });

type Props = {
  src: string;
  page: number;
  zoom: number;
  id?: string;
  sectionIds?: ReadonlySet<string>;
  items: RecordRow[];
  regions?: Regions;
  onSelect: (id: string) => void;
};

/** Each box is relative to the rendered PDF crop, including its rotation.
 * Keep image and overlay in the same sized sheet, even with letterboxing. */
export function ProgramPaper({ src, page, zoom, id, sectionIds, items, regions, onSelect }: Props) {
  const { t } = useProgramLanguage();
  const { outlines, follow } = useContext(PaperPreferences);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [ratio, setRatio] = useState(1);
  const [hover, setHover] = useState("");
  const sheet = useRef<HTMLDivElement>(null);
  const boxes = useMemo(() => regions ? items.filter((item) => item.page === page)
    .flatMap((item) => (regions[item.id] || []).map(([x, y, w, h], part) => ({ item, x, y, w, h, part })))
    .sort((a, b) => b.w * b.h - a.w * a.h) : [], [page, items, regions]);
  useLayoutEffect(() => {
    if (follow && id && zoom && state === "ready") {
      sheet.current?.querySelector('[data-anchor="true"][data-first]')?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    }
  }, [id, zoom, follow, state]);
  return (
    <div className="pv-paper">
      {state === "loading" && <span role="status"><LoaderCircle className="pv-spin" />{t("正在加载原页", "Loading page")}</span>}
      {state === "error" ? (
        <div className="pv-center">
          <p>{t("原页预览暂不可用，可打开 PDF 原文核对。", "Preview unavailable. Open the PDF to check the original.")}</p>
          <button onClick={() => setState("loading")}><RefreshCw />{t("重试", "Retry")}</button>
        </div>
      ) : (
        <div className="pv-page-frame">
          <div className="pv-sheet" ref={sheet} data-outlines={outlines}
            style={{ width: zoom ? (regions ? zoom + "%" : "100%") : "min(100%, " + 100 * ratio + "cqh)" }}>
            <img
              className={zoom === 0 ? "pv-fit" : ""}
              style={{ width: regions ? "100%" : zoom ? zoom + "%" : "100%", visibility: state === "ready" ? "visible" : "hidden" }}
              src={src} alt={t("PDF 第 " + page + " 页", "PDF page " + page)}
              onLoad={({ currentTarget: img }) => {
                if (img.naturalHeight) setRatio(img.naturalWidth / img.naturalHeight);
                setState("ready");
              }}
              onError={() => setState("error")}
            />
            {state === "ready" && boxes.map(({ item, x, y, w, h, part }) => (
              <button key={item.id + "-" + part} type="button" className="pv-hit"
                style={{ left: x + "%", top: y + "%", width: w + "%", height: h + "%" }}
                data-first={part === 0 || undefined} data-source-id={item.id}
                data-in-section={sectionIds?.has(item.id) || undefined} data-anchor={item.id === id}
                data-hover={item.id === hover} aria-pressed={!sectionIds && item.id === id}
                tabIndex={part ? -1 : 0} title={item.id + " · " + (item.text || item.kind).slice(0, 100)}
                aria-label={t("定位 ", "Locate ") + item.id + (part ? " · " + (part + 1) : "")}
                onPointerEnter={() => setHover(item.id)} onPointerLeave={() => setHover("")}
                onClick={() => onSelect(item.id)}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
