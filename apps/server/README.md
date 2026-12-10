# ReqPilotX server

This package owns the API, durable worker, configuration, persistence, object
storage and concrete Agent-host adapters. It depends on `reqpilotx-engine` and
never carries a second copy of the engine implementation.

Installed entrypoints are `reqpilotx-api` and `reqpilotx-worker`. The legacy
`prototype/start.sh` and `prototype/app` imports remain development compatibility
routes. Desktop packaging composes `reqpilotx` and `reqpilotx_server` directly;
the PyInstaller search roots and release preflight do not consume the legacy
`app` namespace.

Writable state is always host configured with `REQPILOT_STORAGE_DIR` and
`REQPILOT_OBJECT_ROOT`; installed code never writes beside site-packages.
`REQPILOT_FRONTEND_DIR` selects the separately built frontend. Checkout-only
Agent Kit and development-source bundle operations require the explicit absolute
`REQPILOT_DEVELOPMENT_ROOT`. PostgreSQL migrations are read-only package resources.

Project creation and source import accept an optional body/form `command_id`.
Migration `0038_entry_command_receipts.sql` binds unique command receipts to the
business record in the same transaction. Same-input replay returns the original
record; conflicting input returns 409. Read-only command routes recover an
ambiguously acknowledged commit. Shared source objects are retained on failed or
unknown DB saves and explicit document removal until a durable deletion fence
can protect concurrent imports. Document bindings and private derived caches are
still removed. See [entry command contract](../../docs/architecture/project-source-entry-commands.md)
for routes, compatibility, cleanup and the current single-owner boundary.

The local provider runtime (`provider-tool-loop`) uses LangChain Core for model calls and LangGraph for control, model, and tool steps. The application stores the conversation and tool receipts in the existing private task workspace and resumes from that state. Windowed table/text execution also requires a separately released compatibility kit at `REQPILOT_STRUCTURED_AGENT_KIT_ROOT`. The server verifies the kit identity and source/provider/model binding before execution and resume. See [local deployment](../../docs/deployment/local-native-postgresql.md#langchain-与-langgraph-文档-agent) for configuration.
