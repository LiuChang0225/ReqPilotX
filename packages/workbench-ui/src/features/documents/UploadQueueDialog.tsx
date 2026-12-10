import { useUiCopy } from "../../shared/i18n/locale";
import { Dialog } from "../../shared/ui/Dialog";
import { FileName } from "../../shared/ui/FileName";
import { Icon } from "../../shared/ui/Icon";
import { formatBytes, cx } from "../../shared/lib/format";
import type { UploadQueueItem } from "./uploadQueue";

const statusCopy = {
  queued: "等待上传",
  uploading: "正在上传",
  verifying: "服务端校验中",
  succeeded: "已保存",
  failed: "上传失败",
  cancelled: "已取消",
} as const;

export function UploadQueueDialog({
  open,
  items,
  currentProjectId,
  onClose,
  onCancel,
  onRetry,
  onRemove,
  onClearFinished,
}: {
  open: boolean;
  items: UploadQueueItem[];
  currentProjectId: string;
  onClose: () => void;
  onCancel: (id: string) => void;
  onRetry: (id: string) => void;
  onRemove: (id: string) => void;
  onClearFinished: () => void;
}) {
  const ui = useUiCopy();
  const active = items.filter((item) =>
    ["queued", "uploading", "verifying"].includes(item.status),
  ).length;
  const completed = items.filter((item) => item.status === "succeeded").length;

  return (
    <Dialog
      open={open}
      title={ui("文件上传")}
      className="upload-queue-dialog"
      onClose={onClose}
    >
      <header>
        <div>
          <h2>{ui("本批次 ")}{items.length}{ui(" 份文件")}</h2>
          <p>
            {active
              ? ui("正在处理 {0} 份；单项失败不会中断其余文件。", [active])
              : ui("已保存 {0} 份，可关闭窗口继续工作。", [completed])}
          </p>
        </div>
        <button
          className="icon-button"
          type="button"
          aria-label={ui("关闭上传窗口")}
          onClick={onClose}
        >
          <Icon name="close" />
        </button>
      </header>

      <div className="upload-queue-list" aria-live="polite">
        {items.map((item) => (
          <article
            key={item.id}
            className={cx("upload-queue-row", `is-${item.status}`)}
          >
            <span className="file-tile">
              {item.kind === "sor" ? "SOR" : "KB"}
            </span>
            <div className="upload-file-copy">
              <FileName value={item.file.name} />
              <small>
                {item.projectId !== currentProjectId && ui("其他项目 · ")}
                {formatBytes(item.file.size)} · {statusCopy[item.status]}
              </small>
              {["uploading", "verifying"].includes(item.status) && (
                <div
                  className={cx(
                    "upload-progress",
                    item.status === "verifying" && "is-indeterminate",
                  )}
                  role="progressbar"
                  aria-label={ui("{0} 上传进度", [item.file.name])}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={
                    item.status === "uploading" ? item.progress : undefined
                  }
                >
                  <span style={{ width: `${item.progress}%` }} />
                </div>
              )}
              {item.error && <em>{item.error}</em>}
            </div>
            <div className="upload-row-actions">
              {["queued", "uploading"].includes(item.status) && (
                <button
                  className="text-button"
                  type="button"
                  onClick={() => onCancel(item.id)}
                >
                  {ui("取消")}
                </button>
              )}
              {item.status === "verifying" && (
                <span className="upload-locked-state">{ui("已传输")}</span>
              )}
              {["failed", "cancelled"].includes(item.status) && (
                <button
                  className="text-button"
                  type="button"
                  onClick={() => onRetry(item.id)}
                >
                  {ui("重试")}
                </button>
              )}
              {["failed", "cancelled", "succeeded"].includes(item.status) && (
                <button
                  className="icon-button"
                  type="button"
                  aria-label={ui("移除 {0}", [item.file.name])}
                  onClick={() => onRemove(item.id)}
                >
                  <Icon name="close" size={15} />
                </button>
              )}
            </div>
          </article>
        ))}
      </div>

      <footer>
        <span>{ui("保存后可从项目台账打开文件。")}</span>
        <div>
          <button
            className="button ghost"
            type="button"
            onClick={onClearFinished}
          >
            {ui("清理已完成")}
          </button>
          <button className="button primary" type="button" onClick={onClose}>
            {active ? ui("在后台继续") : ui("完成")}
          </button>
        </div>
      </footer>
    </Dialog>
  );
}
