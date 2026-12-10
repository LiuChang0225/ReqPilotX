import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as apiClient from "../../shared/api/client";
import { api } from "../../shared/api/client";
import type {
  ProjectProcessingProfile,
  RuntimeWorkerFleetStatusV1,
} from "../../shared/api/contracts";
import {
  WorkspaceProvider,
  type WorkspaceContextValue,
} from "../workspace/WorkspaceContext";
import { SettingsPanel } from "./SettingsPanel";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

beforeEach(() => {
  vi.spyOn(apiClient, "request").mockResolvedValue(providerReadiness());
  vi.spyOn(api, "workerFleet").mockResolvedValue(workerFleetPayload());
});

function profile(
  patch: Partial<ProjectProcessingProfile> = {},
): ProjectProcessingProfile {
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
    ...patch,
  };
}

function workerFleetPayload(): RuntimeWorkerFleetStatusV1 {
  return {
    schema_version: "runtime-worker-fleet-status/v1",
    state: "READY",
    desired_connection_revision: 1,
    required_kind: "document.extract",
    revision_required: true,
    registered_worker_count: 1,
    live_worker_count: 1,
    eligible_worker_count: 1,
    idle_worker_count: 1,
    active_worker_count: 0,
    draining_worker_count: 0,
    stale_revision_worker_count: 0,
    workers: [
      {
        slot: "1",
        claim_profile: "general",
        accepted_kinds: ["document.extract"],
        connection_revision: 1,
        state: "IDLE",
        fresh: true,
        revision_match: true,
        claim_profile_match: true,
        eligible: true,
        last_seen_age_seconds: 2,
        source_revision_match: true,
        runtime_instance_match: true,
      },
    ],
  };
}

function workspaceValue(
  patch: Partial<WorkspaceContextValue> = {},
): WorkspaceContextValue {
  const noop = async () => {};
  return {
    route: {
      task: "projects",
      mode: "organize",
      projectId: "project-1",
      documentId: "",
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
    aiSetup: { connection_revision: 1 },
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
    ...patch,
  };
}

function renderPanel(patch: Partial<WorkspaceContextValue> = {}) {
  render(
    <WorkspaceProvider value={workspaceValue(patch)}>
      <SettingsPanel />
    </WorkspaceProvider>,
  );
}

describe("SettingsPanel Agent runtime", () => {
  it("ends the loading message after failure and can retry", async () => {
    vi.mocked(apiClient.request).mockRejectedValueOnce(new Error("offline"));
    renderPanel();
    expect(await screen.findByText("Agent 状态尚未取得，可刷新状态重试。")).toBeVisible();
    expect(screen.queryByText("正在读取 Agent 运行配置…")).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "刷新状态" }));
    expect(await screen.findByText("配置就绪")).toBeVisible();
  });
  it("does not classify missing runtime or project data as a fault or legacy configuration", async () => {
    renderPanel({ selectedProject: null, processingProfile: null, readiness: null });
    await screen.findByText("配置就绪");
    expect(screen.getByText("本地核心状态未取得")).toBeVisible();
    expect(screen.queryByText("本地核心异常")).not.toBeInTheDocument();
    expect(screen.queryByText("旧自定义方案")).not.toBeInTheDocument();
  });
  it("shows a capture-only project separately from service Agent configuration", async () => {
    renderPanel({ processingProfile: profile({ llm_provider: "none" }) });
    await screen.findByText("配置就绪");
    expect(screen.getByText("仅原文捕获")).toBeVisible();
  });
});

function providerReadiness(patch: Record<string, unknown> = {}) {
  return {
    schema_version: "agent-runtime-readiness/v1",
    ready: true,
    configured: true,
    runtime_id: "provider-tool-loop",
    provider_id: "opencode-go",
    model_name: "configured-provider-model",
    configuration_source: "AGENT_PROVIDER_PROFILE",
    readiness_scope: "configuration",
    authentication_verified: false,
    reason_code: null,
    ...patch,
  };
}

describe("SettingsPanel selected Agent runtime diagnostics", () => {
  it.each(["azure", "opencode-go"])("shows %s configuration without claiming login or giving Codex instructions", async (provider) => {
    vi.mocked(apiClient.request).mockResolvedValue(providerReadiness({ provider_id: provider }));
    renderPanel({ processingProfile: profile({ llm_provider: "none", revision: 0 }) });

    expect(await screen.findByText("配置就绪")).toBeVisible();
    expect(screen.getByText("provider-tool-loop")).toBeVisible();
    expect(screen.getByText(provider)).toBeVisible();
    expect(screen.getByText("configured-provider-model")).toBeVisible();
    expect(screen.getByText(/尚未核验在线认证、模型权限或服务可用性/)).toBeVisible();
    expect(screen.queryByText("已登录")).not.toBeInTheDocument();
    expect(screen.queryByText(/Codex/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "启用 Agent 自动方案" })).not.toBeInTheDocument();
    expect(apiClient.request).toHaveBeenCalledWith("/api/runtime/agent-readiness");
  });

  it("reports missing provider configuration without a ChatGPT login instruction", async () => {
    vi.mocked(apiClient.request).mockResolvedValue(providerReadiness({
      ready: false,
      configured: false,
      model_name: null,
      reason_code: "PROVIDER_CONFIGURATION_UNAVAILABLE",
    }));
    renderPanel();

    expect(await screen.findByText(/供应商或目标模型配置不完整/)).toBeVisible();
    expect(screen.getByText("需要处理")).toBeVisible();
    expect(screen.getByText("尚未配置")).toBeVisible();
    expect(screen.queryByText(/Codex|ChatGPT|已登录/)).not.toBeInTheDocument();
  });

  it.each(["none", "future-runtime", null])("fails closed for runtime %s without inventing a model", async (runtimeId) => {
    vi.mocked(apiClient.request).mockResolvedValue({
      ready: true,
      runtime_id: runtimeId,
      model_name: null,
      reason_code: "AGENT_RUNTIME_UNSUPPORTED",
    });
    renderPanel();

    expect(await screen.findByText(/当前服务未选择受支持的 Agent 运行时/)).toBeVisible();
    expect(screen.getByText("需要处理")).toBeVisible();
    expect(screen.getByText("尚未配置")).toBeVisible();
    expect(screen.queryByText(/Codex|ChatGPT|gpt-5.6-sol|已登录/)).not.toBeInTheDocument();
  });

  it("does not promote provider configuration into verified authentication", async () => {
    vi.mocked(apiClient.request).mockResolvedValue(providerReadiness({
      authentication_verified: true,
      readiness_scope: "authentication",
    }));
    renderPanel();

    expect(await screen.findByText("需要处理")).toBeVisible();
    expect(screen.queryByText("已登录")).not.toBeInTheDocument();
    expect(screen.queryByText("配置就绪")).not.toBeInTheDocument();
  });

  it("refreshes a missing provider configuration into configured status", async () => {
    vi.mocked(apiClient.request)
      .mockResolvedValueOnce(providerReadiness({ ready: false, configured: false }))
      .mockResolvedValueOnce(providerReadiness());
    renderPanel();

    expect(await screen.findByText(/供应商或目标模型配置不完整/)).toBeVisible();
    await userEvent.setup().click(screen.getByRole("button", { name: "刷新状态" }));
    expect(await screen.findByText("配置就绪")).toBeVisible();
    expect(screen.queryByText(/Codex|ChatGPT|已登录/)).not.toBeInTheDocument();
  });
});
