import { useContext, useRef, useState } from "react";
import { X } from "lucide-react";
import { usePreferences } from "../../app/preferences";
import { LanguageSwitch } from "../../shared/i18n/locale";
import { Icon } from "../../shared/ui/Icon";
import { PaperPreferences } from "./ProgramPaper";
import { useProgramLanguage } from "./language";

const key = "reqpilotx-v3-display";
type Display = { outlines: boolean; follow: boolean; syncPages: boolean };
export function usePaperPreferences() {
  const [options, setOptions] = useState<Display>(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(key) || "{}");
      return { outlines: stored.outlines !== false, follow: stored.follow !== false, syncPages: stored.syncPages !== false };
    } catch {
      return { outlines: true, follow: true, syncPages: true };
    }
  });
  return {
    options,
    change: (next: Display) => {
      setOptions(next);
      try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* Session only. */ }
    },
  };
}

export function ProgramControls({ refresh, configure, change }: {
  refresh?: () => Promise<void>; configure?: () => void; change: (next: Display) => void;
}) {
  const { t } = useProgramLanguage();
  const { theme, toggleTheme } = usePreferences();
  const display = useContext(PaperPreferences);
  const settings = useRef<HTMLDialogElement>(null);
  const help = useRef<HTMLDialogElement>(null);
  const [syncing, setSyncing] = useState(false);
  const config = t("工作台设置", "Workspace settings");
  const guide = t("产品说明", "Workspace guide");
  const close = t("关闭", "Close");
  const appearance = t("切换主题", "Toggle theme");
  const sync = t("同步最新状态，保留当前拆解", "Refresh status without re-extracting");
  return (
    <div className="pv-controls">
      <LanguageSwitch />
      {refresh && <button aria-label={sync} title={sync} disabled={syncing} onClick={async () => {
        setSyncing(true);
        try { await refresh(); } finally { setSyncing(false); }
      }}>
        <Icon name="refresh" className={syncing ? "pv-spin" : ""} />
        <span>{syncing ? t("同步中", "Refreshing") : t("同步", "Refresh")}</span>
      </button>}
      <button aria-label={config} title={config} onClick={() => settings.current?.showModal()}><Icon name="settings" /></button>
      <button aria-label={appearance} title={appearance} onClick={toggleTheme}><Icon name={theme === "light" ? "moon" : "sun"} /></button>
      <button aria-label={guide} title={guide} onClick={() => help.current?.showModal()}><Icon name="home" /></button>
      <dialog ref={settings} className="pv-modal" aria-label={config}>
        <div className="pv-heading">
          <h2>{config}</h2>
          <button aria-label={close} onClick={() => settings.current?.close()}><X /></button>
        </div>
        <label className="pv-switch">
          <input type="checkbox" checked={display.outlines} onChange={(e) => change({ ...display, outlines: e.target.checked })}/>
          {t("用虚线标出未选中的 PDF 条目", "Show dashed outlines for unselected items")}
        </label>
        <label className="pv-switch">
          <input type="checkbox" checked={display.follow} onChange={(e) => change({ ...display, follow: e.target.checked })}/>
          {t("放大后自动滚动到选中位置", "Scroll to the selected item when zoomed")}
        </label>
        <label className="pv-switch">
          <input type="checkbox" checked={display.syncPages} onChange={(e) => change({ ...display, syncPages: e.target.checked })}/>
          {t("滚动原文条目跨页时同步 PDF", "Follow page changes while scrolling source items")}
        </label>
        {configure ? <button onClick={() => { settings.current?.close(); configure(); }}>
          {t("模型设置", "Model settings")}
        </button> : <p>{t("当前是本机只读快照。上传、调用模型和保存复核请打开本地工作台。", "Read-only snapshot. Use the local workspace to upload, run models and save reviews.")}</p>}
      </dialog>
      <dialog ref={help} className="pv-modal" aria-label={guide}>
        <div className="pv-heading">
          <h2>{guide}</h2>
          <button aria-label={close} onClick={() => help.current?.close()}><X /></button>
        </div>
        <p><strong>{t("文档结构", "Document structure")}</strong>　{t("选择章节可对照标题、正文、图表和子节。选中单条后可复核，按「返回」恢复整节。", "Select a section to compare its heading, text, visuals and subsections. Pick one item to review, then go back to the section.")}</p>
        <p><strong>{t("原文条目", "Source items")}</strong>　{t("点击 PDF 虚线框可定位条目。缩进显示列表层级，展开右侧关联数量可查看引文和上级条目。", "Select a PDF outline to locate its item. Indentation reflects list levels. Expand a link count to see related items and parents.")}</p>
        <p><strong>{t("需求清单", "Requirements")}</strong>　{t("分类后列出判定为需求的主项，保留原文与条件的关联。", "After classification, review requirement items with their source and conditions.")}</p>
        <p><strong>{t("需求分析", "Requirements analysis")}</strong>　{t("对照知识库检查证据、结论与待澄清项。矩阵导出使用当前查看的版本。", "Check evidence, conclusions and open questions. Export uses the selected version.")}</p>
        <p><strong>{t("键盘操作", "Keyboard")}</strong>　{t("在结构树中用 ↑ ↓ 移动，← → 收展，Shift + ← → 收展整个分支，Home / End 到首尾，Enter 阅读。", "In the tree use ↑ ↓ to move, ← → to collapse or expand, Shift + ← → for a branch, Home / End for first and last, and Enter to read.")}</p>
      </dialog>
    </div>
  );
}
