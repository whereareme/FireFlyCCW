"""Effective checkpoint context and compaction using the pinned Deep Agents engine."""

import json
import logging
import sqlite3
from contextlib import closing

from deepagents.graph import DeepAgentState
from deepagents.middleware.summarization import SummarizationMiddleware, SummarizationState
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import ExtendedModelResponse
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from langgraph.graph import StateGraph, START, END
from typing_extensions import NotRequired

from fireflyccw.api_profiles import DEFAULT_CONTEXT_WINDOW
from fireflyccw.usage import nonnegative

logger = logging.getLogger(__name__)


def report_usage(on_usage, messages, result, *, tools=None, source=None):
    if on_usage is None:
        return
    try:
        usages = [getattr(message, "usage_metadata", None) or {} for message in result]
        incoming = sum(nonnegative(usage.get("input_tokens")) for usage in usages)
        outgoing = sum(nonnegative(usage.get("output_tokens")) for usage in usages)
        total = sum(nonnegative(usage.get("total_tokens")) or
                    nonnegative(usage.get("input_tokens")) + nonnegative(usage.get("output_tokens"))
                    for usage in usages)
        estimated = not (incoming or outgoing or total)
        if estimated:
            incoming = count_context(messages, tools=tools)
            outgoing = count_context(result)
            total = incoming + outgoing
        on_usage(input_tokens=incoming, output_tokens=outgoing, total_tokens=total,
                 estimated=estimated, **({"source": source} if source else {}))
    except Exception:
        # Usage is best-effort; neither a counter nor a consumer may break a response.
        pass


class ContextCompactionError(ValueError):
    """User-facing local compaction failure; never contains provider response bodies."""


def count_context(messages, *, tools=None):
    # Chinese and mixed-language content needs a less optimistic estimate than 4 chars/token.
    return count_tokens_approximately(messages, chars_per_token=2, tools=tools)


def effective_messages(state):
    return SummarizationMiddleware._apply_event_to_messages(
        state.get("messages", []), state.get("_summarization_event"),
    )


def context_stats(state, total, *, configured=True):
    messages = effective_messages(state)
    usage = state.get("context_usage") or {}
    used = count_context(messages) + usage.get("overhead", 0)
    return {
        "used": used, "total": total, "percent": round(used * 100 / total, 1),
        "configured": configured, "estimated": True,
        "measured": bool(usage), "api_input": usage.get("api_input"),
        "compressed": bool(state.get("_summarization_event")),
    }


def read_context(root, mode, key, total, *, configured=True, project=None):
    if not key:
        return context_stats({}, total, configured=configured)
    is_project_mode = mode in {"writing", "code"}
    path = root / mode / ((project or key) if is_project_mode else key) / "checkpoints.sqlite"
    if not path.exists():
        return context_stats({}, total, configured=configured)
    config = {"configurable": {"thread_id": json.dumps([
        mode, (project or key) if is_project_mode else None, key,
    ])}}
    # Read-only: displaying usage must never initialize or modify a checkpoint.
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.1)) as conn:
        saver = SqliteSaver(conn)
        saver.is_setup = True
        # DeepAgentState uses DeltaChannel: reading channel_values alone loses history.
        graph = StateGraph(ContextCheckpoint)
        graph.add_node("read_only", lambda state: {})
        graph.add_edge(START, "read_only")
        graph.add_edge("read_only", END)
        state = graph.compile(checkpointer=saver).get_state(config).values
    return context_stats(state, total, configured=configured)


class ContextState(AgentState):
    context_usage: NotRequired[dict]


class ContextCheckpoint(ContextState, SummarizationState, DeepAgentState):
    pass


class ContextMeter(AgentMiddleware):
    state_schema = ContextState

    def __init__(self, on_usage=None):
        self.on_usage = on_usage

    def wrap_model_call(self, request, handler):
        response = handler(request)
        return self._response(request, response)

    async def awrap_model_call(self, request, handler):
        response = await handler(request)
        return self._response(request, response)

    def _response(self, request, response):
        report_usage(
            self.on_usage, ([request.system_message] if request.system_message else []) + request.messages,
            response.result, tools=request.tools,
        )
        overhead = count_context(
            [request.system_message] if request.system_message else [], tools=request.tools,
        )
        usage = next(
            (message.usage_metadata for message in reversed(response.result)
             if getattr(message, "usage_metadata", None)),
            {},
        )
        return ExtendedModelResponse(
            model_response=response,
            command=Command(update={"context_usage": {
                "overhead": overhead, "api_input": usage.get("input_tokens"),
            }}),
        )


