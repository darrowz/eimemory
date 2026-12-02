from __future__ import annotations

from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import copy
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
import unicodedata
from typing import Any, Dict, List, Mapping, Optional
from uuid import uuid4

from eimemory.adapters.hermes.host_context import hermes_producer_token
from eimemory.adapters.hermes.outbox import HermesOutbox, digest as outbox_digest
from eimemory.adapters.hermes.session_observation import observe_recall
from eimemory.adapters.hermes.profile_context import (
    profile_value, resolve_host_binding, rpc_configuration, spawn_owned_thread, verify_owner,
)
from eimemory.adapters.runtime.http_client import AgentRuntimeRPCClient
from eimemory.adapters.runtime.receipt_handoff import ReceiptIdHandoff
from eimemory.governance.tool_receipts import MAX_ELIGIBLE_RECEIPTS_PER_RUN


MAX_PREFETCH_CONTEXT_CHARS = 7_200
MAX_TURN_CHARS = 8_000
MAX_MEMORY_CHARS = 16_000
DEFAULT_MAX_WRITE_QUEUE = 16
DEFAULT_MAX_PREFETCH_CACHE_ENTRIES = 16
MIN_PREFETCH_SINGLE_FLIGHT_WAIT_SECONDS = 3.0
MAX_ADAPTER_TIMEOUT_SECONDS = 30.0
# Minimum Hermes-window time left for the bypass fallback recall to be useful.
MIN_HOST_FALLBACK_SECONDS = 3.0
MAX_PREFETCH_SINGLE_FLIGHT_WAIT_SECONDS = 2 * MAX_ADAPTER_TIMEOUT_SECONDS + 1.0
logger = logging.getLogger(__name__)
_PROACTIVE_CITATION = re.compile(r"(?<![A-Za-z0-9])pm:[0-9a-f]{20}(?![A-Za-z0-9])")
_EXPLICIT_TOOL_CONTEXT: ContextVar[tuple[Any, ...] | None] = ContextVar(
    "eimemory_hermes_explicit_tool_context", default=None,
)


