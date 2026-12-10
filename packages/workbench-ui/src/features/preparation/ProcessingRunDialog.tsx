import { useUiCopy } from "../../shared/i18n/locale";
import type {
  DocumentProcessingProfile,
  ProjectProcessingProfile,
  RunProfileOverride,
  RuntimeCapability,
} from "../../shared/api/contracts";
import { profileGate } from "../../shared/runtime/processingCapabilities";
import { Dialog } from "../../shared/ui/Dialog";
import { InlineNotice, StatusBadge } from "../../shared/ui/Feedback";
import { Icon } from "../../shared/ui/Icon";

interface ProcessingRunDialogProps {
  open: boolean;
  profile: ProjectProcessingProfile | null;
  capabilities: RuntimeCapability[];
  busy: boolean;
  onClose: () => void;
  onStart: (override: RunProfileOverride) => void;
}

const AUTOMATIC_DOCUMENT_PROFILE: DocumentProcessingProfile = {
  primary_parser: "pymupdf",
  enhancement_chain: [],
  complex_vision: null,
  auto_escalation: true,
};

export function ProcessingRunDialog({
  open,
  profile,
  capabilities,
  busy,
  onClose,
  onStart,
}: ProcessingRunDialogProps) {
  const ui = useUiCopy();
  const llmProvider = profile?.llm_provider === "azure_openai" || profile?.llm_provider === "aliyun"
    ? profile.llm_provider : "none";
  const gate = profileGate(AUTOMATIC_DOCUMENT_PROFILE, llmProvider, capabilities);

  const start = () => {
    onStart({
      schema_version: "run-profile-override/v1",
      document: AUTOMATIC_DOCUMENT_PROFILE,
      llm_provider: llmProvider,
      force_visual_pages: [],
    });
  };

  return (
    <Dialog
      open={open}
      title={ui("开始自动解析")}
      onClose={onClose}
      className="processing-run-dialog"
    >
      <header className="modal-header">
        <div>
          <p className="section-label">{ui("本次运行")}</p>
          <h2>{ui("文档自动解析")}</h2>
          <p>
            {ui("ReqPilotX 捕获原文，再按当前项目设置运行解析。")}
          </p>
        </div>
        <button
          className="icon-button"
          type="button"
          aria-label={ui("关闭自动解析")}
          onClick={onClose}
        >
          <Icon name="close" />
        </button>
      </header>

      <div className="processing-run-grid">
        <section className="run-plan-summary" aria-label={ui("自动解析步骤")}>
          <header>
            <strong>{ui("确定性来源捕获")}</strong>
            <StatusBadge tone="success">{ui("自动")}</StatusBadge>
          </header>
          <p>{ui("保留 PDF、DOCX、XLSX 的原文、顺序、页码、表格和坐标，生成不可变 SourceIR。")}</p>
        </section>
        <section className="run-plan-summary">
          <header>
            <strong>{ui("宿主校验与人工 Apply")}</strong>
            <StatusBadge tone="neutral">{ui("受控")}</StatusBadge>
          </header>
          <p>{ui("来源绑定、结构合法性和 Diff 由 ReqPilotX 校验，只有人工确认后才 Apply。")}</p>
        </section>
      </div>

      {!profile ? (
        <InlineNotice title={ui("项目状态尚未加载")} tone="warning">
          {ui("刷新项目后再启动文档整理。")}
        </InlineNotice>
      ) : null}
      {profile && !gate.ready ? (
        <InlineNotice title={ui("确定性捕获当前不可用")} tone="warning">
          {gate.message}
        </InlineNotice>
      ) : null}

      <footer className="modal-actions">
        <button className="button ghost" type="button" onClick={onClose}>
          {ui("取消")}
        </button>
        <button
          className="button primary"
          type="button"
          disabled={busy || !profile || !gate.ready}
          onClick={start}
        >
          <Icon name="play" />
          {ui("开始自动解析")}
        </button>
      </footer>
    </Dialog>
  );
}
