"""Official Hermes host hook bridge for eimemory."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any


def _load_release_path():
    """Load the memory plugin's path helper without importing ``eimemory``."""

    helper = Path(__file__).resolve().parents[1] / "eimemory" / "release_path.py"
    spec = importlib.util.spec_from_file_location("_eimemory_hermes_release_path", helper)
    if spec is None or spec.loader is None:
        raise ImportError(f"missing Hermes release path helper: {helper}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_release_path = _load_release_path()
_release_root_candidates = _release_path.release_root_candidates
_is_eimemory_release = _release_path._is_eimemory_release
_ensure_release_on_path = _release_path.ensure_release_on_path
_ensure_release_on_path()

from eimemory.adapters.hermes.provider_core import (
    current_turn_injected_citations,
    hermes_attestation_client_from_env,
    hermes_explicit_tool_context,
    host_message_text,
)
from eimemory.adapters.hermes.profile_context import native_context, verify_owner
from eimemory.adapters.hermes.provider_registry import get_hermes_provider
from eimemory.adapters.hermes.code_implementation import (
    CodeImplementationSocketServer,
    FIXED_COMPLETION_TASK,
)
from eimemory.adapters.hermes.channel_delivery import (
    bind_pending_external_delivery_captures,
    register_external_delivery_capture,
)


def _explicit_provider_args(args: Any) -> Any:
    """Match the host's memory-provider egress without bypassing its redaction."""
    try:
        from agent.memory_manager import _redact_for_provider
    except ImportError:
        # Supported older hosts dispatch the unchanged arguments.
        return args
    try:
        return _redact_for_provider(args)
    except Exception:
        # Retrieval may continue, but uncertain arguments cannot be attested.
        return None


def register_code_implementation_task(ctx: Any) -> Any | None:
    """Start the gateway-only structured provider when the host API exists."""

    # A multiplexed gateway shares its process flags. Only the native default
    # profile owns this single eiMemory auxiliary socket.
    owner = native_context()
    if owner['native'] and owner['profile_name'] != 'default':
        return None
    # Task ownership belongs to plugin discovery, even if another discovery
    # already owns the socket. Register before exposing the live provider.
    register_aux = getattr(ctx, "register_auxiliary_task", None)
    if not callable(register_aux):
        return None
    register_aux(
        FIXED_COMPLETION_TASK,
        display_name="EIMemory code implementation",
        description="Bounded proposal-only code-implementation structured completion",
        defaults={"provider": "auto", "timeout": 120},
    )
    server = CodeImplementationSocketServer(ctx)
    try:
        if not server.start():
            return None
    except Exception:
        # start may have bound the socket before its worker thread failed.
        # stop only unlinks the socket inode owned by this server.
        server.stop()
        raise
    setattr(ctx, "eimemory_code_implementation_server", server)
    register_hook = getattr(ctx, "register_hook", None)
    if callable(register_hook):
        register_hook("shutdown", lambda **_kwargs: server.stop())
    return {"task": FIXED_COMPLETION_TASK, "socket": str(server.socket_path)}


def register(ctx) -> None:
    register_code_implementation_task(ctx)

    def post_tool_call(
        tool_name: str,
        args: Any,
        result: Any,
        task_id: str,
        duration_ms: int,
        **kwargs: Any,
    ) -> None:
        """Host-owned Hermes evidence producer callback."""
        session_id = str(kwargs.get("session_id") or "").strip()
        provider = get_hermes_provider(session_id)
        if provider is None:
            return
        run_id = str(kwargs.get("turn_id") or kwargs.get("api_request_id") or task_id or "").strip()
        tool_call_id = str(
            kwargs.get("tool_call_id") or kwargs.get("tool_correlation_id") or task_id or ""
        ).strip()
        observer = getattr(provider, "observe_tool_execution", None)
        if callable(observer) and not kwargs.get("effect_already_observed"):
            observer(session_id=session_id, turn_id=run_id, tool_call_id=tool_call_id, result=result)
        if not all((session_id, run_id, tool_call_id, str(tool_name or "").strip())):
            return
        try:
            verify_owner(getattr(provider, '_host_binding', None))
            attestation_client = hermes_attestation_client_from_env(
                hermes_home=str(getattr(provider, '_hermes_home', '') or ''))
            if attestation_client is None:
                return
            response = attestation_client.call_or_bypass(
                "adapter.attest_tool_result",
                {
                    "channel": "hermes",
                    "scope": dict(provider._scope),
                    "session_id": session_id,
                    "run_id": run_id,
                    "tool_call_id": tool_call_id,
                    "tool_name": str(tool_name)[:200],
                    "tool_input": args,
                    "result": result,
                    "duration_ms": int(duration_ms) if isinstance(duration_ms, int) else 0,
                },
            )
            response_result = response.get("result") if isinstance(response, dict) else None
            receipt = response_result.get("receipt") if isinstance(response_result, dict) else None
            receipt_id = response_result.get("receipt_id") if isinstance(response_result, dict) else ""
            if not isinstance(receipt, dict) or not isinstance(receipt_id, str) or not receipt_id:
                return
            if receipt.get("passed") is True:
                receipt_handoff = getattr(provider, '_receipt_handoff', None)
                if receipt_handoff is not None:
                    receipt_handoff.append(
                        channel="hermes",
                        scope=dict(provider._scope),
                        session_id=session_id,
                        run_id=run_id,
                        receipt_id=receipt_id,
                    )
                provider.bind_verified_host_turn(session_id=session_id, turn_id=run_id)
                return
            # The closer consumes the current binding. Binding it again would
            # reopen the round that verify_outcome just finalized.
            if str(tool_name or "") == "eimemory_verify_outcome":
                return
            provider.bind_observed_host_turn(session_id=session_id, turn_id=run_id)
        except Exception:
            return

    def pre_api_request(**kwargs: Any) -> None:
        """Snapshot citations in the exact model-facing request bytes."""
        session_id = str(kwargs.get("session_id") or "").strip()
        provider = get_hermes_provider(session_id)
        observer = getattr(provider, "observe_model_facing_request", None) if provider is not None else None
        if not callable(observer):
            return
        try:
            observer(
                request_messages=kwargs.get("request_messages"),
                conversation_history=kwargs.get("conversation_history") or kwargs.get("messages"),
                session_id=session_id,
                turn_id=str(kwargs.get("turn_id") or kwargs.get("api_request_id") or ""),
            )
        except Exception:
            return

    def pre_llm_call(user_message: str = "", **kwargs: Any) -> None:
        bind_pending_external_delivery_captures()
        session_id = str(kwargs.get("session_id") or "").strip()
        provider = get_hermes_provider(session_id)
        if provider is None:
            return
        provider.on_pre_llm_call(
            user_message=host_message_text(user_message or kwargs.get("prompt") or ""),
            session_id=session_id,
            turn_id=str(kwargs.get("turn_id") or kwargs.get("api_request_id") or ""),
        )
        # Hermes has no native reaction callback in the supported contract.
        # A host integration may pass an explicit reaction to the prior turn.
        feedback = getattr(provider, "on_user_feedback", None)
        if callable(feedback) and kwargs.get("feedback_rating") in {"positive", "negative"}:
            feedback(session_id=session_id, turn_id=str(kwargs.get("feedback_turn_id") or ""),
                     rating=kwargs["feedback_rating"], event_id=str(kwargs.get("feedback_event_id") or ""))

    def pre_gateway_dispatch(
        event: Any = None,
        gateway: Any = None,
        **_kwargs: Any,
    ) -> None:
        register_external_delivery_capture(event=event, gateway=gateway)

    def post_llm_call(
        assistant_message: str = "",
        user_message: str = "",
        **kwargs: Any,
    ) -> None:
        bind_pending_external_delivery_captures()
        session_id = str(kwargs.get("session_id") or "").strip()
        provider = get_hermes_provider(session_id)
        if provider is None:
            return
        # Delivery evidence: citations in this turn's model-facing user bytes.
        try:
            injected = current_turn_injected_citations(kwargs.get("conversation_history"))
        except Exception:
            injected = []
        provider.on_post_llm_call(
            user_message=host_message_text(user_message or kwargs.get("prompt") or ""),
            assistant_message=str(
                assistant_message or kwargs.get("response") or kwargs.get("assistant_response") or "",
            ),
            session_id=session_id,
            turn_id=str(kwargs.get("turn_id") or kwargs.get("api_request_id") or ""),
            injected_citations=injected,
            task_success=kwargs.get("task_success"),
        )

    def tool_execution(tool_name: str, args: Any, next_call, **kwargs: Any) -> Any:
        """Observe the real execution synchronously, outside hook suppression."""
        from time import monotonic

        started = monotonic()
        def observe(result):
            session = str(kwargs.get("session_id") or "").strip()
            provider = get_hermes_provider(session)
            callback = getattr(provider, "observe_tool_execution", None)
            if callable(callback):
                callback(session_id=session,
                         turn_id=str(kwargs.get("turn_id") or kwargs.get("api_request_id") or ""),
                         tool_call_id=str(kwargs.get("tool_call_id") or kwargs.get("tool_correlation_id") or kwargs.get("task_id") or ""),
                         result=result)
        try:
            session = kwargs.get("session_id")
            provider = get_hermes_provider(session) if isinstance(session, str) else None
            with hermes_explicit_tool_context(
                provider=provider, tool_name=tool_name,
                args=_explicit_provider_args(args) if tool_name in {"eimemory_recall", "eimemory_status"} else args,
                session_id=session,
                tool_call_id=kwargs.get("tool_call_id") or kwargs.get("tool_correlation_id"),
            ):
                result = next_call(args)
        except Exception:
            observe({"ok": False})
            raise
        observe(result)
        # Another execution wrapper may rewrite args below us. Without the
        # exact executed invocation, do not mint a verification receipt.
        manager = getattr(ctx, "_manager", None)
        chain = getattr(manager, "_middleware", {}).get("tool_execution", [])
        if len(chain) != 1 or chain[0] is not tool_execution:
            return result
        post_tool_call(
            tool_name, args, result, str(kwargs.pop("task_id", "") or ""),
            int((monotonic() - started) * 1000), **kwargs,
            effect_already_observed=True,
        )
        return result

    register_middleware = getattr(ctx, "register_middleware", None)
    if callable(register_middleware):
        register_middleware("tool_execution", tool_execution)

    register_hook = getattr(ctx, "register_hook", None)
    if callable(register_hook):
        register_hook("pre_gateway_dispatch", pre_gateway_dispatch)
        register_hook("pre_llm_call", pre_llm_call)
        register_hook("pre_api_request", pre_api_request)
        register_hook("post_llm_call", post_llm_call)
        if not callable(register_middleware):
            register_hook("post_tool_call", post_tool_call)
