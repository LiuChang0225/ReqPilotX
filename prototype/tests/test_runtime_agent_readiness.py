from __future__ import annotations

if __package__:
    from .runtime_isolation import activate_test_runtime
else:
    from runtime_isolation import activate_test_runtime

activate_test_runtime()

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.runtime_routes import (
    _build_agent_workflow_readiness_response,
    _build_selected_runtime_readiness_response,
    build_runtime_router,
)
from app.infrastructure.runtime_settings import AgentProvider, AgentRuntimeBackend, RuntimeConfigurationError, RuntimeSettings
from app.application.agent_workflow.workflow_readiness import (
    AGENT_WORKFLOW_REQUIRED_JOB_KINDS,
)


class _Database:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def healthcheck(self) -> None:
        if self.error is not None:
            raise self.error


class _ObjectStore:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def stat(self, _key: str):  # type: ignore[no-untyped-def]
        if self.error is not None:
            raise self.error
        return None


class _Jobs:
    def __init__(self, unavailable: tuple[str, ...] = ()) -> None:
        self.unavailable = set(unavailable)
        self.calls: list[dict[str, object]] = []

    def worker_fleet_status(self, **kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(dict(kwargs))
        eligible = 0 if kwargs["required_kind"] in self.unavailable else 1
        return {
            "state": "READY" if eligible else "UNAVAILABLE",
            "live_worker_count": 1,
            "eligible_worker_count": eligible,
        }


def _container(
    *,
    database_error: Exception | None = None,
    object_store_error: Exception | None = None,
    unavailable_workers: tuple[str, ...] = (),
    backend=AgentRuntimeBackend.PROVIDER_TOOL_LOOP,
    provider=None,
    model_id="gpt-5.6-sol",
    customer_data_enabled=True,
):  # type: ignore[no-untyped-def]
    return SimpleNamespace(
        settings=SimpleNamespace(
            agent_runtime_backend=backend,
            agent_provider=provider,
            agent_model_id=model_id,
            agent_customer_data_enabled=customer_data_enabled,
        ),
        database=_Database(database_error),
        object_store=_ObjectStore(object_store_error),
        jobs=_Jobs(unavailable_workers),
    )


class SelectedRuntimeReadinessTests(unittest.TestCase):
    def _provider_container(self, provider=AgentProvider.OPENCODE_GO, **kwargs):
        return _container(
            backend=AgentRuntimeBackend.PROVIDER_TOOL_LOOP,
            provider=provider,
            model_id="",
            **kwargs,
        )

    def _profile(self, provider):
        if provider is AgentProvider.AZURE:
            return SimpleNamespace(
                azure_openai_chat_ready=True,
                azure_openai_chat_deployment="configured-azure-chat",
            )
        return SimpleNamespace(
            dashscope_chat_ready=True,
            chat_model="configured-aliyun-chat",
            screening_model="configured-aliyun-screening",
        )

    def test_each_provider_reports_configured_identity_without_live_probe(self):
        from app.application import runtime

        for provider in (AgentProvider.AZURE, AgentProvider.OPENCODE_GO):
            with self.subTest(provider=provider):
                container = self._provider_container(provider)
                with (
                    patch.object(runtime.RUNTIME_STATE, "container", container),
                    patch.object(runtime.RUNTIME_STATE, "files", object()),
                    patch("app.services.ai_copilot.load_ai_copilot_config", return_value=self._profile(provider)),
                    patch("app.services.ai_copilot.get_runtime_ai_config_value", side_effect=lambda name: "synthetic-go-key" if name == "REQPILOT_OPENCODE_GO_API_KEY" else ""),
                    patch("app.services.ai_copilot._azure_openai_client") as azure_client,
                    patch("reqpilotx_server.adapters.models.opencode_go.cached_client") as go_client,
                    patch.dict("os.environ", {"REQPILOT_AGENT_RUNTIME": "codex-app-server"}),
                ):
                    selected = _build_selected_runtime_readiness_response()
                    workflow = _build_agent_workflow_readiness_response()

                self.assertTrue(selected["ready"])
                self.assertTrue(selected["configured"])
                self.assertEqual(selected["runtime_id"], "provider-tool-loop")
                self.assertEqual(selected["orchestration_engine"], "langgraph")
                self.assertEqual(selected["provider_id"], provider.value)
                self.assertEqual(selected["model_name"], "configured-azure-chat" if provider is AgentProvider.AZURE else "deepseek-v4.1-flash")
                self.assertEqual(selected["readiness_scope"], "configuration")
                self.assertFalse(selected["authentication_verified"])
                self.assertTrue(workflow["ready"])
                self.assertEqual(workflow["provider_id"], provider.value)
                self.assertEqual(workflow["model_name"], selected["model_name"])
                self.assertEqual(workflow["readiness_scope"], "configuration_and_core")
                self.assertFalse(workflow["authentication_verified"])
                self.assertNotIn("codex_auth", workflow["checks"])
                self.assertNotIn("protocol_lock", workflow["checks"])
                self.assertFalse(workflow["checks"]["provider_configuration"]["authentication_verified"])
                azure_client.assert_not_called()
                go_client.assert_not_called()

    def test_missing_provider_configuration_is_redacted_and_not_ready(self):
        from app.application import runtime

        container = self._provider_container()
        with (
            patch.object(runtime.RUNTIME_STATE, "container", container),
            patch.object(runtime.RUNTIME_STATE, "files", object()),
            patch("app.services.ai_copilot.get_runtime_ai_config_value", side_effect=ValueError("secret-config-value")),
        ):
            selected = _build_selected_runtime_readiness_response()
            workflow = _build_agent_workflow_readiness_response()

        self.assertFalse(selected["ready"])
        self.assertFalse(selected["configured"])
        self.assertEqual(selected["reason_code"], "PROVIDER_CONFIGURATION_UNAVAILABLE")
        self.assertEqual(selected["provider_id"], "opencode-go")
        self.assertIsNone(selected["model_name"])
        self.assertFalse(workflow["ready"])
        self.assertEqual(workflow["reason_code"], "PROVIDER_CONFIGURATION_UNAVAILABLE")
        self.assertNotIn("secret-config-value", str(selected) + str(workflow))

    def test_missing_provider_or_unconfigured_model_fails_closed(self):
        from app.application import runtime

        for provider, model in ((None, ""), (AgentProvider.OPENCODE_GO, "unconfigured-model")):
            with self.subTest(provider=provider, model=model):
                container = self._provider_container(provider)
                container.settings.agent_model_id = model
                with (
                    patch.object(runtime.RUNTIME_STATE, "container", container),
                    patch("app.services.ai_copilot.get_runtime_ai_config_value", return_value="synthetic-go-key"),
                ):
                    report = _build_selected_runtime_readiness_response()
                self.assertFalse(report["ready"])
                self.assertEqual(report["reason_code"], "PROVIDER_CONFIGURATION_UNAVAILABLE")
                self.assertFalse(report["authentication_verified"])

    def test_provider_customer_data_gate_is_not_live_authentication(self):
        from app.application import runtime

        with (
            patch.object(runtime.RUNTIME_STATE, "container", self._provider_container(customer_data_enabled=False)),
            patch.object(runtime.RUNTIME_STATE, "files", object()),
            patch("app.services.ai_copilot.get_runtime_ai_config_value", return_value="synthetic-go-key"),
        ):
            selected = _build_selected_runtime_readiness_response()
            workflow = _build_agent_workflow_readiness_response()
        self.assertTrue(selected["configured"])
        self.assertFalse(workflow["ready"])
        self.assertEqual(workflow["reason_code"], "AGENT_CUSTOMER_DATA_DISABLED")
        self.assertFalse(workflow["authentication_verified"])

    def test_unselected_and_unsupported_runtime_endpoints_never_probe_codex(self):
        from app.application import runtime

        app = FastAPI()
        app.include_router(build_runtime_router(lambda **_kwargs: {}))
        for backend, reason in (
            (None, "AGENT_RUNTIME_NOT_CONFIGURED"),
            (AgentRuntimeBackend.NONE, "AGENT_RUNTIME_NOT_CONFIGURED"),
            (SimpleNamespace(value="future-runtime"), "AGENT_RUNTIME_UNSUPPORTED"),
            ("provider-tool-loop", "AGENT_RUNTIME_UNSUPPORTED"),
        ):
            with (
                self.subTest(backend=backend),
                patch.object(runtime.RUNTIME_STATE, "container", _container(backend=backend)),
                patch.object(runtime.RUNTIME_STATE, "files", object()),
                patch("reqpilotx_server.adapters.agents.provider_tool_loop._configuration") as provider_config,
                TestClient(app) as client,
            ):
                selected = client.get("/api/runtime/agent-readiness")
                workflow = client.get("/api/runtime/agent-workflow-readiness")
                for response in (selected, workflow):
                    self.assertEqual(response.status_code, 200)
                    self.assertFalse(response.json()["ready"])
                    self.assertEqual(response.json()["reason_code"], reason)
                provider_config.assert_not_called()

    def test_removed_agent_runtime_configuration_is_rejected(self):
        with self.assertRaises(RuntimeConfigurationError):
            RuntimeSettings.from_environment(environment={"REQPILOT_AGENT_RUNTIME": "codex-app-server"}, prototype_dir=Path.cwd())

    def test_provider_endpoint_is_read_only(self):
        from app.application import runtime

        app = FastAPI()
        app.include_router(build_runtime_router(lambda **_kwargs: {}))
        with (
            patch.object(runtime.RUNTIME_STATE, "container", self._provider_container()),
            patch("app.services.ai_copilot.get_runtime_ai_config_value", return_value="synthetic-go-key"),
            TestClient(app) as client,
        ):
            response = client.get("/api/runtime/agent-readiness")
            rejected_write = client.post("/api/runtime/agent-readiness")
            self.assertEqual(client.get("/api/runtime/codex-readiness").status_code, 404)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rejected_write.status_code, 405)
        self.assertEqual(response.json()["runtime_id"], "provider-tool-loop")
        self.assertFalse(response.json()["authentication_verified"])



    def test_provider_requires_workers_for_actual_autonomous_loop_kinds(self):
        from app.application import runtime

        for kind in ("agent.source-item.extract-loop", "agent.source-item.loop"):
            with self.subTest(kind=kind):
                container = self._provider_container(unavailable_workers=(kind,))
                with (
                    patch.object(runtime.RUNTIME_STATE, "container", container),
                    patch.object(runtime.RUNTIME_STATE, "files", object()),
                    patch("app.services.ai_copilot.get_runtime_ai_config_value", return_value="synthetic-go-key"),
                ):
                    report = _build_agent_workflow_readiness_response()
                self.assertFalse(report["ready"])
                self.assertEqual(report["reason_code"], "DURABLE_WORKER_UNAVAILABLE")
                self.assertEqual(report["checks"]["durable_worker"]["unavailable_job_kinds"], [kind])
                self.assertEqual(
                    report["checks"]["durable_worker"]["required_job_kinds"],
                    list(AGENT_WORKFLOW_REQUIRED_JOB_KINDS),
                )



if __name__ == "__main__":
    unittest.main()