class ContextSummarization(SummarizationMiddleware):
    def __init__(self, *args, on_usage=None, standalone_request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.on_usage = on_usage
        self.standalone_request = standalone_request

    def wrap_model_call(self, request, handler):
        if self.standalone_request and (standalone := self.standalone_request(request)) is not None:
            return handler(standalone)
        return super().wrap_model_call(request, handler)

    async def awrap_model_call(self, request, handler):
        if self.standalone_request and (standalone := self.standalone_request(request)) is not None:
            return await handler(standalone)
        return await super().awrap_model_call(request, handler)

    @property
    def name(self):
        # Replace the built-in middleware, including in the general-purpose subagent.
        return "SummarizationMiddleware"

    def _create_summary(self, messages):
        summary = super()._create_summary(messages)
        # shortcut: the summary adapter returns text only; estimate until it exposes usage.
        report_usage(self.on_usage, messages, [AIMessage(content=summary)], source="compaction")
        if not summary.strip():
            raise ContextCompactionError("摘要模型返回了空内容，未修改上下文。")
        return summary

    async def _acreate_summary(self, messages):
        summary = await super()._acreate_summary(messages)
        report_usage(self.on_usage, messages, [AIMessage(content=summary)], source="compaction")
        if not summary.strip():
            raise ContextCompactionError("摘要模型返回了空内容，未修改上下文。")
        return summary


def summarization_engine(model, backend, total=None, *, keep=None, on_usage=None, standalone_request=None):
    total = total or (model.profile or {}).get("max_input_tokens") or DEFAULT_CONTEXT_WINDOW
    output = getattr(model, "max_tokens", None) or 4096
    trigger = max(1, min(int(total * 0.8), int(total * 0.95) - output))
    return ContextSummarization(
        model=model, backend=backend, on_usage=on_usage, standalone_request=standalone_request,
        trigger=("tokens", trigger),
        keep=("tokens", keep if keep is not None else max(1, int(total * 0.2))),
        token_counter=count_context,
        trim_tokens_to_summarize=None,
    )


def compact_context(agent, config, model, backend, total, *, on_usage=None, on_before_compact=None):
    """Explicit /compose: generate only a summary, then atomically persist its event."""
    snapshot = agent.get_state(config)
    if snapshot.next:
        raise ContextCompactionError("上一轮尚未完成，请先重试失败的消息，再压缩上下文。")
    state = snapshot.values
    effective = effective_messages(state)
    before = context_stats(state, total)["used"]
    # Keep a complete latest user turn; no artificial model/tool messages enter history.
    turns = [
        index for index, message in enumerate(effective)
        if isinstance(message, HumanMessage)
        and message.additional_kwargs.get("lc_source") != "summarization"
    ]
    if not turns:
        return None
    engine = summarization_engine(
        model, backend, total,
        keep=max(1, int(min(total, count_context(effective)) * 0.2)),
        on_usage=on_usage,
    )
    cutoff = min(engine._determine_cutoff_index(effective), turns[-1])
    if cutoff <= 0:
        return None
    old = effective[:cutoff]
    if not any(not engine._is_summary_message(message) for message in old):
        return None
    # Private API use stays in this adapter and is checked against the locked dependency.
    media, failed = engine._offload_inline_media(backend, old)
    if failed:
        raise ContextCompactionError("附件历史保存失败，未压缩上下文，请重试。")
    if on_before_compact is not None:
        try:
            on_before_compact(old)
        except Exception:
            logger.exception("Pre-compaction memory flush failed")
    summary = engine._create_summary(media)
    summary_message = engine._build_new_messages_with_path(summary, None)[0]
    if count_context([summary_message]) >= count_context(old):
        raise ContextCompactionError("摘要没有缩短上下文，已保留原历史。")
    session_id = engine._get_session_id(state)
    history_path = engine._offload_to_backend(backend, media, session_id)
    if not history_path:
        raise ContextCompactionError("历史保存失败，未压缩上下文，请检查工作区是否可写。")
    messages = state.get("messages", [])
    index = engine._compute_state_cutoff(state.get("_summarization_event"), cutoff, messages)
    event = {
        "cutoff_index": index,
        "cutoff_message_id": messages[index].id if index < len(messages) else None,
        "summary_message": engine._build_new_messages_with_path(summary, history_path)[0],
        "file_path": history_path, "created_at_index": len(messages),
    }
    update = {"_summarization_event": event, "_summarization_session_id": session_id}
    agent.update_state(config, update)
    after = context_stats({**state, **update}, total)["used"]
    return before, after
