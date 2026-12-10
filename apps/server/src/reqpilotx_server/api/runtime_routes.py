from __future__ import annotations

from collections.abc import Callable
import os
from typing import Any

from fastapi import APIRouter

from reqpilotx_server.api.application_adapter import render_application_result
from reqpilotx_server.application.agent_workflow.workflow_readiness import (
    build_agent_workflow_readiness,
)
from reqpilotx_server.infrastructure.runtime_settings import (
    AgentProvider,
    AgentRuntimeBackend,
)

HealthResponseBuilder = Callable[..., Any]


def build_runtime_router(
    health_response: HealthResponseBuilder,
) -> APIRouter:
    router = APIRouter(tags=["runtime"])

    @router.get("/api/health")
    @router.get("/api/readiness")
    def health():
        return render_application_result(health_response())

    @router.get("/api/runtime-readiness")
    def runtime_health():
        return render_application_result(health_response(runtime_only=True))

    @router.get("/api/runtime/agent-readiness")
    def agent_readiness():
        return _build_selected_runtime_readiness_response()

    @router.get("/api/runtime/agent-workflow-readiness")
    def agent_workflow_readiness():
        return _build_agent_workflow_readiness_response()

    return router


def _build_agent_workflow_readiness_response() -> dict[str, Any]:
    from reqpilotx_server.application import runtime

    container = runtime.RUNTIME_STATE.container
    return build_agent_workflow_readiness(
        container=container,
        runtime_readiness=_build_selected_runtime_readiness_response(),
        source_reader_ready=runtime.RUNTIME_STATE.files is not None,
        source_revision=str(
            os.getenv("REQPILOT_RUNTIME_SOURCE_REVISION") or ""
        ),
        runtime_instance_id=str(
            os.getenv("REQPILOT_LOCAL_RUNTIME_INSTANCE_ID") or ""
        ),
    )


def _build_selected_runtime_readiness_response() -> dict[str, Any]:
    """Project the composed runtime, without calling a provider or creating a client."""
    from reqpilotx_server.application.runtime import RUNTIME_STATE

    container = RUNTIME_STATE.container
    settings = None if container is None else getattr(container, "settings", None)
    backend = getattr(settings, "agent_runtime_backend", None)
    response: dict[str, Any] = {
        "schema_version": "agent-runtime-readiness/v1",
        "ready": False,
        "configured": False,
        "runtime_id": str(getattr(backend, "value", backend) or "none"),
        "provider_id": None,
        "model_name": None,
        "configuration_source": "NONE",
        "readiness_scope": "configuration",
        "authentication_verified": False,
        "reason_code": "AGENT_RUNTIME_NOT_CONFIGURED",
    }
    if backend is not AgentRuntimeBackend.PROVIDER_TOOL_LOOP:
        if backend is not None and backend is not AgentRuntimeBackend.NONE:
            response["reason_code"] = "AGENT_RUNTIME_UNSUPPORTED"
        return response

    provider = getattr(settings, "agent_provider", None)
    response.update(
        provider_id=provider.value if isinstance(provider, AgentProvider) else None,
        model_name=str(getattr(settings, "agent_model_id", "") or "").strip() or None,
        orchestration_engine="langgraph",
        configuration_source="AGENT_PROVIDER_PROFILE",
        reason_code="PROVIDER_CONFIGURATION_UNAVAILABLE",
    )
    try:
        # This is the same resolver used by the execution driver. Its factory is
        # deliberately not invoked: configuration does not verify live auth.
        from reqpilotx_server.adapters.agents.provider_tool_loop import _configuration

        provider_id, model_name, _client_factory = _configuration(settings)
    except Exception:
        return response
    response.update(
        ready=True,
        configured=True,
        provider_id=provider_id,
        model_name=model_name,
        reason_code=None,
    )
    return response


__all__ = ["build_runtime_router"]