def _explicit_tool_args_digest(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    try:
        encoded = json.dumps(args, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        return ""
    return sha256(encoded).hexdigest()


@contextmanager
def hermes_explicit_tool_context(*, provider: Any, tool_name: str, args: Any,
                                 session_id: Any, tool_call_id: Any):
    """Bind only a synchronous host middleware invocation, never tool arguments.

    Context-local state keeps concurrent and nested invocations separate. An
    invalid inner invocation shadows any outer binding until it returns.
    Only a digest of the tool arguments is retained, never their private text.
    """
    binding = None
    digest = _explicit_tool_args_digest(args)
    if (provider is not None and tool_name in {"eimemory_recall", "eimemory_status"} and digest
            and all(isinstance(value, str) and value.strip() and len(value) <= 256
                    for value in (session_id, tool_call_id))
            and session_id == getattr(provider, "_session_id", None)):
        binding = (id(provider), session_id, tool_call_id, tool_name, digest)
    token = _EXPLICIT_TOOL_CONTEXT.set(binding)
    try:
        yield
    finally:
        _EXPLICIT_TOOL_CONTEXT.reset(token)


def _explicit_request_from_host(provider: Any, tool_name: str, args: dict) -> tuple[dict | None, str]:
    binding = _EXPLICIT_TOOL_CONTEXT.get()
    if binding is None:
        return None, "hermes_explicit_host_context_missing"
    owner, session_id, tool_call_id, bound_name, digest = binding
    if owner != id(provider) or session_id != provider._session_id:
        return None, "hermes_explicit_host_session_mismatch"
    if tool_name != bound_name or not digest or digest != _explicit_tool_args_digest(args):
        return None, "hermes_explicit_host_invocation_mismatch"
    return {"session_id": session_id, "request_id": tool_call_id,
            "acceptance_generated": False, "capture_mode": "private"}, ""


def hermes_host_tool_context_matches(provider: Any, tool_name: str, args: dict) -> bool:
    """Check an exact synchronous invocation without changing its owner binding."""
    request, _reason = _explicit_request_from_host(provider, tool_name, args)
    return request is not None


def _adapter_timeout_seconds_from_env() -> float:
    from eimemory.core.budgets import adapter_timeout_seconds

    # INT-3: default is the server recall budget plus margin, not a shorter client guess.
    return min(MAX_ADAPTER_TIMEOUT_SECONDS, adapter_timeout_seconds())


def _prefetch_single_flight_wait_seconds() -> float:
    # A successful proactive policy bypass may be followed by one ordinary
    # bounded recall.  Waiters must cover both sequential RPC deadlines plus
    # a small handoff margin, while remaining bounded when configuration is
    # accidentally extreme.
    return min(
        MAX_PREFETCH_SINGLE_FLIGHT_WAIT_SECONDS,
        max(MIN_PREFETCH_SINGLE_FLIGHT_WAIT_SECONDS, 2 * _adapter_timeout_seconds_from_env() + 1.0),
    )


def hermes_client_from_env(
    *, hermes_home: str = "", timeout_seconds: float | None = None,
) -> AgentRuntimeRPCClient:
    if timeout_seconds is None:
        timeout_seconds = _adapter_timeout_seconds_from_env()
    ledger = str(profile_value("EIMEMORY_ADAPTER_FAILURE_LEDGER", "") or '').strip()
    if not ledger and hermes_home:
        ledger = str(Path(hermes_home) / "logs" / "eimemory-adapter-failures.jsonl")
    configuration=rpc_configuration()
    client=AgentRuntimeRPCClient(
        base_url=configuration['base_url'],
        auth_token=configuration['auth_token'],
        timeout_seconds=timeout_seconds,
        failure_ledger_path=ledger or None,
    )
    client._eimemory_profile_rpc=True
    return client


def hermes_explicit_recall_client_from_env(*, hermes_home: str = "") -> AgentRuntimeRPCClient:
    """Client for the explicit ``eimemory_recall`` tool.

    It waits for the server's full recall completion bound (collection plus
    caller-assisted verification) and has its own circuit breaker, so slow
    explicit recalls never open the proactive hot-path circuit.
    """

    from eimemory.core.budgets import explicit_recall_timeout_seconds

    return hermes_client_from_env(
        hermes_home=hermes_home, timeout_seconds=explicit_recall_timeout_seconds(),
    )


def hermes_proactive_client_from_env(*, hermes_home: str = "") -> AgentRuntimeRPCClient:
    """Client for ``adapter.proactive_prefetch``, bounded by Hermes' prefetch window.

    Hermes discards an external prefetch after a fixed 8s and then skips the
    provider until the stuck call returns. This client returns first; the server
    stops work at its own host deadline, just before this timeout.
    """

    from eimemory.core.budgets import proactive_client_timeout_seconds

    timeout = proactive_client_timeout_seconds("hermes")
    return hermes_client_from_env(
        hermes_home=hermes_home,
        timeout_seconds=min(timeout, _adapter_timeout_seconds_from_env()) if timeout else None,
    )


def hermes_attestation_client_from_env(*, hermes_home: str = "", timeout_seconds: float | None = None) -> AgentRuntimeRPCClient | None:
    """Build the private producer-authenticated client for verified evidence."""

    token = hermes_producer_token()
    if not token:
        return None
    client = hermes_client_from_env(hermes_home=hermes_home, timeout_seconds=timeout_seconds)
    if token == client.auth_token:
        return None
    client.auth_token = token
    client._eimemory_profile_rpc=False
    return client



def _auto_task_end_enabled() -> bool:
    value = str(os.environ.get("EIMEMORY_HERMES_AUTO_TASK_END", "1")).strip().lower()
    return value not in {"0", "false", "no", "off"}

class HermesMemoryProviderCore:
    sync_turn_snapshot_version = 1

    def __init__(
        self,
        *,
        client: Any | None = None,
        attestation_client: Any | None = None,
        max_write_queue: int = DEFAULT_MAX_WRITE_QUEUE,
        max_prefetch_cache_entries: int = DEFAULT_MAX_PREFETCH_CACHE_ENTRIES,
    ) -> None:
        self._client = client
        self._client_injected = client is not None
        self._explicit_recall_client = client
        self._proactive_client = client
        self._attestation_client = attestation_client
        from eimemory.adapters.hermes.effect_observer import EffectObserver
        self._effects = EffectObserver(self)
        self._active = False
        self._write_enabled = True
        self._session_id = ""
        self._hermes_home = ""
        self._host_binding = None
        self._owner_context = None
        self._profile_source_ids = None
        self.supporting_context_status = "not_attempted"
        self._scope = self._scope_from_context({})
        self._max_write_queue = max(1, min(128, int(max_write_queue)))
        self._max_prefetch_cache_entries = max(1, min(128, int(max_prefetch_cache_entries)))
        self._prefetch_single_flight_wait_seconds = _prefetch_single_flight_wait_seconds()
        self._write_queue: deque[tuple[str, dict[str, Any]]] = deque()
        self._outbox: HermesOutbox | None = None
        self._outbox_home = ""
        self._handoff_error = ""
        self._automatic_prefetch_blocked_reason = ""
        self._automatic_prefetch_blocked_count = 0
        self._pending_proactive: OrderedDict[tuple[str, ...], dict[str, Any]] = OrderedDict()
        self._model_facing_citations: OrderedDict[tuple[str, str], list[str]] = OrderedDict()
        self._pending_terminal_retries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._max_terminal_retries = self._max_prefetch_cache_entries * 2
        self._terminal_retry_evidence: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._max_terminal_retry_evidence = max(32, self._max_terminal_retries * 4)
        self._terminal_retry_overflow_count = 0
        self._terminal_retry_total_count = 0
        self._terminal_retry_evicted_count = 0
        self._terminal_retry_chain_digest = "0" * 64
        self._terminal_retry_recovered_count = 0
        self._terminal_retry_ledger_path: Path | None = None
        self._terminal_retry_persist_error = ""
        self._lock = threading.RLock()
        self._terminal_retry_flush_lock = threading.Lock()
        self._write_thread: threading.Thread | None = None
        self._prefetch_thread: threading.Thread | None = None
        self._pending_prefetch: tuple[tuple[str, ...], str, str] | None = None
        self._inflight_prefetch: dict[tuple[str, ...], threading.Event] = {}
        self._inflight_prefetch_results: dict[tuple[str, ...], str] = {}
        self._inflight_prefetch_waiters: dict[tuple[str, ...], int] = {}
        self._last_turn_summary = ""
        self._dropped_write_count = 0
        self._receipt_handoff = ReceiptIdHandoff.from_env()
        self._verified_host_turns: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._verified_host_turn_overflow = False
        self._auto_task_end_thread: Optional[threading.Thread] = None
        self._l0_search_count = 0

    @property
    def name(self) -> str:
        return "eimemory"

    @property
    def prefetch_cache_size(self) -> int:
        # Completed proactive context is deliberately never cached locally.
        return 0

    @property
    def background_worker_count(self) -> int:
        with self._lock:
            return sum(
                1
                for worker in (self._write_thread, self._prefetch_thread)
                if worker is not None and worker.is_alive()
            )

    @property
    def dropped_write_count(self) -> int:
        with self._lock:
            return self._dropped_write_count

    @property
    def pending_terminal_retry_count(self) -> int:
        with self._lock:
            deliveries = self._outbox.status().get("pending_deliveries", 0) if self._outbox else 0
            return len(self._pending_terminal_retries) + int(deliveries or 0)

    @property
    def terminal_retry_overflow_count(self) -> int:
        with self._lock:
            return self._terminal_retry_overflow_count

    def is_available(self) -> bool:
        if self._client_injected:
            return True
        try:return bool(rpc_configuration()['auth_token'])
        except (OSError,ValueError,RuntimeError):return False

    def advertise_capabilities(
        self,
        adapter_context: Mapping[str, Any],
        *,
        now: str = "",
    ) -> dict[str, Any]:
        """Advertise provider-backed capabilities through the internal RPC path.

        This deliberately does not add a fifth Hermes model tool and is not
        called from the provider lifecycle implicitly.  The owning host can
        publish a concrete provider/binding statement when it has one.
        """

        return self._safe_call(
            "adapter.advertise_capabilities",
            {
                **self._common_params(),
                "adapter_context": dict(adapter_context) if isinstance(adapter_context, Mapping) else {},
                "now": _bounded_text(now, 128),
            },
        )

    def capability_health(
        self,
        binding_id: str,
        *,
        capability_scope: str = "global",
        at_time: str = "",
    ) -> dict[str, Any]:
        """Return the internal advertisement health of an explicit binding."""

        return self._safe_call(
            "adapter.capability_health",
            {
                **self._common_params(),
                "binding_id": _bounded_text(binding_id, 256),
                "capability_scope": _bounded_text(capability_scope, 256),
                "at_time": _bounded_text(at_time, 128),
            },
        )

    def normalize_capability_outcome(
        self,
        event_type: str,
        event: Mapping[str, Any] | None,
        *,
        capability_scope: str = "global",
    ) -> dict[str, Any]:
        """Normalize only an explicit, host-declared outcome envelope."""

        raw_outcome = dict(event or {}).get("capability_outcome")
        envelope = {"capability_outcome": dict(raw_outcome)} if isinstance(raw_outcome, Mapping) else {}
        return self._safe_call(
            "adapter.normalize_capability_outcome",
            {
                **self._common_params(),
                "event_type": _bounded_text(event_type, 256),
                "event": envelope,
                "capability_scope": _bounded_text(capability_scope, 256),
            },
        )

    def record_verified_capability_outcome(
        self,
        event_type: str,
        event: Mapping[str, Any] | None,
        *,
        independent_verifier: Mapping[str, Any],
        environment_fingerprint: Mapping[str, Any],
        provenance: Mapping[str, Any],
        capability_scope: str = "global",
    ) -> dict[str, Any]:
        """Persist a verifier-backed outcome without adding a model tool.

        The normal Hermes RPC bearer is intentionally insufficient for this
        mutation.  Only the private, operator-separated producer credential
        may submit the outcome together with a distinct verifier result.
        """

        client = self._attestation_client or hermes_attestation_client_from_env()
        if client is None:
            return {
                "ok": False,
                "bypassed": True,
                "error": "independent_attestation_client_unavailable",
                "result": None,
            }
        raw_outcome = dict(event or {}).get("capability_outcome")
        envelope = {"capability_outcome": dict(raw_outcome)} if isinstance(raw_outcome, Mapping) else {}
        try:
            result = client.call_or_bypass(
                "adapter.record_verified_capability_outcome",
                {
                    **self._common_params(),
                    "event_type": _bounded_text(event_type, 256),
                    "event": envelope,
                    "independent_verifier": (
                        dict(independent_verifier) if isinstance(independent_verifier, Mapping) else {}
                    ),
                    "environment_fingerprint": (
                        dict(environment_fingerprint)
                        if isinstance(environment_fingerprint, Mapping)
                        else {}
                    ),
                    "provenance": dict(provenance) if isinstance(provenance, Mapping) else {},
                    "capability_scope": _bounded_text(capability_scope, 256),
                },
            )
        except Exception:
            return {"ok": False, "bypassed": True, "error": "adapter_unavailable", "result": None}
        return result if isinstance(result, dict) else {
            "ok": False,
            "bypassed": True,
            "error": "adapter_unavailable",
            "result": None,
        }

    def initialize(self, session_id: str, **kwargs: Any) -> None:
        binding=resolve_host_binding(kwargs)
        resolved_scope = dict(binding['scope']) if binding.get('scope') else self._scope_from_context(kwargs)
        bound_sources=tuple(binding['source_ids']) if binding.get('source_ids') else tuple(_source_ids_from_env('default'))
        expected_scope = kwargs.get("expected_scope")
        if expected_scope is not None:
            from eimemory.adapters.runtime.channel import resolve_channel_scope
            required = {"tenant_id", "agent_id", "workspace_id", "user_id"}
            if (not isinstance(expected_scope, Mapping) or set(expected_scope) != required
                    or any(not isinstance(expected_scope[key], str) or not expected_scope[key].strip() for key in required)):
                raise ValueError("hermes_expected_scope_invalid")
            if resolve_channel_scope("hermes", dict(expected_scope)) != resolve_channel_scope("hermes", resolved_scope):
                raise ValueError("hermes_expected_scope_mismatch")
        expected_sources = kwargs.get("expected_source_ids")
        if expected_sources is not None:
            from eimemory.models.source_partitions import normalize_source_ids
            expected_sources = list(normalize_source_ids(expected_sources))
            if not expected_sources or sorted(expected_sources) != sorted(bound_sources):
                raise ValueError("hermes_expected_sources_mismatch")
        self._host_binding={**binding,'scope':dict(resolved_scope)}
        self._owner_context=copy_context()
        self._profile_source_ids=bound_sources
        self._expected_scope = dict(expected_scope) if expected_scope is not None else None
        self._expected_source_ids = expected_sources
        self._identity_context = {key: str(kwargs.get(key) or "") for key in ("agent_identity", "agent_workspace", "user_id")}
        self._session_id = str(session_id or "").strip() or "hermes-session"
        hermes_home = str(binding.get('hermes_home') or kwargs.get("hermes_home") or os.getenv("HERMES_HOME", "")).strip()
        if not hermes_home and not self._client_injected:
            try:
                from hermes_constants import get_hermes_home
                hermes_home = str(get_hermes_home())
            except (ImportError, OSError, ValueError):
                pass
        self._hermes_home = hermes_home
        self._scope = resolved_scope
        handoff=str(profile_value('EIMEMORY_ADAPTER_RECEIPT_HANDOFF_FILE','') or
            os.environ.get('EIMEMORY_ADAPTER_RECEIPT_HANDOFF_FILE','')).strip()
        self._receipt_handoff=ReceiptIdHandoff(handoff) if handoff else None
        agent_context = str(kwargs.get("agent_context") or "primary").strip().lower()
        self._write_enabled = agent_context not in {"cron", "flush", "subagent"}
        self._last_turn_summary = ""
        with self._lock:
            self._verified_host_turns.clear()
            self._verified_host_turn_overflow = False
            abandoned = self._take_all_pending_proactive_locked()
            self._configure_terminal_retry_ledger_locked(hermes_home)
        if self._client is None:
            self._client = hermes_client_from_env(hermes_home=hermes_home)
        if self._explicit_recall_client is None:
            self._explicit_recall_client = hermes_explicit_recall_client_from_env(hermes_home=hermes_home)
        if self._proactive_client is None:
            self._proactive_client = hermes_proactive_client_from_env(hermes_home=hermes_home)
        namespace = {"channel": "hermes", "scope": dict(self._scope),
                     "source_ids": self._source_ids(),
                     "endpoint": str(getattr(self._client, "base_url", "injected"))}
        with self._lock:
            if self._outbox is None or self._outbox.namespace != namespace or self._outbox_home != hermes_home:
                self._outbox = HermesOutbox(hermes_home, namespace)
                self._outbox_home = hermes_home
        self._flush_terminal_retries()
        self._close_abandoned_pending(abandoned)
        self._active = self._client_injected or self.is_available()
        if self._active and self._write_enabled:
            self._start_write_worker()

    def system_prompt_block(self) -> str:
        if not self._active:
            return ""
        return (
            "# eimemory\n"
            "Active as the independent Hermes authoritative memory channel (authority_mode=per_channel). "
            "Recall before durable decisions, remember only reusable knowledge, and explicitly verify task outcomes."
        )

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        normalized_query = _bounded_text(query, 8_000)
        if not self._active or not normalized_query:
            return ""
        if not self._prefetch_handoff_ready():
            return ""
        effective_session = str(session_id or self._session_id)
        key = self._prefetch_key(effective_session, normalized_query)
        with self._lock:
            waiter = self._inflight_prefetch.get(key)
            owner = waiter is None
            if owner:
                waiter = threading.Event()
                self._inflight_prefetch[key] = waiter
                self._inflight_prefetch_results.pop(key, None)
                self._inflight_prefetch_waiters[key] = 0
            else:
                self._inflight_prefetch_waiters[key] = self._inflight_prefetch_waiters.get(key, 0) + 1
        if not owner:
            assert waiter is not None
            if not waiter.wait(timeout=self._prefetch_single_flight_wait_seconds):
                self._abandon_prefetch_wait(key)
                return ""
            return self._consume_prefetch_result(key)
        try:
            context = self._fetch_context(normalized_query, session_id=effective_session)
            with self._lock:
                self._inflight_prefetch_results[key] = context
            return context
        finally:
            self._complete_prefetch(key)

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        normalized_query = _bounded_text(query, 8_000)
        if not self._active or not normalized_query:
            return
        if not self._prefetch_handoff_ready():
            return
        effective_session = str(session_id or self._session_id)
        key = self._prefetch_key(effective_session, normalized_query)
        with self._lock:
            if key in self._inflight_prefetch:
                return
            self._inflight_prefetch[key] = threading.Event()
            self._inflight_prefetch_waiters[key] = 0
            if self._prefetch_thread is not None and self._prefetch_thread.is_alive():
                previous = self._pending_prefetch
                if previous is not None:
                    previous_waiter = self._inflight_prefetch.pop(previous[0], None)
                    self._inflight_prefetch_results.pop(previous[0], None)
                    self._inflight_prefetch_waiters.pop(previous[0], None)
                    if previous_waiter is not None:
                        previous_waiter.set()
                self._pending_prefetch = (key, normalized_query, effective_session)
                return
            worker = spawn_owned_thread(
                target=self._prefetch_worker,
                args=(key, normalized_query, effective_session),
                daemon=True,
                name="eimemory-hermes-prefetch",
            )
            self._prefetch_thread = worker
            worker.start()

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,
        *,
        session_id: str = "",
        messages: Optional[List[Dict[str, Any]]] = None,
        project_context: Optional[Dict[str, Any]] = None,
        turn_id: str = "",
    ) -> None:
        if not self._active or not self._write_enabled:
            return
        from eimemory.adapters.hermes.durable_handoff import snapshot_turn, validate_durable_turn
        host_snapshot = None
        try:
            from agent.memory_sync_snapshot import CompletedTurnSnapshot
            if type(messages) is CompletedTurnSnapshot:
                host_snapshot = messages
                messages = messages.messages()
        except ImportError:
            pass
        messages = snapshot_turn(messages)
        user_text = _bounded_text(user_content, MAX_TURN_CHARS)
        assistant_text = _bounded_text(assistant_content, MAX_TURN_CHARS)
        if not user_text and not assistant_text:
            return
        with self._lock:
            self._last_turn_summary = _bounded_text(
                f"eimemory last completed Hermes turn:\nUser: {user_text}\nAssistant: {assistant_text}",
                2_000,
            )
        effective_session = str(session_id or self._session_id).strip() or "hermes-session"
        from eimemory.knowledge.turn_context import capture_turn_binding
        from eimemory.adapters.runtime.channel import resolve_channel_scope
        common = self._common_params()
        durable = bool(messages and any('_row_id' in m or '_db_persisted' in m for m in messages))
        if durable:
            messages, self.supporting_context_status = validate_durable_turn(
                messages, hermes_home=self._hermes_home, bound_session=self._session_id,
                session_id=effective_session, host_snapshot=host_snapshot)
        else:
            self.supporting_context_status = 'explicit_scoped_export' if messages else 'unsupported_turn_shape'
        # Event identity is independent of content. A repeated statement after
        # a correction is a new observation. Host retries retain their IDs;
        # a host without IDs receives one local ID, retained by the outbox.
        identity: Any = None
        if isinstance(turn_id, str) and turn_id.strip():
            identity = ["host_turn", turn_id.strip()]
        elif messages and messages[0].get("role") == "user" and messages[-1].get("role") == "assistant":
            ids = [message.get("id") for message in (messages[0], messages[-1])]
            if all((isinstance(value, str) and value.strip()) or (type(value) is int and value > 0)
                   for value in ids) and ids[0] != ids[1]:
                identity = ["host_messages", *ids]
        turn_digest = outbox_digest([effective_session, identity])[:32] if identity else uuid4().hex
        supporting_turn = capture_turn_binding(messages, user_text=user_text,
            assistant_text=assistant_text, session_id=effective_session,
            source_event_id=f'{effective_session}:turn-{turn_digest}',
            scope=resolve_channel_scope('hermes', common.get('scope', {})), source_id='hermes')
        if not supporting_turn and messages:
            self.supporting_context_status = 'unsupported_association_shape'
        logger.debug('Hermes supporting context: %s', self.supporting_context_status)
        if supporting_turn and isinstance(project_context, dict):
            supporting_turn['project_context'] = {
                key: project_context[key] for key in ('project', 'source_message_id') if key in project_context}
        self._enqueue_write(
            "adapter.sync_turn",
            {
                **common,
                "session_id": effective_session,
                "turn_id": f"turn-{turn_digest}",
                "user_text": user_text,
                "assistant_text": assistant_text,
                **({'supporting_turn': supporting_turn} if supporting_turn else {}),
            },
        )

    def observe_model_facing_request(
        self,
        *,
        request_messages: Any = None,
        conversation_history: Any = None,
        session_id: str = "",
        turn_id: str = "",
    ) -> list[str]:
        """Snapshot ``pm:`` citations from the exact request about to be sent.

        Hermes fires ``pre_api_request`` after prefetch is stamped into the API
        payload and before turn-finalizer persist cleanup. ``post_llm_call`` may
        later see a cleaned user row without the ``api_content`` sidecar.
        Citations that never appear in the request (dropped prefetch, timeout,
        spill, MoA) are not recorded.
        """

        session = str(session_id or self._session_id).strip() or "hermes-session"
        host_turn = str(turn_id or "").strip()
        found = current_turn_injected_citations(request_messages)
        if not found:
            found = current_turn_injected_citations(conversation_history)
        if not found:
            return []
        key = (session, host_turn)
        with self._lock:
            previous = set(self._model_facing_citations.get(key) or [])
            merged = sorted(previous | set(found))
            self._model_facing_citations[key] = merged
            self._model_facing_citations.move_to_end(key)
            while len(self._model_facing_citations) > self._max_prefetch_cache_entries:
                self._model_facing_citations.popitem(last=False)
        return merged

    def _take_model_facing_citations(self, session: str, host_turn: str) -> set[str]:
        with self._lock:
            found = set(self._model_facing_citations.pop((session, host_turn), []) or [])
            if host_turn:
                found |= set(self._model_facing_citations.pop((session, ""), []) or [])
            return found

    def on_pre_llm_call(
        self,
        *,
        user_message: str,
        session_id: str = "",
        turn_id: str = "",
        **kwargs: Any,
    ) -> None:
        """Bind the host turn id; never acknowledge delivery here.

        Hermes runs ``pre_llm_call`` *before* the current turn's memory
        ``prefetch_all`` (agent/turn_context.py), and a prefetch result that
        was merely returned to Hermes can still be dropped (timeout, spill,
        MoA). Delivery is acknowledged in ``on_post_llm_call`` only from
        evidence that the citations reached the model for this turn.
        """

        self._flush_terminal_retries()
        self._start_write_worker()
        del kwargs  # In particular, never iterate conversation_history.
        query = _bounded_text(user_message, 8_000)
        session = str(session_id or self._session_id).strip() or "hermes-session"
        host_turn = str(turn_id or "").strip()
        key = self._prefetch_key(session, query)
        self._effects.pre(session, host_turn, query, host_query=user_message)
        if os.environ.get('EIMEMORY_CAPTURE_INPUT_ORIGIN', '0') == '1':
            from eimemory.adapters.hermes.input_origin import observe_pre
            observe_pre(self, session, host_turn, user_message)
        with self._lock:
            pending = dict(self._pending_proactive.get(key) or {})
            if pending and host_turn:
                pending["host_turn_id"] = host_turn
                self._pending_proactive[key] = pending

    def on_post_llm_call(
        self,
        *,
        user_message: str,
        assistant_message: str,
        session_id: str = "",
        turn_id: str = "",
        injected_citations: Any = None,
        **kwargs: Any,
    ) -> None:
        """Acknowledge proven delivery, close citation feedback, append the turn.

        ``injected_citations`` are the ``pm:`` citations found in the exact
        model-facing bytes of *this* turn's user message (Hermes' api_content
        sidecar or multimodal context part), extracted by the hook bridge.
        A citation the assistant cites from this turn's decision is also proof
        it reached the model, because citations are unique per decision.
        Nothing else counts as delivery.
        """

        self._flush_terminal_retries()
        task_success = kwargs.get("task_success")
        query = _bounded_text(user_message, MAX_TURN_CHARS)
        assistant = _bounded_text(assistant_message, MAX_TURN_CHARS)
        session = str(session_id or self._session_id).strip() or "hermes-session"
        host_turn = str(turn_id or "").strip()
        evidence = _bounded_citations(injected_citations)
        evidence |= self._take_model_facing_citations(session, host_turn)
        cited = set(_PROACTIVE_CITATION.findall(assistant))
        key = self._prefetch_key(session, _bounded_text(user_message, 8_000))
        with self._lock:
            pending = self._pending_proactive.pop(key, None)
            if pending is None and (evidence or cited):
                # The host may normalize the memory query (skill scaffolding,
                # multimodal flattening). Citations are unique per decision,
                # so the one pending decision whose citations appear in this
                # turn's model-facing bytes is the injected one.
                matches = [
                    (pending_key, value)
                    for pending_key, value in self._pending_proactive.items()
                    if str(value.get("session_id") or "") == session
                    and (evidence | cited) & set(value.get("citations") or [])
                ]
                if len(matches) == 1:
                    pending_key, pending = matches[0]
                    self._pending_proactive.pop(pending_key, None)
            if pending is None and not query:
                matches = [
                    (pending_key, value)
                    for pending_key, value in self._pending_proactive.items()
                    if str(value.get("session_id") or "") == session
                ]
                if len(matches) == 1:
                    pending_key, pending = matches[0]
                    self._pending_proactive.pop(pending_key, None)
        if pending and not query:
            query = _bounded_text(pending.get("query"), MAX_TURN_CHARS)
        used_citations = sorted(cited)
        if pending and pending.get("decision_id"):
            offered = set(pending.get("citations") or [])
            delivered = sorted(offered & (evidence | cited))
            used_citations = sorted(cited & set(delivered)) if offered else used_citations
            terminal_params = {
                "channel": "hermes",
                "scope": dict(pending.get("scope") or self._scope),
                "source_ids": list(pending.get("source_ids") or self._source_ids()),
                "session_id": str(pending.get("session_id") or session),
                "turn_id": pending["decision_turn_id"],
                "decision_id": pending["decision_id"],
                "used_citations": used_citations,
                # post_llm_call is not a host-attested task outcome.
                "terminal_outcome": {},
            }
            if delivered:
                ack_params = {key: value for key, value in terminal_params.items()
                              if key not in {"used_citations", "terminal_outcome"}}
                ack_params["injected_citations"] = delivered
                self._retain_delivery(ack_params, terminal_params)
                self._flush_deliveries()
            else:
                terminal = self._safe_call("adapter.proactive_terminal", terminal_params)
                if not self._terminal_call_succeeded(terminal):
                    self._retain_terminal_retries([terminal_params])
        completed_turn = host_turn or str((pending or {}).get("host_turn_id") or "")
        if os.environ.get('EIMEMORY_CAPTURE_INPUT_ORIGIN', '0') == '1':
            from eimemory.adapters.hermes.input_origin import observe_post
            observe_post(self, session, host_turn, user_message, pending)
        self._effects.completed(session, completed_turn, pending, task_success,
                                assistant_message=assistant_message, observed_host_turn_id=host_turn)
        completed_turn = completed_turn or str((pending or {}).get("decision_turn_id") or "")
        if not completed_turn and (query or assistant):
            completed_turn = "hermes-turn-" + sha256(
                f"{session}\0{query}\0{assistant}".encode("utf-8", errors="replace")
            ).hexdigest()[:24]
        if completed_turn and (query or assistant):
            self._safe_call(
                "adapter.proactive_complete_turn",
                {
                    **self._common_params(),
                    "source_ids": self._source_ids(),
                    "session_id": session,
                    "turn_id": completed_turn,
                    "user_summary": query,
                    "assistant_summary": assistant,
                },
            )
        if host_turn:
            self._auto_close_completed_host_turn(session_id=session, turn_id=host_turn)

    def observe_tool_execution(self, *, session_id, turn_id, tool_call_id, result):
        self._effects.tool(session_id, turn_id, tool_call_id, result)

    def on_user_feedback(self, *, session_id, turn_id, rating, event_id):
        """Explicit host feedback only; never parse ratings from assistant prose."""
        return self._effects.rating(session_id, turn_id, rating, event_id)

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "eimemory_recall",
                "description": "Recall authoritative long-term memory from the independent Hermes channel.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "task_type": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "eimemory_remember",
                "description": "Write reusable accepted knowledge to authoritative Hermes long-term memory.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "event_id": {"type": "string"},
                        "memory_type": {"type": "string"},
                        "title": {"type": "string"},
                    },
                    "required": ["text", "event_id"],
                },
            },
            {
                "name": "eimemory_verify_outcome",
                "description": "Close the unique host-verified Hermes turn using its bound release evidence.",
                "parameters": {
                    "type": "object",
                    "properties": {"result": {"type": "string"}},
                    "required": ["result"],
                },
            },
            {
                "name": "eimemory_status",
                "description": "Check Hermes channel scope, authority mode, runtime health, and release binding.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "eimemory_search_l0",
                "description": "Search original conversation evidence (L0). Use when compact L1 recall is not enough. At most 3 calls per turn.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 2},
                    },
                    "required": ["query"],
                },
            },
        ]

    def handle_tool_call(self, tool_name: str, args: Dict[str, Any], **kwargs: Any) -> str:
        del kwargs
        try:
            payload = self._handle_tool_call(tool_name, dict(args or {}))
        except (TypeError, ValueError) as exc:
            payload = {"ok": False, "error": str(exc)}
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def on_memory_write(
        self,
        action: str,
        target: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        normalized_action = str(action or "").strip().lower()
        text = _bounded_text(content, MAX_MEMORY_CHARS)
        if not self._active or not self._write_enabled or normalized_action not in {"add", "replace", "remove"}:
            return
        if normalized_action != "remove" and not text:
            return
        meta = dict(metadata or {})
        event_id = str(meta.get("event_id") or "").strip()
        if not event_id:
            event_id = _memory_write_fallback_event_id(
                source_id="hermes",
                session_id=self._session_id,
                action=normalized_action,
                target=str(target or "memory"),
                content=text,
                old_text=str(meta.get("old_text") or ""),
                target_record_id=str(meta.get("target_record_id") or ""),
                expected_revision=str(meta.get("expected_revision") or ""),
            )
        self._enqueue_write(
            "adapter.mutate_memory",
            {
                **self._common_params(),
                "action": normalized_action,
                "target": str(target or "memory"),
                "source_id": "hermes",
                "content": text,
                "idempotency_key": f"hermes.memory_write:{event_id}",
                "old_text": str(meta.get("old_text") or ""),
                "target_record_id": str(meta.get("target_record_id") or ""),
                "expected_revision": str(meta.get("expected_revision") or ""),
                "provenance": {
                    "write_origin": "hermes.memory_write",
                    **{
                        key: str(meta[key])
                        for key in (
                            "execution_context", "session_id", "parent_session_id", "platform",
                            "tool_name", "task_id", "task_call_id", "tool_call_id",
                        )
                        if isinstance(meta.get(key), str) and str(meta.get(key)).strip()
                    },
                    **({"session_id": self._session_id} if not str(meta.get("session_id") or "").strip() else {}),
                },
            },
        )

    def on_session_end(self, messages: List[Dict[str, Any]]) -> None:
        del messages
        if not self._active or not self._write_enabled:
            return
        self._safe_call(
            "adapter.record_terminal",
            {
                **self._common_params(),
                "end_kind": "session_end",
                "session_id": self._session_id,
                "event_id": f"{self._session_id}:session_end",
                "task_type": "session.lifecycle",
                "success": None,
                "verification": "",
                "result": "Hermes session lifecycle ended",
                "tool_receipts": [],
                "rehearsal": False,
            },
        )

    def on_session_switch(
        self,
        new_session_id: str,
        *,
        parent_session_id: str = "",
        reset: bool = False,
        rewound: bool = False,
        **kwargs: Any,
    ) -> None:
        del parent_session_id
        verify_owner(self._host_binding)
        # Native session rotation preserves the provider owner. A routed agent
        # change must construct another provider, not mutate a live queue's scope.
        if kwargs.get('hermes_home') and str(Path(kwargs['hermes_home']).resolve())!=str(Path(self._hermes_home).resolve()):
            raise ValueError('hermes_session_owner_change_requires_new_provider')
        if kwargs.get('agent_identity') and kwargs['agent_identity'] not in {
                self._identity_context.get('agent_identity'),self._scope['agent_id']}:
            raise ValueError('hermes_session_owner_change_requires_new_provider')
        self._flush_terminal_retries()
        next_session_id = str(new_session_id or "").strip() or self._session_id
        abandoned: list[dict[str, Any]] = []
        with self._lock:
            if next_session_id != self._session_id:
                self._verified_host_turns.clear()
                self._verified_host_turn_overflow = False
                self._l0_search_count = 0
                abandoned.extend(self._take_all_pending_proactive_locked())
                for waiter in self._inflight_prefetch.values():
                    waiter.set()
                self._inflight_prefetch.clear()
                self._inflight_prefetch_results.clear()
                self._inflight_prefetch_waiters.clear()
            self._session_id = next_session_id
            if reset or rewound:
                self._last_turn_summary = ""
                self._l0_search_count = 0
                abandoned.extend(self._take_all_pending_proactive_locked())
        self._close_abandoned_pending(abandoned)

    def bind_verified_host_turn(self, *, session_id: str, turn_id: str) -> bool:
        """Bind one host-attested turn for a later model-requested terminal close."""
        normalized_session = str(session_id or "").strip()
        normalized_turn = str(turn_id or "").strip()
        if not normalized_session or not normalized_turn:
            return False
        with self._lock:
            if normalized_session != self._session_id:
                return False
            # A passed receipt is the certification turn. Drop observation-only
            # placeholders so they cannot make that one turn look ambiguous.
            observed = [
                existing for existing, kind in self._verified_host_turns.items() if kind == "observed"
            ]
            for existing in observed:
                del self._verified_host_turns[existing]
            key = (normalized_session, normalized_turn)
            if key in self._verified_host_turns:
                self._verified_host_turns[key] = "verified"
                self._verified_host_turns.move_to_end(key)
                return True
            if len(self._verified_host_turns) >= MAX_ELIGIBLE_RECEIPTS_PER_RUN:
                self._verified_host_turn_overflow = True
                return False
            self._verified_host_turns[key] = "verified"
            return True

    def bind_observed_host_turn(self, *, session_id: str, turn_id: str) -> bool:
        """Remember the current host-observed round when no passed receipt exists.

        Observation lets verify_outcome close this round. It is not a test
        certification: callers still record ``research.unverified`` unless a
        passed receipt is handed off. A later observation replaces the previous
        one so the bound set stays the single current round.
        """
        normalized_session = str(session_id or "").strip()
        normalized_turn = str(turn_id or "").strip()
        if not normalized_session or not normalized_turn:
            return False
        with self._lock:
            if normalized_session != self._session_id:
                return False
            if any(kind == "verified" for kind in self._verified_host_turns.values()):
                return False
            self._verified_host_turns.clear()
            self._verified_host_turn_overflow = False
            self._verified_host_turns[(normalized_session, normalized_turn)] = "observed"
            return True

    def on_pre_compress(self, messages: List[Dict[str, Any]]) -> str:
        del messages
        with self._lock:
            return self._last_turn_summary

    def on_delegation(self, task: str, result: str, *, child_session_id: str = "", **kwargs: Any) -> None:
        del kwargs
        self.sync_turn(
            f"Delegated task: {_bounded_text(task, MAX_TURN_CHARS)}",
            f"Delegated result: {_bounded_text(result, MAX_TURN_CHARS)}",
            session_id=child_session_id or self._session_id,
        )

    def shutdown(self) -> None:
        self._effects.flush()
        self._flush_terminal_retries()
        with self._lock:
            workers = [self._prefetch_thread, self._write_thread]
        for worker in workers:
            if worker is not None and worker.is_alive():
                worker.join(timeout=20.0)
        deadline = time.monotonic() + 20.0
        while True:
            with self._lock:
                writer = self._write_thread
            remaining = deadline - time.monotonic()
            if writer is None or not writer.is_alive() or remaining <= 0:
                break
            writer.join(timeout=remaining)
        with self._lock:
            if self._prefetch_thread is not None and not self._prefetch_thread.is_alive():
                self._prefetch_thread = None
            if self._write_thread is not None and not self._write_thread.is_alive():
                self._write_thread = None
            abandoned = self._take_all_pending_proactive_locked()
        self._close_abandoned_pending(abandoned)
        self._flush_terminal_retries()

    def get_config_schema(self) -> List[Dict[str, Any]]:
        return [
            {
                "key": "rpc_url",
                "description": "Authenticated eimemory RPC endpoint.",
                "required": False,
                "default": "http://127.0.0.1:8091/",
                "env_var": "EIMEMORY_RPC_URL",
            },
            {
                "key": "rpc_token",
                "description": "Strong eimemory RPC bearer token.",
                "required": True,
                "secret": True,
                "env_var": "EIMEMORY_RPC_TOKEN",
            },
        ]

    def _handle_tool_call(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        common = self._common_params()
        if tool_name == "eimemory_recall":
            expected_sources = getattr(self, "_expected_source_ids", None)
            checked_sources = (self._source_ids() if (self._host_binding or {}).get('topology_digest')
                               else _source_ids_from_env("default"))
            if expected_sources is not None and sorted(expected_sources) != sorted(checked_sources):
                return {"ok": False, "error": "hermes_expected_sources_mismatch"}
            from eimemory.recall.task_queries import task_recall_mode
            query = _required_text(args, "query")
            task_mode = task_recall_mode(query)
            explicit_request, capture_reason = _explicit_request_from_host(self, tool_name, args)
            response = self._safe_call_with(
                self._explicit_recall_client or self._client,
                "adapter.prefetch",
                {
                    **common,
                    "query": query,
                    "task_context": {"source_ids": self._source_ids()},
                    "task_type": str(args.get("task_type") or (f"task.{task_mode}" if task_mode else "research.task")),
                    "limit": max(1, min(50, int(args.get("limit", 8)))),
                    **({"explicit_request": explicit_request} if explicit_request is not None else {}),
                },
            )
            if capture_reason:
                response = {**response, "explicit_capture": {"status": "not_captured", "reason": capture_reason}}
            if getattr(self, "_expected_scope", None) is not None and response.get("ok") is True:
                from eimemory.adapters.runtime.channel import resolve_channel_scope
                result = response.get("result")
                if (not isinstance(result, dict) or result.get("channel") != "hermes"
                        or result.get("scope") != resolve_channel_scope("hermes", self._scope)):
                    rejected = {"ok": False, "error": "hermes_response_scope_mismatch"}
                    observe_recall(self, rejected, operation='explicit_recall')
                    return rejected
            observe_recall(self, response, operation='explicit_recall')
            return response
        if tool_name == "eimemory_search_l0":
            with self._lock:
                if self._l0_search_count >= 3:
                    return {
                        "ok": False,
                        "error": "l0_search_budget_exhausted",
                        "message": "本轮 eimemory_search_l0 已满 3 次，按已有信息回答。",
                    }
                self._l0_search_count += 1
            return self._safe_call(
                "adapter.search_l0",
                {
                    **common,
                    "query": _required_text(args, "query"),
                    "limit": max(1, min(2, int(args.get("limit", 2)))),
                },
            )
        if tool_name == "eimemory_remember":
            return self._safe_call(
                "adapter.remember",
                {
                    **common,
                    "text": _required_text(args, "text")[:MAX_MEMORY_CHARS],
                    "event_id": _required_text(args, "event_id"),
                    "memory_type": str(args.get("memory_type") or "durable_fact"),
                    "title": str(args.get("title") or "Hermes long-term memory"),
                    "force_capture": False,
                },
            )
        if tool_name == "eimemory_verify_outcome":
            with self._lock:
                bindings = tuple(self._verified_host_turns)
                if self._verified_host_turn_overflow or len(bindings) != 1:
                    bound = "overflow" if self._verified_host_turn_overflow else str(len(bindings))
                    raise ValueError(
                        "exactly one unfinalized host-verified Hermes turn is required"
                        f" (bound={bound})"
                    )
                session_id, event_id = bindings[0]
                if session_id != self._session_id:
                    raise ValueError("terminal identity does not match the active Hermes session")
            return self._close_host_turn(
                session_id=session_id,
                event_id=event_id,
                result=str(args.get("result") or ""),
                common=common,
            )
        if tool_name == "eimemory_status":
            status = self._safe_call("adapter.status", common)
            with self._lock:
                automatic_prefetch = {
                    "blocked": bool(self._automatic_prefetch_blocked_reason),
                    "blocked_reason": self._automatic_prefetch_blocked_reason,
                    "blocked_count": self._automatic_prefetch_blocked_count,
                }
                retry_evidence = {
                    "pending_count": len(self._terminal_retry_evidence),
                    "overflow_count": self._terminal_retry_overflow_count,
                    "total_count": self._terminal_retry_total_count,
                    "evicted_count": self._terminal_retry_evicted_count,
                    "chain_digest": self._terminal_retry_chain_digest,
                    "recovered_count": self._terminal_retry_recovered_count,
                    "persisted": bool(
                        self._terminal_retry_ledger_path is not None
                        and not self._terminal_retry_persist_error
                        and self._terminal_retry_ledger_path.is_file()
                    ),
                    "persist_error": self._terminal_retry_persist_error,
                }
            return {
                **status,
                "adapter_local": {
                    "identity": self.identity_diagnostics(),
                    "dropped_writes": self.dropped_write_count,
                    "prefetch_cache_entries": self.prefetch_cache_size,
                    "automatic_prefetch": automatic_prefetch,
                    "pending_terminal_retries": self.pending_terminal_retry_count,
                    "terminal_retry_evidence": retry_evidence,
                    "effect_signals": self._effects.status(),
                    "background_workers": self.background_worker_count,
                    "handoff_outbox": self._outbox.status() if self._outbox else {"durable": False},
                    "handoff_error": self._handoff_error,
                },
            }
        raise ValueError(f"unknown eimemory tool: {tool_name!r}")

    def identity_diagnostics(self) -> dict[str, Any]:
        from eimemory.adapters.runtime.channel import resolve_channel_scope
        context = getattr(self, "_identity_context", {})
        overrides = {}
        for field, host_key in (("agent_id", "agent_identity"), ("workspace_id", "agent_workspace"), ("user_id", "user_id")):
            requested = context.get(host_key, "")
            if requested and requested not in {"default", "hermes"} and requested != self._scope[field]:
                overrides[field] = {"requested": requested, "effective": self._scope[field]}
        return {"channel": "hermes", "effective_scope": resolve_channel_scope("hermes", self._scope),
                "source_ids": self._source_ids(), "context_overrides": overrides,
                "profile_binding":{key:value for key,value in (self._host_binding or {}).items()
                    if key in {'native','profile_name','hermes_home','topology_digest',
                               'binding_kind','natural_sample_eligible'}},
                "expected_scope_checked": getattr(self, "_expected_scope", None) is not None,
                "expected_sources_checked": getattr(self, "_expected_source_ids", None) is not None,
                "process_import_path": __file__}

    def _close_host_turn(
        self,
        *,
        session_id: str,
        event_id: str,
        result: str,
        common: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Record ``hermes.task_end`` for one bound host turn.

        Status and task type are derived by the runtime from the exact
        host-attested receipts handed off for this session/run; caller text
        is diagnostic only.
        """
        receipt_ids = (
            self._receipt_handoff.list_ids(
                channel="hermes",
                scope=self._scope,
                session_id=session_id,
                run_id=event_id,
            )
            if self._receipt_handoff is not None
            else []
        )
        terminal = self._safe_call(
            "adapter.record_terminal",
            {
                **(common if common is not None else self._common_params()),
                "end_kind": "task_end",
                "session_id": session_id,
                "event_id": event_id,
                # Model-provided claims are diagnostic only. The runtime
                # derives terminal status and task type from exact receipts.
                "task_type": "research.unverified",
                "success": None,
                "verification": "",
                "result": str(result or "")[:2_000],
                "tool_receipts": [],
                "receipt_ids": receipt_ids,
                "rehearsal": False,
            },
        )
        terminal_result = terminal.get("result") if isinstance(terminal, dict) else None
        if (
            terminal.get("ok") is True
            and isinstance(terminal_result, dict)
            and terminal_result.get("ok") is True
            and self._receipt_handoff is not None
        ):
            self._receipt_handoff.clear_exact(
                channel="hermes",
                scope=self._scope,
                session_id=session_id,
                run_id=event_id,
                receipt_ids=receipt_ids,
            )
            with self._lock:
                self._verified_host_turns.pop((session_id, event_id), None)
        return terminal

    def _auto_close_completed_host_turn(self, *, session_id: str, turn_id: str) -> bool:
        """Producer for real ``hermes.task_end``: Hermes finished this turn.

        Hermes fires ``post_llm_call`` once per turn after the tool loop, and
        only for a non-interrupted turn with a final response. A terminal is
        produced only when that exact turn holds a *verified* binding, i.e. a
        passed host-attested tool receipt from ``hermes.post_tool_call``.
        Observation-only turns and turns without a host turn id produce
        nothing. Disable with ``EIMEMORY_HERMES_AUTO_TASK_END=0``.
        """
        if not _auto_task_end_enabled() or not self._active or not self._write_enabled:
            return False
        normalized_session = str(session_id or "").strip()
        normalized_turn = str(turn_id or "").strip()
        if not normalized_session or not normalized_turn:
            return False
        key = (normalized_session, normalized_turn)
        with self._lock:
            if (
                self._verified_host_turn_overflow
                or normalized_session != self._session_id
                or self._verified_host_turns.get(key) != "verified"
            ):
                return False
            common = self._common_params()

        handoff = self._receipt_handoff
        if handoff is None:
            return False

        def _close() -> None:
            try:
                # Only a turn with handed-off passed receipts is a verified
                # completion; anything else would be a diagnostic terminal.
                if not handoff.list_ids(
                    channel="hermes",
                    scope=self._scope,
                    session_id=normalized_session,
                    run_id=normalized_turn,
                ):
                    return
                self._close_host_turn(
                    session_id=normalized_session,
                    event_id=normalized_turn,
                    result="Hermes turn completed (host post_llm_call after tool loop)",
                    common=common,
                )
            except Exception:
                logger.debug("eimemory automatic Hermes task_end failed", exc_info=True)

        worker = spawn_owned_thread(target=_close, daemon=True, name="eimemory-hermes-task-end")
        self._auto_task_end_thread = worker
        worker.start()
        return True

    def _common_params(self) -> dict[str, Any]:
        verify_owner(self._host_binding)
        params={"channel": "hermes", "scope": dict(self._scope)}
        if (self._host_binding or {}).get('topology_digest'):
            params['runtime_profile_binding']={key:self._host_binding[key] for key in
                ('profile_name','hermes_home','topology_digest','binding_kind','natural_sample_eligible')}
        return params

    def _source_ids(self) -> list[str]:
        return list(self._profile_source_ids) if self._profile_source_ids is not None else _source_ids_from_env('default')

    @staticmethod
    def _host_window_allows_fallback(started: float) -> bool:
        """A second recall only helps if it can finish inside Hermes' window."""
        from eimemory.core.budgets import proactive_host_window_seconds

        window = proactive_host_window_seconds("hermes")
        if not window:
            return True
        return window - (time.monotonic() - started) >= MIN_HOST_FALLBACK_SECONDS

    def _safe_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return self._safe_call_with(self._client, method, params)

    def _safe_call_with(self, client: Any, method: str, params: dict[str, Any],
                        *, metadata_deadline: float | None = None) -> dict[str, Any]:
        try:
            verify_owner(self._host_binding)
            if getattr(client,'_eimemory_profile_rpc',False):
                configuration=rpc_configuration()
                # Workers may overlap a native secret-scope rotation. Keep
                # per-call credentials local while sharing the circuit state.
                client=copy(client)
                client.base_url=configuration['base_url']
                client.auth_token=configuration['auth_token']
            if method == "adapter.proactive_delivery_metadata":
                from math import isfinite
                # Only this known implementation applies timeout_seconds to
                # safe_urlopen. Custom transports cannot assert a time bound.
                if (type(client) is not AgentRuntimeRPCClient
                        or type(metadata_deadline) not in (int, float) or not isfinite(metadata_deadline)):
                    raise ValueError("bounded metadata transport required")
                metadata_started = time.monotonic()
                remaining = metadata_deadline - metadata_started
                timeout = client.timeout_seconds
                if (type(timeout) not in (int, float) or not isfinite(timeout)
                        or min(timeout, remaining) < 0.01):
                    raise ValueError("metadata deadline exhausted")
                client = copy(client)
                client.timeout_seconds = min(timeout, remaining)
                call_deadline = min(metadata_deadline, metadata_started + client.timeout_seconds)
                params = {**params, "remaining_budget_seconds": min(3.0, client.timeout_seconds)}
            result = client.call_or_bypass(method, params)
            if method == "adapter.proactive_delivery_metadata" and time.monotonic() >= call_deadline:
                raise TimeoutError("metadata deadline exhausted")
        except Exception:
            return {"ok": False, "bypassed": True, "error": "adapter_unavailable", "result": None}
        return result if isinstance(result, dict) else {
            "ok": False,
            "bypassed": True,
            "error": "adapter_unavailable",
            "result": None,
        }

    def _fetch_context(self, query: str, *, session_id: str = "") -> str:
        started = time.monotonic()
        session = str(session_id or self._session_id).strip() or "hermes-session"
        source_ids = self._source_ids()
        key = self._prefetch_key(session, query)
        abandoned: list[dict[str, Any]] = []
        with self._lock:
            pending = self._pending_proactive.get(key)
            if pending is None:
                from eimemory.contracts.recall_boundary import bounded_deadline
                from eimemory.core.budgets import proactive_host_window_seconds
                from eimemory.recall.raw_citation import pin_deadline
                deadline = pin_deadline({"_recall_deadline_monotonic": bounded_deadline(None, started=started)})
                window = proactive_host_window_seconds("hermes")
                if window:
                    deadline = min(deadline, started + window)
                # Keep the attempt identity through RPC retries, then discard it
                # with the existing terminal/session lifecycle. A later real
                # turn can ask the same question without replaying old feedback.
                pending = {
                    "decision_turn_id": "hermes-query-" + uuid4().hex[:24],
                    "query": query,
                    "session_id": session,
                    "scope": dict(self._scope),
                    "source_ids": list(source_ids),
                    "raw_delivery_deadline": deadline,
                }
                self._pending_proactive[key] = pending
            decision_turn_id = pending["decision_turn_id"]
            self._pending_proactive.move_to_end(key)
            while len(self._pending_proactive) > self._max_prefetch_cache_entries:
                _dropped_key, dropped = self._pending_proactive.popitem(last=False)
                abandoned.append(dict(dropped))
        self._close_abandoned_pending(abandoned)
        result = self._safe_call_with(
            self._proactive_client or self._client,
            "adapter.proactive_prefetch",
            {
                **self._common_params(),
                "source_ids": source_ids,
                "session_id": session,
                "turn_id": decision_turn_id,
                "query": query,
                "task_type": "research.task",
            },
        )
        if result.get("ok") is not True or not isinstance(result.get("result"), dict):
            observe_recall(self, result, operation='prefetch', session_id=session)
            return ""
        payload = result["result"]
        observed_response = result
        from eimemory.adapters.runtime.channel import resolve_channel_scope
        from eimemory.recall.raw_citation import consume_sidecar
        expected_authority = None
        # This belongs to the original pending attempt, not this retry or RPC.
        metadata_deadline = pending.get("raw_delivery_deadline", 0.0)
        if (payload.get("ok") is True and not payload.get("bypassed") and not payload.get("control_cohort")
                and payload.get("release_bound") and payload.get("decision_id") and payload.get("items")
                and isinstance(payload.get("raw_citation_context"), str) and payload["raw_citation_context"]):
            # Independently read current policy/release before every acceptance,
            # including the first. Only pending request values enter this call.
            # Never reuse an earlier expectation when this metadata read fails.
            try:
                metadata = {"ok": False}
                if metadata_deadline - time.monotonic() >= 0.01:
                    metadata = self._safe_call_with(self._proactive_client or self._client,
                        "adapter.proactive_delivery_metadata", {**self._common_params(),
                            "scope": dict(pending["scope"]), "source_ids": list(pending["source_ids"]),
                            "session_id": pending["session_id"], "turn_id": pending["decision_turn_id"],
                            "query": pending["query"], "task_type": "research.task"},
                        metadata_deadline=metadata_deadline)
            except Exception:
                # Metadata/preflight failure withholds only the optional RAW.
                metadata = {"ok": False}
            value = metadata.get("result")
            if (time.monotonic() < metadata_deadline and metadata.get("ok") is True
                    and isinstance(value, dict) and value.get("ok") is True):
                if isinstance(value.get("expectation"), dict):
                    expected_authority = dict(value["expectation"])
            with self._lock:
                current = self._pending_proactive.get(key)
                if time.monotonic() >= metadata_deadline:
                    expected_authority = None
                if current is not None and current["decision_turn_id"] == decision_turn_id:
                    current["raw_delivery_authority"] = expected_authority
                else:
                    expected_authority = None
        if time.monotonic() >= metadata_deadline:
            expected_authority = None
            with self._lock:
                pending["raw_delivery_authority"] = None
        delivered_context = consume_sidecar(payload, query=pending["query"],
            scope=resolve_channel_scope("hermes", pending["scope"]), sources=pending["source_ids"],
            session_id=pending["session_id"], turn_id=pending["decision_turn_id"], task_type="research.task",
            max_chars=MAX_PREFETCH_CONTEXT_CHARS, expected_authority=expected_authority)
        context = _bounded_text(delivered_context, MAX_PREFETCH_CONTEXT_CHARS)
        decision_id = _bounded_text(payload.get("decision_id"), 200)
        # A successful proactive policy bypass is not evidence that no
        # authoritative channel memory exists.  Hermes has no separate base
        # recall stage like OpenClaw, so without this bounded fallback the
        # automatic integration becomes nondeterministically write-only.
        # Transport/operation failures remain fail-closed: fallback is allowed
        # only for an explicit successful policy bypass.
        if (not context and payload.get("ok") is True and payload.get("bypassed") is True
                and self._host_window_allows_fallback(started)):
            fallback = self._safe_call(
                "adapter.prefetch",
                {
                    **self._common_params(),
                    "query": query,
                    "task_context": {"source_ids": source_ids},
                    "task_type": "research.task",
                    "limit": 8,
                },
            )
            fallback_payload = fallback.get("result")
            if (
                fallback.get("ok") is True
                and isinstance(fallback_payload, dict)
                and fallback_payload.get("ok") is True
            ):
                context = _bounded_text(
                    fallback_payload.get("context"),
                    MAX_PREFETCH_CONTEXT_CHARS,
                )
                observed_response = fallback
        # Empty retrievals still have a server-owned decision to close. Keeping
        # its identity does not claim any citation was injected or task passed.
        if decision_id:
            resolved = {
                **pending,
                "decision_id": decision_id,
                "acceptance_generated": payload.get("acceptance_generated") is True,
                # Only the original decision's rendered L1 can be acknowledged
                # under its pm: receipt. RAW is a separately validated sidecar.
                "citations": sorted(set(_PROACTIVE_CITATION.findall(str(payload.get("context") or "")))),
            }
            abandoned = []
            with self._lock:
                current = self._pending_proactive.get(key)
                if current is not None and current["decision_turn_id"] == decision_turn_id:
                    current.update(resolved)
                else:
                    # Eviction or a host lifecycle boundary removed this turn
                    # while the request ran; retain the existing cleanup path.
                    abandoned.append(resolved)
            self._close_abandoned_pending(abandoned)
        observe_recall(self, observed_response, operation='prefetch', session_id=session,
                       delivered_context=context)
        return context

    def _prefetch_worker(self, key: tuple[str, ...], query: str, session_id: str) -> None:
        while True:
            try:
                context = self._fetch_context(query, session_id=session_id)
                with self._lock:
                    self._inflight_prefetch_results[key] = context
            except Exception as exc:  # noqa: BLE001 - keep the bounded worker alive
                logger.debug(
                    "Hermes eimemory prefetch failed type=%s",
                    type(exc).__name__,
                )
            finally:
                self._complete_prefetch(key, background=True)
            with self._lock:
                pending = self._pending_prefetch
                self._pending_prefetch = None
                if pending is not None:
                    key, query, session_id = pending
                    continue
                self._prefetch_thread = None
                return

    def _complete_prefetch(self, key: tuple[str, ...], *, background: bool = False) -> None:
        abandoned: dict[str, Any] = {}
        with self._lock:
            waiter = self._inflight_prefetch.get(key)
            if self._inflight_prefetch_waiters.get(key, 0) <= 0:
                self._inflight_prefetch.pop(key, None)
                self._inflight_prefetch_results.pop(key, None)
                self._inflight_prefetch_waiters.pop(key, None)
                if background:
                    abandoned = dict(self._pending_proactive.pop(key, None) or {})
            if waiter is not None:
                waiter.set()
        self._close_abandoned_pending([abandoned] if abandoned else [])

    def _take_all_pending_proactive_locked(self) -> list[dict[str, Any]]:
        abandoned = [dict(item) for item in self._pending_proactive.values()]
        self._pending_proactive.clear()
        return abandoned

    def _close_abandoned_pending(self, abandoned: List[Mapping[str, Any]]) -> None:
        """Terminalize every decision removed before a host can acknowledge it."""

        failed: list[dict[str, Any]] = []
        for pending in abandoned[: self._max_prefetch_cache_entries]:
            decision_id = str(pending.get("decision_id") or "")
            turn_id = str(pending.get("decision_turn_id") or "")
            if not decision_id or not turn_id:
                continue
            params = {
                "channel": "hermes",
                "scope": dict(pending.get("scope") or self._scope),
                "source_ids": list(pending.get("source_ids") or ["default"]),
                "session_id": str(pending.get("session_id") or self._session_id),
                "turn_id": turn_id,
                "decision_id": decision_id,
                "used_citations": [],
                "terminal_outcome": {},
            }
            result = self._safe_call(
                "adapter.proactive_terminal",
                params,
            )
            if self._terminal_call_succeeded(result):
                continue
            # A contract rejection will not succeed on a later retry. Drop it
            # here so an abandoned turn cannot refill the ledger forever.
            if not self._terminal_retry_permanently_rejected(result):
                failed.append(params)
        if failed:
            self._retain_terminal_retries(failed)

    def _retain_terminal_retries(self, entries: List[Mapping[str, Any]]) -> None:
        with self._lock:
            changed = False
            for raw in entries:
                if not self._valid_terminal_retry(raw):
                    continue
                params = dict(raw)
                key = self._terminal_retry_key(params)
                if key in self._terminal_retry_evidence:
                    continue
                self._terminal_retry_evidence[key] = params
                self._terminal_retry_total_count += 1
                self._terminal_retry_chain_digest = sha256(
                    f"{self._terminal_retry_chain_digest}\0{key}".encode("ascii")
                ).hexdigest()
                changed = True
                if len(self._pending_terminal_retries) >= self._max_terminal_retries:
                    self._terminal_retry_overflow_count += 1
                    logger.warning(
                        "Hermes proactive terminal retry overflow decision_id=%s",
                        str(params.get("decision_id") or "")[:200],
                    )
                else:
                    self._pending_terminal_retries[key] = params
                while len(self._terminal_retry_evidence) > self._max_terminal_retry_evidence:
                    evicted_key, _evicted = self._terminal_retry_evidence.popitem(last=False)
                    self._pending_terminal_retries.pop(evicted_key, None)
                    self._terminal_retry_evicted_count += 1
            if changed:
                self._persist_terminal_retry_evidence_locked()

    def _prefetch_handoff_ready(self) -> bool:
        """Keep the delivery gate strict and make skipped automatic reads visible."""

        ready = self._flush_terminal_retries()
        reason = ""
        if not ready:
            # Only inspect bounded, typed local state. Queries, citations,
            # identities and private paths never enter this diagnostic/log.
            status = self._outbox.status() if self._outbox is not None else {}
            if status.get("error"):
                reason = "outbox_unavailable"
            elif status.get("pending_deliveries"):
                reason = "delivery_pending"
            else:
                with self._lock:
                    reason = ("terminal_pending" if self._terminal_retry_evidence
                              else "handoff_pending")
        with self._lock:
            previous = self._automatic_prefetch_blocked_reason
            self._automatic_prefetch_blocked_reason = reason
            if reason:
                self._automatic_prefetch_blocked_count = min(
                    1_000_000_000, self._automatic_prefetch_blocked_count + 1,
                )
            count = self._automatic_prefetch_blocked_count
        if reason != previous:
            logger.warning(
                "Hermes automatic prefetch handoff state=%s blocked_count=%s",
                reason or "recovered", count,
            )
        return ready

    def _flush_terminal_retries(self) -> bool:
        deliveries_complete = self._flush_deliveries()
        with self._terminal_retry_flush_lock:
            while True:
                with self._lock:
                    self._promote_terminal_retry_evidence_locked()
                    pending = [
                        (key, dict(params))
                        for key, params in self._pending_terminal_retries.items()
                    ]
                    if not pending:
                        return not self._terminal_retry_evidence and deliveries_complete
                succeeded: list[tuple[str, dict[str, Any]]] = []
                rejected: list[tuple[str, dict[str, Any]]] = []
                for key, params in pending:
                    result = self._safe_call("adapter.proactive_terminal", params)
                    if self._terminal_call_succeeded(result):
                        succeeded.append((key, params))
                    elif self._terminal_retry_permanently_rejected(result):
                        rejected.append((key, params))
                if not succeeded and not rejected:
                    return False
                with self._lock:
                    changed = False
                    for key, params in (*succeeded, *rejected):
                        if self._pending_terminal_retries.get(key) == params:
                            self._pending_terminal_retries.pop(key, None)
                        if self._terminal_retry_evidence.get(key) == params:
                            self._terminal_retry_evidence.pop(key, None)
                            changed = True
                    if changed:
                        self._persist_terminal_retry_evidence_locked()

    def _promote_terminal_retry_evidence_locked(self) -> None:
        for key, params in self._terminal_retry_evidence.items():
            if len(self._pending_terminal_retries) >= self._max_terminal_retries:
                return
            if key not in self._pending_terminal_retries:
                self._pending_terminal_retries[key] = dict(params)

    def _configure_terminal_retry_ledger_locked(self, hermes_home: str) -> None:
        if not hermes_home:
            return
        path = Path(hermes_home) / "logs" / "eimemory-terminal-retries.json"
        if self._terminal_retry_ledger_path == path:
            return
        self._terminal_retry_ledger_path = path
        self._terminal_retry_persist_error = ""
        self._load_terminal_retry_evidence_locked()

    def _load_terminal_retry_evidence_locked(self) -> None:
        path = self._terminal_retry_ledger_path
        if path is None or not path.exists():
            return
        try:
            if path.is_symlink():
                raise OSError("retry ledger must not be a symlink")
            if path.stat().st_size > 1_000_000:
                raise ValueError("retry ledger exceeds size limit")
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, Mapping) or payload.get("schema_version") != 1:
                raise ValueError("unsupported retry ledger schema")
            entries = payload.get("entries")
            if not isinstance(entries, list):
                raise ValueError("invalid retry ledger entries")
            recovered = 0
            for item in entries[: self._max_terminal_retry_evidence]:
                if not isinstance(item, Mapping):
                    continue
                params = item.get("params")
                if not self._valid_terminal_retry(params):
                    continue
                normalized = dict(params)
                key = self._terminal_retry_key(normalized)
                if item.get("key") != key or key in self._terminal_retry_evidence:
                    continue
                self._terminal_retry_evidence[key] = normalized
                recovered += 1
            self._terminal_retry_recovered_count = recovered
            self._terminal_retry_total_count = max(
                recovered,
                self._bounded_nonnegative_int(payload.get("total_count")),
            )
            self._terminal_retry_overflow_count = self._bounded_nonnegative_int(
                payload.get("overflow_count")
            )
            self._terminal_retry_evicted_count = self._bounded_nonnegative_int(
                payload.get("evicted_count")
            )
            chain = str(payload.get("chain_digest") or "")
            self._terminal_retry_chain_digest = (
                chain.lower() if re.fullmatch(r"[0-9a-fA-F]{64}", chain) else "0" * 64
            )
            self._promote_terminal_retry_evidence_locked()
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self._terminal_retry_persist_error = type(exc).__name__
            logger.warning("Hermes terminal retry ledger load failed type=%s", type(exc).__name__)

    def _persist_terminal_retry_evidence_locked(self) -> None:
        path = self._terminal_retry_ledger_path
        if path is None:
            return
        temp_path: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.is_symlink():
                raise OSError("retry ledger must not be a symlink")
            payload = {
                "schema_version": 1,
                "total_count": self._terminal_retry_total_count,
                "overflow_count": self._terminal_retry_overflow_count,
                "evicted_count": self._terminal_retry_evicted_count,
                "chain_digest": self._terminal_retry_chain_digest,
                "entries": [
                    {"key": key, "params": params}
                    for key, params in self._terminal_retry_evidence.items()
                ],
            }
            temp_path = path.with_name(
                f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            serialized = json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            descriptor = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(serialized)
                    stream.flush()
                    os.fsync(stream.fileno())
            except BaseException:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                raise
            os.replace(temp_path, path)
            if os.name != "nt":
                os.chmod(path, 0o600)
            self._terminal_retry_persist_error = ""
        except (OSError, ValueError, TypeError) as exc:
            self._terminal_retry_persist_error = type(exc).__name__
            logger.warning("Hermes terminal retry ledger persist failed type=%s", type(exc).__name__)
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _bounded_nonnegative_int(raw: Any) -> int:
        if isinstance(raw, bool) or not isinstance(raw, int):
            return 0
        return max(0, min(raw, 1_000_000_000))

    @staticmethod
    def _terminal_retry_key(params: Mapping[str, Any]) -> str:
        canonical = json.dumps(dict(params), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256(canonical.encode("utf-8", errors="replace")).hexdigest()

    @staticmethod
    def _valid_terminal_retry(raw: Any) -> bool:
        if not isinstance(raw, Mapping):
            return False
        return (
            raw.get("channel") == "hermes"
            and isinstance(raw.get("scope"), Mapping)
            and isinstance(raw.get("source_ids"), list)
            and all(isinstance(item, str) and item for item in raw.get("source_ids", []))
            and all(
                isinstance(raw.get(key), str) and bool(str(raw.get(key)).strip())
                for key in ("session_id", "turn_id", "decision_id")
            )
            and isinstance(raw.get("used_citations"), list)
            and all(
                isinstance(item, str) and bool(_PROACTIVE_CITATION.fullmatch(item))
                for item in raw.get("used_citations", [])
            )
            and raw.get("terminal_outcome") == {}
        )

    @staticmethod
    def _terminal_call_succeeded(result: Mapping[str, Any]) -> bool:
        if result.get("ok") is not True:
            return False
        nested = result.get("result")
        return not isinstance(nested, Mapping) or nested.get("ok") is not False

    @staticmethod
    def _terminal_retry_permanently_rejected(result: Mapping[str, Any]) -> bool:
        diagnostic = result.get("diagnostic")
        if not isinstance(diagnostic, Mapping):
            return False
        # HTTP 400 is the RPC server's contract answer, including a body that
        # carries no allowlisted error token. The same payload will not succeed
        # on a later retry, so it must leave the ledger.
        return diagnostic.get("http_status") == 400

    def _consume_prefetch_result(self, key: tuple[str, ...]) -> str:
        with self._lock:
            context = self._inflight_prefetch_results.get(key, "")
            remaining = max(0, self._inflight_prefetch_waiters.get(key, 1) - 1)
            if remaining:
                self._inflight_prefetch_waiters[key] = remaining
            else:
                self._inflight_prefetch.pop(key, None)
                self._inflight_prefetch_results.pop(key, None)
                self._inflight_prefetch_waiters.pop(key, None)
            return context

    def _abandon_prefetch_wait(self, key: tuple[str, ...]) -> None:
        with self._lock:
            remaining = max(0, self._inflight_prefetch_waiters.get(key, 1) - 1)
            self._inflight_prefetch_waiters[key] = remaining

    def _prefetch_key(self, session_id: str, query: str) -> tuple[str, ...]:
        return (
            "hermes",
            str(self._scope.get("tenant_id") or ""),
            str(self._scope.get("agent_id") or ""),
            str(self._scope.get("workspace_id") or ""),
            str(self._scope.get("user_id") or ""),
            *tuple(self._source_ids()),
            str(session_id or ""),
            str(query or ""),
        )

    def _enqueue_write(self, method: str, params: dict[str, Any]) -> None:
        outbox = self._outbox
        if outbox is None:
            self._handoff_error = "outbox_unconfigured"
            return
        identity = (params.get("session_id"), params.get("turn_id")) if method == "adapter.sync_turn" else params.get("idempotency_key")
        key = outbox_digest([method, params.get("scope"), identity])
        try:
            outbox.put(key, "write", {"method": method, "params": params})
            self._handoff_error = ""
        except (OSError, ValueError, TypeError):
            self._handoff_error = "capture_handoff_not_retained"
            with self._lock:
                self._dropped_write_count += 1
            return
        self._start_write_worker()

    def _start_write_worker(self) -> None:
        outbox = self._outbox
        if outbox is None or not self._active or not self._write_enabled:
            return
        try:
            if not outbox.entries("write"):
                return
        except (OSError, ValueError, TypeError):
            self._handoff_error = "capture_outbox_unavailable"
            return
        with self._lock:
            if self._write_thread is not None and self._write_thread.is_alive():
                return
            worker = spawn_owned_thread(
                target=self._write_worker,
                args=(outbox, self._client),
                daemon=True,
                name="eimemory-hermes-writer",
            )
            self._write_thread = worker
            worker.start()

    @staticmethod
    def _handoff_succeeded(result: Mapping[str, Any]) -> bool:
        nested = result.get("result")
        return (result.get("ok") is True and result.get("bypassed") is not True
                and isinstance(nested, Mapping) and nested.get("ok") is True
                and nested.get("bypassed") is not True)

    @staticmethod
    def _handoff_rejected(result: Mapping[str, Any]) -> bool:
        diagnostic = result.get("diagnostic")
        if isinstance(diagnostic, Mapping) and diagnostic.get("http_status") in {400, 401, 403, 404, 409, 422}:
            return True
        nested = result.get("result")
        return isinstance(nested, Mapping) and (
            nested.get("create_blocked") is True
            or nested.get("error") in {"proactive_namespace_mismatch", "proactive_injection_set_mismatch", "proactive_injection_state_mismatch",
                                       "mutation_stale_revision", "mutation_target_not_found"})

    def _write_worker(self, outbox: HermesOutbox, client: Any) -> None:
        attempted: set[str] = set()
        owned = False
        retry_blocked = False
        try:
            with outbox.consumer() as owned:
                if not owned:
                    return
                # One attempt per event per worker invocation. New hooks or
                # initialization retry pending work, without a hot retry loop.
                while len(attempted) < 128:
                    entries = [(key, entry) for key, entry in outbox.entries("write")
                               if key not in attempted]
                    if not entries:
                        return
                    key, entry = entries[0]
                    attempted.add(key)
                    payload = entry["payload"]
                    method, params = payload.get("method"), payload.get("params")
                    if (method not in {"adapter.sync_turn", "adapter.mutate_memory"}
                            or not isinstance(params, dict) or params.get("channel") != "hermes"
                            or params.get("scope") != outbox.namespace["scope"]):
                        outbox.update(key, outcome="rejected", error="handoff_namespace_invalid")
                        continue
                    result = self._safe_call_with(client, method, params)
                    if self._handoff_succeeded(result):
                        outbox.update(key, outcome="completed")
                    else:
                        rejected = self._handoff_rejected(result)
                        outbox.update(key, outcome="rejected" if rejected else "retry",
                                      error="capture_rejected" if rejected else "capture_transport_unconfirmed")
                        if not rejected:
                            # Preserve capture order across an outage: a later
                            # event must not overtake the unconfirmed predecessor.
                            retry_blocked = True
                            return
        except (OSError, ValueError, TypeError):
            # A durable-state failure may follow a committed RPC. Wait for a
            # later host hook to retry it; starting a successor for a second
            # queued entry would repeatedly replay this first entry.
            retry_blocked = True
            self._handoff_error = "capture_outbox_unavailable"
        finally:
            with self._lock:
                if self._write_thread is threading.current_thread():
                    self._write_thread = None
            # An enqueue can race the last empty snapshot while this worker
            # still appears alive. Start a successor only for unattempted work,
            # never immediately retry a failed event in a busy loop.
            try:
                if owned and not retry_blocked and outbox is self._outbox and any(key not in attempted for key, _ in outbox.entries("write")):
                    self._start_write_worker()
            except (OSError, ValueError, TypeError):
                self._handoff_error = "capture_outbox_unavailable"

    def _retain_delivery(self, ack: dict[str, Any], terminal: dict[str, Any]) -> None:
        if self._outbox is None:
            self._handoff_error = "delivery_outbox_unconfigured"
            return
        key = outbox_digest(["delivery", ack])
        try:
            self._outbox.put(key, "delivery", {"ack": ack, "terminal": terminal})
            self._handoff_error = ""
        except (OSError, ValueError, TypeError):
            self._handoff_error = "delivery_handoff_not_retained"

    def _flush_deliveries(self) -> bool:
        outbox = self._outbox
        if outbox is None or outbox.path is None:
            # Reads may remain available. Capture/delivery put() refuses the
            # absent durable directory and reports the unretained handoff.
            return True
        try:
            entries = outbox.entries("delivery")
            if not entries:
                return True
            with outbox.consumer() as owned:
                if not owned:
                    return False
                for key, entry in outbox.entries("delivery")[:16]:
                    ack, terminal = entry["payload"].get("ack"), entry["payload"].get("terminal")
                    if not self._valid_delivery(ack, terminal, outbox):
                        outbox.update(key, outcome="rejected", error="delivery_namespace_invalid")
                        continue
                    if entry["stage"] == 0:
                        result = self._safe_call("adapter.proactive_ack", ack)
                        if not self._handoff_succeeded(result):
                            rejected = self._handoff_rejected(result)
                            outbox.update(key, outcome="rejected" if rejected else "retry",
                                          error="ack_rejected" if rejected else "ack_unconfirmed")
                            continue
                        # Store the confirmed ACK before feedback/terminal.
                        # A response lost after commit retries this same ACK.
                        outbox.update(key, stage=1)
                    result = self._safe_call("adapter.proactive_terminal", terminal)
                    if self._handoff_succeeded(result):
                        outbox.update(key, outcome="completed")
                    else:
                        rejected = self._handoff_rejected(result)
                        outbox.update(key, outcome="rejected" if rejected else "retry",
                                      error="terminal_rejected" if rejected else "terminal_unconfirmed")
            return not outbox.entries("delivery")
        except (OSError, ValueError, TypeError):
            self._handoff_error = "delivery_outbox_unavailable"
            return False

    def _valid_delivery(self, ack: Any, terminal: Any, outbox: HermesOutbox) -> bool:
        if not isinstance(ack, dict) or not self._valid_terminal_retry(terminal):
            return False
        fields = ("channel", "scope", "source_ids", "session_id", "turn_id", "decision_id")
        if any(ack.get(key) != terminal.get(key) for key in fields):
            return False
        if (ack.get("scope") != outbox.namespace["scope"]
                or ack.get("source_ids") != outbox.namespace["source_ids"]):
            return False
        citations = ack.get("injected_citations")
        return (isinstance(citations, list) and 0 < len(citations) <= 64
                and all(isinstance(value, str) and _PROACTIVE_CITATION.fullmatch(value) for value in citations)
                and set(terminal["used_citations"]).issubset(citations))

    @staticmethod
    def _scope_from_context(context: Mapping[str, Any]) -> dict[str, str]:
        # Native named profiles own their identity. Only a default/placeholder
        # host label uses the deployment identity compatibility fallback.
        from eimemory.identity import HONGTU_AGENT_ID, HONGTU_WORKSPACE_ID

        host_labels = {"", "default", "hermes"}
        host_agent = str(context.get("agent_identity") or "").strip()
        host_workspace = str(context.get("agent_workspace") or "").strip()
        return {
            "tenant_id": os.getenv("EIMEMORY_TENANT_ID", "default").strip() or "default",
            "agent_id": (
                (host_agent if host_agent not in host_labels else "")
                or os.getenv("EIMEMORY_AGENT_ID", "").strip()
                or os.getenv("EIMEMORY_DEPLOY_SCOPE_AGENT", "").strip()
                or HONGTU_AGENT_ID
            ),
            "workspace_id": (
                (host_workspace if host_workspace not in host_labels else "")
                or os.getenv("EIMEMORY_WORKSPACE_ID", "").strip()
                or os.getenv("EIMEMORY_DEPLOY_SCOPE_WORKSPACE", "").strip()
                or HONGTU_WORKSPACE_ID
            ),
            "user_id": (
                str(context.get("user_id") or "").strip()
                or os.getenv("EIMEMORY_USER_ID", "").strip()
                or "default"
            ),
        }


def _bounded_citations(value: Any) -> set[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {str(item) for item in list(value)[:64]
            if isinstance(item, str) and _PROACTIVE_CITATION.fullmatch(item)}


def host_message_text(content: Any) -> str:
    """Visible text of a Hermes message content (string or multimodal parts)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content[:64]:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(part for part in parts if part)
    return ""


def current_turn_injected_citations(conversation_history: Any, *, max_scan: int = 512) -> list[str]:
    """``pm:`` citations in the exact model-facing bytes of the current user turn.

    Reads only the newest user message (by index, backwards, bounded), never
    the whole history. Hermes stamps injected memory into that message's
    ``api_content`` sidecar (string turns) or appends a context text part
    (multimodal turns). Absent evidence yields an empty list.
    """
    if not isinstance(conversation_history, list):
        return []
    index = len(conversation_history) - 1
    floor = max(-1, index - max_scan)
    while index > floor:
        message = conversation_history[index]
        index -= 1
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        api_content = message.get("api_content")
        text = api_content if isinstance(api_content, str) else host_message_text(message.get("content"))
        return sorted(set(_PROACTIVE_CITATION.findall(text[:400_000])))[:64]
    return []


def _bounded_text(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit]


def _source_ids_from_env(default_source: str) -> list[str]:
    from eimemory.adapters.runtime.sources import runtime_source_ids
    configured=str(profile_value('EIMEMORY_SOURCE_IDS','') or '').strip()
    if default_source != "default" and not configured:
        return runtime_source_ids("hermes", [default_source])
    sources=list(dict.fromkeys(value.strip() for value in configured.split(',') if value.strip()))
    if 'hermes' not in sources:sources.append('hermes')
    return runtime_source_ids("hermes",sources)


def _memory_write_fallback_event_id(
    *,
    source_id: str,
    session_id: str,
    action: str,
    target: str,
    content: str,
    old_text: str,
    target_record_id: str,
    expected_revision: str,
) -> str:
    payload = json.dumps(
        {
            "source_id": str(source_id or "").strip().casefold(),
            "session_id": str(session_id or "").strip(),
            "action": str(action or "").strip().lower(),
            "target": str(target or "").strip().lower(),
            "content_revision": _normalized_text_revision(content),
            "old_content_revision": _normalized_text_revision(old_text) if str(old_text or "").strip() else "",
            "target_record_id": str(target_record_id or "").strip(),
            "expected_revision": str(expected_revision or "").strip().lower(),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "memory-" + sha256(payload.encode("utf-8")).hexdigest()[:24]


def _normalized_text_revision(value: object) -> str:
    normalized = " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())
    return sha256(normalized.encode("utf-8")).hexdigest()


def _required_text(arguments: Mapping[str, Any], name: str) -> str:
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()
