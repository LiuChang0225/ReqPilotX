"""Model and tool execution shared by the two provider-backed Agent paths."""

from collections.abc import Callable
from typing import Any, Literal, TypedDict

from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from langsmith import tracing_context


class ProviderModelInput(TypedDict):
    messages: list[dict[str, Any]]
    timeout: float


def provider_chat_model(
    client: Any, *, model_id: str, tools: list[dict[str, Any]] | None = None,
) -> RunnableLambda[ProviderModelInput, Any]:
    """Adapt the configured SDK without changing either provider's wire format."""

    def complete(request: ProviderModelInput) -> Any:
        options = {"tools": tools, "tool_choice": "auto"} if tools else {}
        return client.chat.completions.create(
            model=model_id, messages=request["messages"],
            timeout=request["timeout"], **options,
        )

    return RunnableLambda(complete, name="provider_chat_completion")


class ProviderGraphState(TypedDict):
    model_steps: int
    tool_steps: int


ProviderNextStep = Literal["model", "tools", "__end__"]


def run_provider_graph(
    *,
    select_step: Callable[[ProviderGraphState], ProviderNextStep],
    run_model: Callable[[], bool],
    run_tools: Callable[[], bool],
    max_steps: int,
) -> None:
    """Run one attempt. The host owns the transcript, receipts and resume state."""

    def dispatch(state: ProviderGraphState) -> Command[ProviderNextStep]:
        return Command(goto=select_step(state))

    def model(state: ProviderGraphState) -> Command[Literal["control", "__end__"]]:
        return Command(
            update={"model_steps": state["model_steps"] + 1},
            goto="control" if run_model() else END,
        )

    def tools(state: ProviderGraphState) -> Command[Literal["control", "__end__"]]:
        return Command(
            update={"tool_steps": state["tool_steps"] + 1},
            goto="control" if run_tools() else END,
        )

    graph = StateGraph(ProviderGraphState)
    graph.add_node("control", dispatch)
    graph.add_node("model", model)
    graph.add_node("tools", tools)
    graph.add_edge(START, "control")
    # A stage permits one tool batch per model step, with dispatch between them.
    # Business limits and control failures are reported by the callers.
    with tracing_context(enabled=False, parent=False):
        graph.compile().invoke(
            {"model_steps": 0, "tool_steps": 0},
            config={"recursion_limit": 4 * max_steps + 4},
        )
