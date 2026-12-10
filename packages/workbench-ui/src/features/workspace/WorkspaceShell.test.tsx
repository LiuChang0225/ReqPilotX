import userEvent from "@testing-library/user-event";
import { readExtractionCheckpoint, readViewedWork, rememberExtractionCheckpoint, rememberViewedWork } from "./documentWorkSelection";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ProjectProcessingProfile } from "../../shared/api/contracts";
import {
  WorkspaceProvider,
  type WorkspaceContextValue,
} from "./WorkspaceContext";
import { UiLocaleProvider } from "../../shared/i18n/locale";
import { WorkspaceShell } from "./WorkspaceShell";

vi.mock("../../app/preferences", () => ({
  usePreferences: () => ({
    theme: "light",
    toggleTheme: vi.fn(),
    t: (key: string) => key,
  }),
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.lang = "zh-CN";
});

function profile(): ProjectProcessingProfile {
  return {
    schema_version: "project-processing-profile/v1",
    project_id: "project-1",
    document: {
      primary_parser: "pymupdf",
      enhancement_chain: [],
      complex_vision: null,
      auto_escalation: true,
    },
    llm_provider: "none",
    knowledge_backend: "none",
    revision: 1,
    canonical_sha256: "a".repeat(64),
  };
}

function workspaceValue(): WorkspaceContextValue {
  const noop = async () => {};
  return {
    route: {
      task: "projects",
      mode: "organize",
      projectId: "project-1",
      documentId: "document-1",
      requirementSetId: "",
    },
    updateRoute: vi.fn(),
    projects: [],
    documents: [],
    knowledge: [],
    workspace: null,
    requirementSets: null,
    extraction: null,
    structure: null,
    structureOptimization: null,
    aiStatus: null,
    exports: [],
    readiness: {
      ready: true,
      runtime_ready: true,
      status: "READY",
      checks: [],
    },
    aiSetup: null,
    runtimeCapabilities: [],
    processingProfile: profile(),
    loading: false,
    refreshing: false,
    error: null,
    notice: "",
    busyAction: "",
    selectedProject: {
      id: "project-1",
      name: "正式项目",
      customer_name: "客户 A",
    },
    selectedDocument: null,
    refreshAll: noop,
    refreshProject: noop,
    refreshDocument: noop,
    refreshExtraction: noop,
    refreshStructure: noop,
    refreshStructureOptimization: noop,
    refreshAi: noop,
    refreshExports: noop,
    runAction: async (_label, action) => action(),
    setNotice: vi.fn(),
  };
}

function renderShell() {
  render(
    <WorkspaceProvider value={workspaceValue()}>
      <WorkspaceShell>
        <p>内容</p>
      </WorkspaceShell>
    </WorkspaceProvider>,
  );
}

describe("WorkspaceShell navigation and capability truth", () => {
  it("exposes the active primary destination to assistive technology", () => {
    renderShell();

    expect(screen.getByRole("button", { name: "项目管理" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(
      screen.getByRole("button", { name: "需求提取" }),
    ).not.toHaveAttribute("aria-current");
    expect(
      screen.getByRole("button", { name: "AI 辅助阅读" }),
    ).not.toHaveAttribute("aria-current");
  });

  it("uses the selected project knowledge gate instead of global readiness", () => {
    renderShell();

    expect(screen.getByText("语义检索未启用")).toBeInTheDocument();
    expect(screen.queryByText("增强能力已连接")).not.toBeInTheDocument();
  });
});

describe("document task return navigation", () => {
  const sessionId = "plugin-" + "a".repeat(32);
  const revisionId = "b".repeat(64);
  const source = "c".repeat(64);
  const plugin = { producer: "EXTERNAL_PLUGIN" as const, sessionId, revisionId };
  const native = { producer: "NATIVE" as const };
  const scoped = () => ({ ...workspaceValue(), selectedDocument: { id: "document-1", project_id: "project-1", file_name: "source.pdf", source_sha256: source } });
  const show = (value: WorkspaceContextValue) => render(<WorkspaceProvider value={value}><WorkspaceShell><p>内容</p></WorkspaceShell></WorkspaceProvider>);

  it("returns from analysis to the pinned plugin ledger checkpoint", async () => {
    const value = scoped();
    rememberExtractionCheckpoint("project-1", "document-1", source, plugin, "list");
    value.route = { ...value.route, task: "analysis", pluginSessionId: sessionId, resultRevision: revisionId };
    show(value);
    await userEvent.click(screen.getByRole("button", { name: "需求提取" }));
    expect(value.updateRoute).toHaveBeenCalledWith({ task: "extraction", mode: "organize", checkpoint: "list" });
  });

  it("restores the producer and viewed version after returning through projects", async () => {
    const value = scoped();
    rememberViewedWork("project-1", "document-1", source, plugin);
    rememberExtractionCheckpoint("project-1", "document-1", source, plugin, "list");
    show(value);
    await userEvent.click(screen.getByRole("button", { name: "需求提取" }));
    expect(value.updateRoute).toHaveBeenCalledWith({ task: "extraction", mode: "organize", checkpoint: "list", pluginSessionId: sessionId, resultRevision: revisionId });
  });

  it("never replaces an explicit native task with a stale plugin preference", async () => {
    const value = scoped();
    value.route = { ...value.route, task: "analysis" };
    rememberViewedWork("project-1", "document-1", source, plugin);
    rememberExtractionCheckpoint("project-1", "document-1", source, native, "list");
    show(value);
    await userEvent.click(screen.getByRole("button", { name: "需求提取" }));
    expect(value.updateRoute).toHaveBeenCalledWith({ task: "extraction", mode: "organize", checkpoint: "list" });
    expect(readViewedWork("project-1", "document-1", source)).toEqual(native);
  });

  it("does not borrow a ledger checkpoint from another external version", async () => {
    const value = scoped();
    value.route = { ...value.route, task: "export", pluginSessionId: sessionId, resultRevision: "d".repeat(64) };
    rememberExtractionCheckpoint("project-1", "document-1", source, plugin, "list");
    show(value);
    await userEvent.click(screen.getByRole("button", { name: "需求提取" }));
    expect(value.updateRoute).toHaveBeenCalledWith({ task: "extraction", mode: "organize" });
  });

  it("remembers the current stage before leaving extraction and ignores reselecting the active task", async () => {
    const value = scoped();
    value.route = { ...value.route, task: "extraction", checkpoint: "list", pluginSessionId: sessionId, resultRevision: revisionId };
    show(value);
    expect(readExtractionCheckpoint("project-1", "document-1", source, plugin)).toBe("list");
    await userEvent.click(screen.getByRole("button", { name: "需求提取" }));
    expect(value.updateRoute).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "AI 辅助阅读" }));
    expect(value.updateRoute).toHaveBeenCalledWith({ task: "reading" });
  });

  it("does not recover plugin choices from a replaced source document", async () => {
    const value = scoped();
    value.selectedDocument = { ...value.selectedDocument!, source_sha256: "d".repeat(64) };
    rememberViewedWork("project-1", "document-1", source, plugin);
    show(value);
    await userEvent.click(screen.getByRole("button", { name: "需求提取" }));
    expect(value.updateRoute).toHaveBeenCalledWith({ task: "extraction", mode: "organize" });
  });
});

describe("workbench language", () => {
  it("switches without losing the current project or work, and remembers the selection", async () => {
    const user = userEvent.setup();
    const workspace = workspaceValue();
    const view = (
      <UiLocaleProvider>
        <WorkspaceProvider value={workspace}>
          <WorkspaceShell>
            <label htmlFor="draft">Draft</label>
            <input id="draft" defaultValue="保留草稿" />
          </WorkspaceShell>
        </WorkspaceProvider>
      </UiLocaleProvider>
    );
    const first = render(view);
    expect(screen.getByRole("button", { name: "项目管理" })).toHaveAttribute("aria-current", "page");
    const draft = screen.getByRole("textbox", { name: "Draft" });
    await user.type(draft, "!");
    await user.click(screen.getByRole("button", { name: "切换为英文" }));

    expect(await screen.findByRole("button", { name: "Projects" })).toHaveAttribute("aria-current", "page");
    expect(document.documentElement.lang).toBe("en-US");
    expect(screen.getByRole("button", { name: /正式项目/ })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Draft" })).toBe(draft);
    expect(draft).toHaveValue("保留草稿!");
    expect(workspace.updateRoute).not.toHaveBeenCalled();

    first.unmount();
    render(view);
    expect(screen.getByRole("button", { name: "Projects" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Switch to Chinese" }));
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(screen.getByRole("button", { name: "项目管理" })).toBeInTheDocument();
  });
});
