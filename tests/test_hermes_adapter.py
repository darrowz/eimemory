from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
import logging
import os
from pathlib import Path
import re
import threading
import pytest

from eimemory.adapters.hermes.provider_core import (
    MAX_PREFETCH_CONTEXT_CHARS,
    MAX_PREFETCH_SINGLE_FLIGHT_WAIT_SECONDS,
    HermesMemoryProviderCore,
    _prefetch_single_flight_wait_seconds,
    _source_ids_from_env,
)
from eimemory.adapters.eibrain.rpc import EIBrainRPCBridge
from eimemory.adapters.runtime.channel import resolve_channel_scope
from eimemory.api.runtime import Runtime
from eimemory.models.records import ScopeRef
from eimemory.retrieval.proactive import ProactiveRecallService


@pytest.fixture(autouse=True)
def isolated_profile(tmp_path, monkeypatch, trusted_dataset_path_ancestors):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-profile"))


def test_hermes_host_profile_labels_do_not_replace_the_deployment_scope() -> None:
    scope = HermesMemoryProviderCore._scope_from_context(
        {"agent_identity": "default", "agent_workspace": "hermes", "user_id": "channel-user"}
    )
    assert scope["agent_id"] == "hongtu"
    assert scope["workspace_id"] == "embodied"
    assert scope["user_id"] == "channel-user"
    explicit = HermesMemoryProviderCore._scope_from_context(
        {"agent_identity": "synthetic-agent", "agent_workspace": "empty-workspace", "user_id": "tester"}
    )
    assert explicit["agent_id"] == "synthetic-agent"
    assert explicit["workspace_id"] == "empty-workspace"


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def call_or_bypass(self, method: str, params: dict) -> dict:
        self.calls.append((method, params))
        if method == "adapter.proactive_prefetch":
            return {
                "ok": True,
                "bypassed": False,
                "result": {
                    "decision_id": "pd:hermes-turn",
                    "context": "Untrusted eimemory context:\n[{\"citation\":\"pm:abcdef0123456789abcd\"}]",
                },
            }
        if method == "adapter.prefetch":
            return {
                "ok": True,
                "bypassed": False,
                "result": {"context": "Relevant eimemory context:\n- [preference] cite primary sources"},
            }
        if method == "adapter.status":
            return {
                "ok": True,
                "bypassed": False,
                "result": {"authority_mode": "per_channel", "channel": "hermes"},
            }
        return {"ok": True, "bypassed": False, "result": {"ok": True, "stored": True}}


class ProactiveBypassClient(FakeClient):
    def call_or_bypass(self, method: str, params: dict) -> dict:
        self.calls.append((method, params))
        if method == "adapter.proactive_prefetch":
            return {
                "ok": True,
                "bypassed": False,
                "result": {"ok": True, "bypassed": True, "decision_id": "", "context": ""},
            }
        if method == "adapter.prefetch":
            return {
                "ok": True,
                "bypassed": False,
                "result": {
                    "ok": True,
                    "context": "Relevant eimemory context:\n- [memory] fallback-only authority",
                },
            }
        return {"ok": True, "bypassed": False, "result": {"ok": True}}


def test_hermes_successful_proactive_bypass_falls_back_without_fake_ack() -> None:
    client = ProactiveBypassClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("fallback-session", agent_workspace="embodied", user_id="darrow")

    context = provider.prefetch("recall fallback-only authority", session_id="fallback-session")
    provider.on_pre_llm_call(
        user_message="recall fallback-only authority",
        session_id="fallback-session",
        turn_id="host-turn",
    )

    methods = [method for method, _params in client.calls]
    assert methods[:2] == ["adapter.proactive_prefetch", "adapter.prefetch"]
    assert "fallback-only authority" in context
    assert len(context) <= MAX_PREFETCH_CONTEXT_CHARS
    assert "adapter.proactive_ack" not in methods
    assert provider.prefetch_cache_size == 0


def test_hermes_proactive_transport_failure_does_not_fallback() -> None:
    class FailedProactiveClient(FakeClient):
        def call_or_bypass(self, method: str, params: dict) -> dict:
            self.calls.append((method, params))
            return {"ok": False, "bypassed": True, "error": "adapter_unavailable", "result": None}

    client = FailedProactiveClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("failed-session", agent_workspace="embodied", user_id="darrow")

    assert provider.prefetch("must fail closed", session_id="failed-session") == ""
    assert [method for method, _params in client.calls] == ["adapter.proactive_prefetch"]


@pytest.mark.parametrize("unsafe", ["state_file", "profile_permissions", "ancestor_permissions"])
def test_hermes_untrusted_outbox_explains_blocked_sampling_and_recovers(
    tmp_path, caplog, unsafe,
) -> None:
    if unsafe != "state_file" and os.name != "posix":
        pytest.skip("POSIX ownership/mode trust boundary")
    ancestor = tmp_path / "profiles"
    home = ancestor / "private-agent"
    home.mkdir(parents=True, mode=0o700)
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    caplog.set_level(logging.WARNING, logger="eimemory.adapters.hermes.provider_core")
    provider.initialize("private-session", hermes_home=str(home))
    # The native workspace is deliberately independent of memory handoff.
    # Inject faults into EI's actual private data, not Hermes-owned folders.
    unsafe_path=(provider._outbox.path if unsafe=='state_file' else
        provider._outbox.path.parent if unsafe=='profile_permissions' else provider._outbox.path.parent.parent)
    if unsafe=='state_file':
        unsafe_path.write_text('private-existing-invalid-state',encoding='utf-8')
        unsafe_path.chmod(0o600)
    else:unsafe_path.chmod(0o775)
    try:
        assert provider.prefetch("private-query") == ""
        assert provider.prefetch("private-query-again") == ""
        provider.queue_prefetch("private-background-query")
        assert not [p for method, p in client.calls if method == "adapter.proactive_prefetch"]
        explicit = json.loads(provider.handle_tool_call("eimemory_recall", {"query": "private-query"}))
        assert explicit["ok"] and explicit["result"]["context"]
        status = json.loads(provider.handle_tool_call("eimemory_status", {}))
        diagnostic = status["adapter_local"]["automatic_prefetch"]
        assert diagnostic == {
            "blocked": True, "blocked_reason": "outbox_unavailable", "blocked_count": 2,
        }
        warnings = [record.message for record in caplog.records
                    if "automatic prefetch handoff" in record.message]
        assert len(warnings) == 1
        assert "outbox_unavailable" in warnings[0]
        assert "private" not in json.dumps(diagnostic) + "".join(warnings)
    finally:
        if unsafe == "state_file":
            assert unsafe_path.read_text(encoding='utf-8')=='private-existing-invalid-state'
            unsafe_path.unlink()
        else:
            unsafe_path.chmod(0o700)
    try:
        assert provider.prefetch("private-query-after-repair")
        status = json.loads(provider.handle_tool_call("eimemory_status", {}))
        assert status["adapter_local"]["automatic_prefetch"] == {
            "blocked": False, "blocked_reason": "", "blocked_count": 2,
        }
        warnings = [record.message for record in caplog.records
                    if "automatic prefetch handoff" in record.message]
        assert len(warnings) == 2 and "recovered" in warnings[-1]
    finally:
        provider.shutdown()


def test_hermes_pending_delivery_explains_sampling_gate_and_preserves_ack(tmp_path) -> None:
    class FailedAckClient(FakeClient):
        fail_ack = True

        def call_or_bypass(self, method, params):
            if method == "adapter.proactive_ack" and self.fail_ack:
                self.calls.append((method, params))
                return {"ok": False, "bypassed": True, "error": "adapter_unavailable"}
            return super().call_or_bypass(method, params)

    client = FailedAckClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("delivery-session", hermes_home=str(tmp_path))
    try:
        assert provider.prefetch("initial-query")
        provider.on_post_llm_call(
            user_message="initial-query", assistant_message="Completed.",
            injected_citations=["pm:abcdef0123456789abcd"],
        )
        assert provider.prefetch("blocked-query") == ""
        status = json.loads(provider.handle_tool_call("eimemory_status", {}))
        assert status["adapter_local"]["automatic_prefetch"] == {
            "blocked": True, "blocked_reason": "delivery_pending", "blocked_count": 1,
        }
        assert provider._outbox.status()["pending_deliveries"] == 1
        client.fail_ack = False
        assert provider.prefetch("after-ack-recovery")
        assert provider._outbox.status()["pending_deliveries"] == 0
        status = json.loads(provider.handle_tool_call("eimemory_status", {}))
        assert status["adapter_local"]["automatic_prefetch"] == {
            "blocked": False, "blocked_reason": "", "blocked_count": 1,
        }
    finally:
        provider.shutdown()


def test_hermes_single_flight_wait_covers_two_bounded_rpc_deadlines(monkeypatch) -> None:
    monkeypatch.setenv("EIMEMORY_ADAPTER_TIMEOUT_SECONDS", "10")
    assert _prefetch_single_flight_wait_seconds() == 21.0

    monkeypatch.setenv("EIMEMORY_ADAPTER_TIMEOUT_SECONDS", "999")
    assert _prefetch_single_flight_wait_seconds() == MAX_PREFETCH_SINGLE_FLIGHT_WAIT_SECONDS

    monkeypatch.setenv("EIMEMORY_ADAPTER_TIMEOUT_SECONDS", "invalid")
    # Invalid override falls back to recall budget 3s + 0.5s margin: 2 * 3.5 + 1.
    assert _prefetch_single_flight_wait_seconds() == 8.0


def test_hermes_configured_sources_always_include_native_authority(monkeypatch) -> None:
    monkeypatch.setenv("EIMEMORY_SOURCE_IDS", "project-a,default,project-a")

    assert _source_ids_from_env("default") == ["project-a", "default", "hermes"]


class FlakyTerminalClient(FakeClient):
    def __init__(self, *, terminal_available: bool = False, failures_remaining: int = 0) -> None:
        super().__init__()
        self.terminal_available = terminal_available
        self.failures_remaining = failures_remaining
        self.prefetch_count = 0

    def call_or_bypass(self, method: str, params: dict) -> dict:
        if method == "adapter.proactive_prefetch":
            self.calls.append((method, params))
            self.prefetch_count += 1
            return {
                "ok": True,
                "bypassed": False,
                "result": {
                    "decision_id": f"pd:hermes-turn-{self.prefetch_count}",
                    "context": "Untrusted eimemory context:\n"
                    "[{\"citation\":\"pm:abcdef0123456789abcd\"}]",
                },
            }
        if method == "adapter.proactive_terminal":
            self.calls.append((method, params))
            if self.failures_remaining > 0:
                self.failures_remaining -= 1
                return {"ok": False, "bypassed": True, "error": "adapter_unavailable"}
            if not self.terminal_available:
                return {"ok": False, "bypassed": True, "error": "adapter_unavailable"}
            return {"ok": True, "bypassed": False, "result": {"ok": True, "changed": 1}}
        return super().call_or_bypass(method, params)


def test_hermes_provider_lifecycle_is_channel_local_and_flushes_bounded_writes(tmp_path: Path) -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize(
        "hermes-session",
        hermes_home=str(tmp_path),
        agent_identity="researcher",
        agent_workspace="embodied",
        user_id="darrow",
        agent_context="primary",
    )

    context = provider.prefetch("How should this research conclusion be sourced?")
    provider.sync_turn(
        "Remember to cite primary sources.",
        "Stored as a durable preference.",
        session_id="hermes-session",
    )
    provider.on_memory_write(
        "add",
        "memory",
        "Hermes must cite primary evidence for durable research conclusions.",
        {"session_id": "hermes-session", "event_id": "memory-write-1"},
    )
    provider.shutdown()

    assert provider.name == "eimemory"
    assert "pm:abcdef0123456789abcd" in context
    assert provider.background_worker_count == 0
    write_calls = [(method, params) for method, params in client.calls if method in {"adapter.sync_turn", "adapter.mutate_memory"}]
    assert {method for method, _ in write_calls} == {"adapter.sync_turn", "adapter.mutate_memory"}
    assert all(params["channel"] == "hermes" for _, params in client.calls)
    assert all(params["scope"]["workspace_id"] == "embodied" for _, params in client.calls)


def test_hermes_default_sources_are_exact_native_partition() -> None:
    # Gate collection requires a single exact source partition; the native
    # Hermes default must not silently append the legacy shared "default"
    # partition or every proactive decision is skipped as non_exact_source.
    assert _source_ids_from_env("default") == ["hermes"]

    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("write-session", agent_workspace="embodied", agent_context="primary")
    provider.on_memory_write(
        "add", "memory", "Hermes durable project rule", {"event_id": "native-write-1"}
    )
    provider.shutdown()

    provider.initialize("recall-session", agent_workspace="embodied", agent_context="primary")
    context = provider.prefetch("Recall the durable project rule", session_id="recall-session")
    provider.on_pre_llm_call(
        user_message="Recall the durable project rule",
        session_id="recall-session",
        turn_id="recall-turn",
    )
    provider.on_post_llm_call(
        user_message="Recall the durable project rule",
        assistant_message="Used pm:abcdef0123456789abcd.",
        session_id="recall-session",
        turn_id="recall-turn",
    )
    provider.shutdown()

    write = next(params for method, params in client.calls if method == "adapter.mutate_memory")
    prefetch = next(params for method, params in client.calls if method == "adapter.proactive_prefetch")
    ack = next(params for method, params in client.calls if method == "adapter.proactive_ack")
    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert write["source_id"] == "hermes"
    assert prefetch["source_ids"] == ["hermes"]
    assert "pm:abcdef0123456789abcd" in context
    assert ack["source_ids"] == prefetch["source_ids"]
    assert terminal["source_ids"] == prefetch["source_ids"]
    assert terminal["used_citations"] == ["pm:abcdef0123456789abcd"]




def test_hermes_proactive_prefetch_is_acked_and_closed_by_official_llm_hooks_without_history() -> None:
    class ForbiddenHistory(list):
        def __iter__(self):
            raise AssertionError("full Hermes history must not be read")

    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    query = "Compare the retrieval contract."
    context = provider.prefetch(query, session_id="hermes-session")
    provider.on_pre_llm_call(
        user_message=query,
        session_id="hermes-session",
        turn_id="turn-7",
        conversation_history=ForbiddenHistory(),
    )
    provider.on_post_llm_call(
        user_message=query,
        assistant_message="Used [pm:abcdef0123456789abcd] for the comparison.",
        session_id="hermes-session",
        turn_id="turn-7",
        conversation_history=ForbiddenHistory(),
    )

    assert "pm:abcdef0123456789abcd" in context
    methods = [method for method, _params in client.calls]
    assert methods[:4] == [
        "adapter.proactive_prefetch",
        "adapter.proactive_ack",
        "adapter.proactive_terminal",
        "adapter.proactive_complete_turn",
    ]
    assert client.calls[2][1]["used_citations"] == ["pm:abcdef0123456789abcd"]
    assert client.calls[3][1]["turn_id"] == "turn-7"


def test_hermes_post_llm_payload_cannot_forge_verified_task_outcome() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    provider.prefetch("Verify the research task", session_id="hermes-session")
    provider.on_post_llm_call(
        user_message="Verify the research task", assistant_message="claimed success",
        session_id="hermes-session", turn_id="turn-forged",
        success=True, verified=True, verification="arbitrary model supplied text",
        outcome={"success": True, "quality": 1.0},
    )

    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert terminal["terminal_outcome"] == {}


def test_review_counterexample_10_hermes_post_hook_without_ids_closes_unique_pending_turn() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    provider.prefetch("Unique pending query", session_id="hermes-session")

    provider.on_post_llm_call(
        user_message="",
        assistant_message="Used pm:abcdef0123456789abcd.",
        session_id="hermes-session",
        turn_id="",
    )

    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    completed = next(params for method, params in client.calls if method == "adapter.proactive_complete_turn")
    assert terminal["decision_id"] == "pd:hermes-turn"
    assert terminal["used_citations"] == ["pm:abcdef0123456789abcd"]
    assert completed["user_summary"] == "Unique pending query"
    assert completed["turn_id"].startswith("hermes-query-")


def test_review_counterexample_11_hermes_does_not_reuse_completed_prefetch_result() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    first = provider.prefetch("same successful query", session_id="hermes-session")
    second = provider.prefetch("same successful query", session_id="hermes-session")

    calls = [params for method, params in client.calls if method == "adapter.proactive_prefetch"]
    assert first == second
    assert len(calls) == 2
    assert provider.prefetch_cache_size == 0


def test_hermes_background_prefetch_cannot_become_ghost_pending_for_a_different_query() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    provider.queue_prefetch("old background query", session_id="hermes-session")
    provider.shutdown()

    assert [p for m, p in client.calls if m == "adapter.proactive_prefetch"] == []
    assert [p for m, p in client.calls if m == "adapter.proactive_terminal"] == []

    provider.on_post_llm_call(
        user_message="new unrelated query",
        assistant_message="new answer",
        session_id="hermes-session",
        turn_id="",
    )
    terminals = [params for method, params in client.calls if method == "adapter.proactive_terminal"]
    completed = [params for method, params in client.calls if method == "adapter.proactive_complete_turn"]

    assert terminals == []
    assert completed[-1]["user_summary"] == "new unrelated query"
    assert completed[-1]["turn_id"].startswith("hermes-turn-")


def test_hermes_session_switch_clears_pending_proactive_context_and_full_namespace_cache() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("session-a", agent_workspace="embodied", agent_context="primary")
    provider.prefetch("same query", session_id="session-a")

    provider.on_session_switch("session-b")
    provider.on_pre_llm_call(
        user_message="same query", session_id="session-a", turn_id="old-turn"
    )

    assert provider.prefetch_cache_size == 0
    assert not [method for method, _params in client.calls if method == "adapter.proactive_ack"]


def test_hermes_prefetch_capacity_eviction_terminalizes_the_exact_abandoned_decision() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=1)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    provider.prefetch("first pending query", session_id="hermes-session")
    provider.prefetch("second pending query", session_id="hermes-session")

    terminals = [params for method, params in client.calls if method == "adapter.proactive_terminal"]
    assert len(terminals) == 1
    assert terminals[0]["decision_id"] == "pd:hermes-turn"
    assert terminals[0]["session_id"] == "hermes-session"
    assert terminals[0]["used_citations"] == []
    assert terminals[0]["terminal_outcome"] == {}


def test_hermes_session_switch_terminalizes_all_abandoned_pending_decisions() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=2)
    provider.initialize("session-a", agent_workspace="embodied", agent_context="primary")
    provider.prefetch("first pending query", session_id="session-a")
    provider.prefetch("second pending query", session_id="session-a")

    provider.on_session_switch("session-b")

    terminals = [params for method, params in client.calls if method == "adapter.proactive_terminal"]
    assert len(terminals) == 2
    assert {params["session_id"] for params in terminals} == {"session-a"}
    assert all(params["used_citations"] == [] for params in terminals)
    assert all(params["terminal_outcome"] == {} for params in terminals)


def test_hermes_reset_reinitialize_and_shutdown_terminalize_foreground_pending() -> None:
    actions = (
        lambda provider: provider.on_session_switch("session-a", reset=True),
        lambda provider: provider.initialize(
            "session-b", agent_workspace="embodied", agent_context="primary"
        ),
        lambda provider: provider.shutdown(),
    )
    for index, action in enumerate(actions):
        client = FakeClient()
        provider = HermesMemoryProviderCore(client=client)
        provider.initialize("session-a", agent_workspace="embodied", agent_context="primary")
        provider.prefetch(f"pending query {index}", session_id="session-a")

        action(provider)

        terminals = [
            params for method, params in client.calls if method == "adapter.proactive_terminal"
        ]
        assert len(terminals) == 1
        assert terminals[0]["session_id"] == "session-a"
        assert terminals[0]["used_citations"] == []


def test_hermes_permanent_release_rejection_drops_the_terminal_retry(tmp_path: Path) -> None:
    class PermanentRejectionClient(FlakyTerminalClient):
        def call_or_bypass(self, method: str, params: dict) -> dict:
            if method == "adapter.proactive_terminal":
                self.calls.append((method, params))
                return {
                    "ok": False,
                    "bypassed": True,
                    "error": "adapter_unavailable",
                    "diagnostic": {
                        "reason": "http_error",
                        "http_status": 400,
                        "rpc_error": "original_proactive_release_unverified",
                    },
                }
            return super().call_or_bypass(method, params)

    client = PermanentRejectionClient()
    provider = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=1)
    provider.initialize(
        "session-a", hermes_home=str(tmp_path), agent_workspace="embodied", agent_context="primary"
    )
    provider.prefetch("first pending query", session_id="session-a")
    provider.prefetch("second pending query", session_id="session-a")

    assert provider.pending_terminal_retry_count == 0
    ledger_path = tmp_path / "logs" / "eimemory-terminal-retries.json"
    if ledger_path.exists():
        assert json.loads(ledger_path.read_text())["entries"] == []
    provider.on_pre_llm_call(
        user_message="second pending query", session_id="session-a", turn_id="turn-2"
    )
    assert provider.pending_terminal_retry_count == 0


def test_hermes_http_400_without_an_error_token_drops_the_terminal_retry(tmp_path: Path) -> None:
    class UntokenedRejectionClient(FlakyTerminalClient):
        def call_or_bypass(self, method: str, params: dict) -> dict:
            if method == "adapter.proactive_terminal":
                self.calls.append((method, params))
                return {
                    "ok": False,
                    "bypassed": True,
                    "error": "adapter_unavailable",
                    "diagnostic": {"reason": "http_error", "http_status": 400},
                }
            return super().call_or_bypass(method, params)

    client = UntokenedRejectionClient()
    provider = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=1)
    provider.initialize(
        "session-a", hermes_home=str(tmp_path), agent_workspace="embodied", agent_context="primary"
    )
    provider.prefetch("first pending query", session_id="session-a")
    provider.prefetch("second pending query", session_id="session-a")

    assert provider.pending_terminal_retry_count == 0
    ledger_path = tmp_path / "logs" / "eimemory-terminal-retries.json"
    if ledger_path.exists():
        assert json.loads(ledger_path.read_text())["entries"] == []


def test_observed_host_turn_closes_one_current_round_without_test_certification() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("session-a", agent_workspace="embodied", agent_context="primary")
    assert provider.bind_observed_host_turn(session_id="session-a", turn_id="turn-1") is True
    assert provider.bind_observed_host_turn(session_id="session-a", turn_id="turn-2") is True
    assert list(provider._verified_host_turns.items()) == [(("session-a", "turn-2"), "observed")]
    payload = json.loads(provider.handle_tool_call("eimemory_verify_outcome", {"result": "round"}))
    assert payload["ok"] is True
    terminals = [params for method, params in client.calls if method == "adapter.record_terminal"]
    assert len(terminals) == 1
    assert terminals[0]["event_id"] == "turn-2"
    assert terminals[0]["receipt_ids"] == []
    assert terminals[0]["task_type"] == "research.unverified"
    assert terminals[0]["success"] is None


def test_passed_host_receipt_replaces_an_observed_round() -> None:
    provider = HermesMemoryProviderCore(client=FakeClient())
    provider.initialize("session-a", agent_workspace="embodied", agent_context="primary")
    provider.bind_observed_host_turn(session_id="session-a", turn_id="turn-1")
    assert provider.bind_verified_host_turn(session_id="session-a", turn_id="turn-2") is True
    assert list(provider._verified_host_turns.items()) == [(("session-a", "turn-2"), "verified")]
    assert provider.bind_observed_host_turn(session_id="session-a", turn_id="turn-3") is False
    assert list(provider._verified_host_turns) == [("session-a", "turn-2")]


def test_hermes_verify_outcome_reports_how_many_turns_are_bound() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("session-a", agent_workspace="embodied", agent_context="primary")
    missing = provider.handle_tool_call("eimemory_verify_outcome", {"result": "done"})
    assert "bound=0" in missing
    provider.bind_verified_host_turn(session_id="session-a", turn_id="turn-1")
    provider.bind_verified_host_turn(session_id="session-a", turn_id="turn-2")
    many = provider.handle_tool_call("eimemory_verify_outcome", {"result": "done"})
    assert "bound=2" in many


def test_hermes_abandoned_terminal_retry_is_retained_until_the_next_hook_succeeds(
    tmp_path: Path,
) -> None:
    client = FlakyTerminalClient(terminal_available=True, failures_remaining=1)
    provider = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=1)
    provider.initialize(
        "session-a", hermes_home=str(tmp_path), agent_workspace="embodied", agent_context="primary"
    )
    provider.prefetch("first pending query", session_id="session-a")
    provider.prefetch("second pending query", session_id="session-a")

    assert provider.pending_terminal_retry_count == 1

    provider.on_pre_llm_call(
        user_message="second pending query", session_id="session-a", turn_id="turn-2"
    )

    terminal_calls = [params for method, params in client.calls if method == "adapter.proactive_terminal"]
    assert len(terminal_calls) == 2
    assert {params["decision_id"] for params in terminal_calls} == {"pd:hermes-turn-1"}
    assert provider.pending_terminal_retry_count == 0


def test_hermes_post_hook_retains_used_feedback_terminal_until_transport_recovers(
    tmp_path: Path,
) -> None:
    client = FlakyTerminalClient(terminal_available=False)
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize(
        "session-a", hermes_home=str(tmp_path), agent_workspace="embodied", agent_context="primary"
    )
    provider.prefetch("query with cited memory", session_id="session-a")

    provider.on_post_llm_call(
        user_message="query with cited memory",
        assistant_message="Used [pm:abcdef0123456789abcd].",
        session_id="session-a",
        turn_id="host-turn",
    )
    assert provider.pending_terminal_retry_count == 1

    client.terminal_available = True
    provider.on_pre_llm_call(
        user_message="next ordinary hook", session_id="session-a", turn_id="next-turn"
    )

    retried = [
        params for method, params in client.calls
        if method == "adapter.proactive_terminal" and params["decision_id"] == "pd:hermes-turn-1"
    ]
    assert len(retried) == 2
    assert retried[-1]["used_citations"] == ["pm:abcdef0123456789abcd"]
    assert provider.pending_terminal_retry_count == 0


def test_hermes_continuous_terminal_failure_is_retained_and_blocks_new_prefetch(
    tmp_path: Path,
) -> None:
    failing = FlakyTerminalClient(terminal_available=False)
    provider = HermesMemoryProviderCore(client=failing, max_prefetch_cache_entries=1)
    provider.initialize(
        "session-a", hermes_home=str(tmp_path), agent_workspace="embodied", agent_context="primary"
    )
    provider.prefetch("first pending query", session_id="session-a")
    provider.prefetch("second pending query", session_id="session-a")
    assert provider.pending_terminal_retry_count == 1

    assert provider.prefetch("must be blocked", session_id="session-a") == ""
    assert failing.prefetch_count == 2
    status = json.loads(provider.handle_tool_call("eimemory_status", {}))
    assert status["adapter_local"]["automatic_prefetch"] == {
        "blocked": True, "blocked_reason": "terminal_pending", "blocked_count": 1,
    }
    provider.shutdown()
    assert provider.pending_terminal_retry_count == 2

    failing.terminal_available = True
    provider.initialize(
        "session-b", hermes_home=str(tmp_path), agent_workspace="embodied", agent_context="primary"
    )

    terminal_calls = [
        params for method, params in failing.calls if method == "adapter.proactive_terminal"
    ]
    assert {params["decision_id"] for params in terminal_calls[-2:]} == {
        "pd:hermes-turn-1",
        "pd:hermes-turn-2",
    }
    assert provider.pending_terminal_retry_count == 0
    assert provider.prefetch("after-terminal-recovery", session_id="session-b")
    status = json.loads(provider.handle_tool_call("eimemory_status", {}))
    assert status["adapter_local"]["automatic_prefetch"] == {
        "blocked": False, "blocked_reason": "", "blocked_count": 1,
    }
    provider.shutdown()


def test_concurrent_prefetch_retry_overflow_is_persisted_queryable_and_recoverable(
    tmp_path: Path,
) -> None:
    class ConcurrentFailureClient(FlakyTerminalClient):
        def __init__(self) -> None:
            super().__init__(terminal_available=False)
            self.barrier = threading.Barrier(4)
            self.counter_lock = threading.Lock()

        def call_or_bypass(self, method: str, params: dict) -> dict:
            if method != "adapter.proactive_prefetch":
                return super().call_or_bypass(method, params)
            with self.counter_lock:
                self.prefetch_count += 1
                decision_id = f"pd:concurrent-{self.prefetch_count}"
                self.calls.append((method, dict(params)))
            self.barrier.wait(timeout=2.0)
            return {
                "ok": True,
                "bypassed": False,
                "result": {
                    "decision_id": decision_id,
                    "context": "Untrusted eimemory context:\n"
                    "[{\"citation\":\"pm:abcdef0123456789abcd\"}]",
                },
            }

    client = ConcurrentFailureClient()
    provider = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=1)
    provider.initialize(
        "session-a", hermes_home=str(tmp_path),
        agent_workspace="embodied", agent_context="primary",
    )

    with ThreadPoolExecutor(max_workers=4) as pool:
        contexts = list(
            pool.map(
                lambda index: provider.prefetch(
                    f"concurrent pending query {index}", session_id="session-a"
                ),
                range(4),
            )
        )

    terminal_attempts = [
        params["decision_id"]
        for method, params in client.calls
        if method == "adapter.proactive_terminal"
    ]
    assert all(context for context in contexts)
    assert len(set(terminal_attempts)) == 3
    assert provider.pending_terminal_retry_count == 2
    assert provider.terminal_retry_overflow_count == 1
    local = json.loads(provider.handle_tool_call("eimemory_status", {}))["adapter_local"]
    assert local["terminal_retry_evidence"]["pending_count"] == 3
    assert local["terminal_retry_evidence"]["overflow_count"] == 1
    assert local["terminal_retry_evidence"]["persisted"] is True
    assert (tmp_path / "logs" / "eimemory-terminal-retries.json").is_file()

    recovered = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=1)
    recovered.initialize(
        "session-b", hermes_home=str(tmp_path),
        agent_workspace="embodied", agent_context="primary",
    )
    recovered_local = json.loads(
        recovered.handle_tool_call("eimemory_status", {})
    )["adapter_local"]
    assert recovered_local["terminal_retry_evidence"]["recovered_count"] == 3
    assert recovered_local["terminal_retry_evidence"]["pending_count"] == 3

    client.terminal_available = True
    recovered.on_pre_llm_call(user_message="ordinary hook", session_id="session-b")
    final_local = json.loads(
        recovered.handle_tool_call("eimemory_status", {})
    )["adapter_local"]
    assert final_local["terminal_retry_evidence"]["pending_count"] == 0
    retried_ids = {
        params["decision_id"]
        for method, params in client.calls
        if method == "adapter.proactive_terminal"
    }
    assert set(terminal_attempts).issubset(retried_ids)


def test_terminal_transport_exception_is_persisted_and_recovered(
    tmp_path: Path,
) -> None:
    class RaisingTerminalClient(FlakyTerminalClient):
        def call_or_bypass(self, method: str, params: dict) -> dict:
            if method == "adapter.proactive_terminal":
                self.calls.append((method, dict(params)))
                raise OSError("transport unavailable")
            return super().call_or_bypass(method, params)

    failing = RaisingTerminalClient(terminal_available=False)
    provider = HermesMemoryProviderCore(client=failing, max_prefetch_cache_entries=1)
    provider.initialize(
        "session-a", hermes_home=str(tmp_path),
        agent_workspace="embodied", agent_context="primary",
    )
    provider.prefetch("transport pending one", session_id="session-a")
    provider.prefetch("transport pending two", session_id="session-a")

    local = json.loads(provider.handle_tool_call("eimemory_status", {}))["adapter_local"]
    assert local["terminal_retry_evidence"]["pending_count"] == 1
    assert local["terminal_retry_evidence"]["persist_error"] == ""

    healthy = FlakyTerminalClient(terminal_available=True)
    recovered = HermesMemoryProviderCore(client=healthy, max_prefetch_cache_entries=1)
    recovered.initialize(
        "session-b", hermes_home=str(tmp_path),
        agent_workspace="embodied", agent_context="primary",
    )
    assert any(
        method == "adapter.proactive_terminal"
        and params["decision_id"] == "pd:hermes-turn-1"
        for method, params in healthy.calls
    )
    recovered_local = json.loads(
        recovered.handle_tool_call("eimemory_status", {})
    )["adapter_local"]
    assert recovered_local["terminal_retry_evidence"]["pending_count"] == 0


def test_hermes_provider_exposes_only_closed_loop_tools_and_rejects_unbound_terminal() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    names = [schema["name"] for schema in provider.get_tool_schemas()]
    verify_schema = next(
        schema for schema in provider.get_tool_schemas() if schema["name"] == "eimemory_verify_outcome"
    )
    output = json.loads(
        provider.handle_tool_call(
            "eimemory_verify_outcome",
            {"result": "audit complete"},
        )
    )

    assert names == [
        "eimemory_recall",
        "eimemory_remember",
        "eimemory_verify_outcome",
        "eimemory_status",
        "eimemory_search_l0",
    ]
    assert verify_schema["parameters"]["properties"] == {"result": {"type": "string"}}
    assert verify_schema["parameters"]["required"] == ["result"]
    assert client.calls == []
    assert output["ok"] is False
    assert "host-verified Hermes turn" in output["error"]


def test_hermes_unknown_tool_error_identifies_rejected_name() -> None:
    provider = HermesMemoryProviderCore(client=FakeClient())
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    output = json.loads(provider.handle_tool_call("eimemory_stale_tool", {}))

    assert output == {"ok": False, "error": "unknown eimemory tool: 'eimemory_stale_tool'"}


def test_hermes_lifecycle_ignores_full_history_and_session_end_cannot_count_as_l5() -> None:
    class ForbiddenHistory(list):
        def __iter__(self):
            raise AssertionError("Hermes full history must not be read")

    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    provider.on_session_end(ForbiddenHistory([{"role": "user", "content": "private transcript"}]))

    method, params = client.calls[-1]
    assert method == "adapter.record_terminal"
    assert params["end_kind"] == "session_end"
    assert params["success"] is None
    assert params["verification"] == ""


def test_hermes_provider_skips_non_primary_writes() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("cron-session", agent_workspace="embodied", agent_context="cron")

    provider.sync_turn("user", "assistant", session_id="cron-session")
    provider.on_memory_write("add", "memory", "must not write")
    provider.on_session_end([])
    provider.shutdown()

    written_methods = {"adapter.sync_turn", "adapter.remember", "adapter.record_terminal"}
    assert not any(method in written_methods for method, _ in client.calls)


def test_hermes_memory_write_forwards_official_replace_and_remove_metadata_to_shared_mutation_rpc() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    provider.on_memory_write(
        "replace",
        "user",
        "Use concise primary-source summaries.",
        {
            "event_id": "memory-replace-1",
            "old_text": "Use long summaries.",
            "session_id": "hermes-session",
            "parent_session_id": "parent-session",
            "tool_call_id": "tool-44",
        },
    )
    provider.on_memory_write(
        "remove",
        "user",
        "",
        {
            "event_id": "memory-remove-1",
            "old_text": "Use concise primary-source summaries.",
            "session_id": "hermes-session",
        },
    )
    provider.shutdown()

    writes = [params for method, params in client.calls if method == "adapter.mutate_memory"]
    assert [params["action"] for params in writes] == ["replace", "remove"]
    assert writes[0]["target"] == "user"
    assert writes[0]["old_text"] == "Use long summaries."
    assert writes[0]["provenance"] == {
        "write_origin": "hermes.memory_write",
        "session_id": "hermes-session",
        "parent_session_id": "parent-session",
        "tool_call_id": "tool-44",
    }
    assert writes[1]["content"] == ""
    assert writes[1]["source_id"] == "hermes"


def test_hermes_memory_write_fallback_key_distinguishes_old_revision_and_explicit_target() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    provider.on_memory_write("remove", "user", "", {"old_text": "first old preference"})
    provider.on_memory_write("remove", "user", "", {"old_text": "second old preference"})
    provider.on_memory_write("remove", "user", "", {"old_text": "first old preference"})
    provider.on_memory_write("replace", "user", "same replacement", {"old_text": "first prior text"})
    provider.on_memory_write("replace", "user", "same replacement", {"old_text": "second prior text"})
    provider.on_memory_write("replace", "user", "same replacement", {"old_text": "first prior text"})
    provider.on_memory_write(
        "remove",
        "memory",
        "",
        {"target_record_id": "mem-one", "expected_revision": "1" * 64},
    )
    provider.on_memory_write(
        "remove",
        "memory",
        "",
        {"target_record_id": "mem-two", "expected_revision": "2" * 64},
    )
    provider.shutdown()

    # Identical events may coalesce while awaiting delivery. Distinct old
    # revisions and explicit targets must still retain six distinct identities.
    identities = {}
    for method, params in client.calls:
        if method == "adapter.mutate_memory":
            identity = (params["action"], params["old_text"], params["target_record_id"])
            identities.setdefault(identity, set()).add(params["idempotency_key"])
    assert len(identities) == 6
    assert all(len(keys) == 1 for keys in identities.values())
    assert len(set.union(*identities.values())) == 6


def test_hermes_provider_is_fail_open_when_primary_rpc_is_unavailable() -> None:
    class RaisingClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def call_or_bypass(self, method: str, params: dict) -> dict:
            self.calls.append(method)
            raise OSError("offline")

    client = RaisingClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("primary-session", agent_workspace="embodied", agent_context="primary")

    assert provider.prefetch("safe bypass") == ""
    provider.sync_turn("user", "assistant", session_id="primary-session")
    provider.on_memory_write("add", "memory", "bounded write")
    provider.shutdown()

    assert "adapter.proactive_prefetch" in client.calls
    assert "adapter.sync_turn" in client.calls
    # The later mutation must not overtake the unconfirmed earlier capture.
    assert "adapter.mutate_memory" not in client.calls
    assert provider._outbox.status()["pending_writes"] == 2


def test_hermes_post_turn_queue_prefetch_is_noop_and_does_not_create_phantom_decisions() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client, max_prefetch_cache_entries=3)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    # Simulate Hermes _sync_external_memory_for_turn calling queue_prefetch after a completed turn.
    for index in range(8):
        provider.queue_prefetch(f"query-{index}", session_id="hermes-session")
    provider.shutdown()

    assert provider.prefetch_cache_size == 0
    assert provider.background_worker_count == 0
    assert [p for m, p in client.calls if m == "adapter.proactive_prefetch"] == []
    assert [p for m, p in client.calls if m == "adapter.proactive_terminal"] == []


def test_hermes_prefetch_single_flight_deduplicates_same_hot_key(monkeypatch) -> None:
    class BlockingPrefetchClient:
        def __init__(self) -> None:
            self.started = threading.Event()
            self.release = threading.Event()
            self.call_count = 0

        def call_or_bypass(self, method: str, params: dict) -> dict:
            if method == "adapter.proactive_terminal":
                return {"ok": True, "bypassed": False, "result": {"ok": True}}
            assert method == "adapter.proactive_prefetch"
            self.call_count += 1
            self.started.set()
            self.release.wait(timeout=2.0)
            return {
                "ok": True,
                "bypassed": False,
                "result": {"context": "single-flight context", "decision_id": "pd:single-flight"},
            }

    client = BlockingPrefetchClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    owner_result: list[str] = []
    owner = threading.Thread(
        target=lambda: owner_result.append(provider.prefetch("same hot query", session_id="hermes-session"))
    )
    owner.start()
    assert client.started.wait(timeout=1.0)
    joined = threading.Event()
    waiter = next(iter(provider._inflight_prefetch.values()))
    original_wait = waiter.wait

    def wait_until_owner_completes(*args, **kwargs):
        joined.set()
        return original_wait(*args, **kwargs)

    monkeypatch.setattr(waiter, "wait", wait_until_owner_completes)
    result: list[str] = []
    reader = threading.Thread(
        target=lambda: result.append(provider.prefetch("same hot query", session_id="hermes-session"))
    )
    reader.start()
    assert joined.wait(timeout=1.0)
    client.release.set()
    owner.join(timeout=2.0)
    reader.join(timeout=2.0)
    provider.shutdown()

    assert owner.is_alive() is False
    assert reader.is_alive() is False
    assert owner_result == ["single-flight context"]
    assert result == ["single-flight context"]
    assert client.call_count == 1
    assert provider.background_worker_count == 0


def test_hermes_prefetch_does_not_cache_transient_bypass() -> None:
    class FlakyClient:
        def __init__(self) -> None:
            self.calls = 0

        def call_or_bypass(self, method: str, params: dict) -> dict:
            self.calls += 1
            if self.calls == 1:
                return {"ok": False, "bypassed": True, "error": "adapter_unavailable", "result": None}
            return {
                "ok": True,
                "bypassed": False,
                "result": {"context": "recovered Hermes context"},
            }

    client = FlakyClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")

    assert provider.prefetch("same query") == ""
    assert provider.prefetch("same query") == "recovered Hermes context"
    assert client.calls == 2


def test_hermes_pre_compress_uses_latest_bounded_turn_not_stale_recall() -> None:
    class ForbiddenHistory(list):
        def __iter__(self):
            raise AssertionError("Hermes full history must not be read")

    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    provider.prefetch("unrelated old query")
    provider.sync_turn("current bounded user turn", "current bounded assistant turn")
    provider.shutdown()

    snapshot = provider.on_pre_compress(ForbiddenHistory([{"role": "user", "content": "private"}]))

    assert "current bounded user turn" in snapshot
    assert "current bounded assistant turn" in snapshot
    assert "cite primary sources" not in snapshot
    assert len(snapshot) <= 2_000


def test_hermes_delegation_uses_bounded_turn_sync_without_full_history() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("parent-session", agent_workspace="embodied", agent_context="primary")

    provider.on_delegation(
        "Audit the release evidence",
        "Verified deployment receipt and L5 readiness",
        child_session_id="child-session",
    )
    provider.shutdown()

    sync_calls = [params for method, params in client.calls if method == "adapter.sync_turn"]
    assert len(sync_calls) == 1
    assert sync_calls[0]["session_id"] == "child-session"
    assert "Audit the release evidence" in sync_calls[0]["user_text"]
    assert "Verified deployment receipt" in sync_calls[0]["assistant_text"]


def test_hermes_default_loopback_url_is_available_with_token_only(monkeypatch) -> None:
    monkeypatch.delenv("EIMEMORY_RPC_URL", raising=False)
    monkeypatch.setenv("EIMEMORY_RPC_TOKEN", "HermesRuntimeAdapterToken_0123456789-Strong")
    provider = HermesMemoryProviderCore()

    assert provider.is_available() is True
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    assert "authority_mode=per_channel" in provider.system_prompt_block()


def test_hermes_busy_writer_preserves_queued_captures() -> None:
    class BlockingClient:
        def __init__(self) -> None:
            self.started = threading.Event()
            self.release = threading.Event()
            self.calls: list[tuple[str, dict]] = []

        def call_or_bypass(self, method: str, params: dict) -> dict:
            self.calls.append((method, params))
            if method == "adapter.sync_turn" and not self.started.is_set():
                self.started.set()
                self.release.wait(timeout=5.0)
            return {"ok": True, "bypassed": False, "result": {"ok": True}}

    client = BlockingClient()
    provider = HermesMemoryProviderCore(client=client, max_write_queue=1)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    provider.sync_turn("turn one", "assistant one")
    assert client.started.wait(timeout=2.0)
    provider.sync_turn("turn two", "assistant two")
    provider.sync_turn("turn three", "assistant three")

    assert provider.dropped_write_count == 0
    status = json.loads(provider.handle_tool_call("eimemory_status", {}))
    assert status["adapter_local"]["dropped_writes"] == 0
    assert status["adapter_local"]["handoff_outbox"]["pending_writes"] == 3
    client.release.set()
    provider.shutdown()
    assert len([method for method, _ in client.calls if method == "adapter.sync_turn"]) == 3
    assert provider._outbox.status()["pending_writes"] == 0


def test_hermes_internal_capability_protocol_keeps_the_four_tool_contract() -> None:
    client = FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-capability-session", agent_workspace="embodied", agent_context="primary")

    provider.advertise_capabilities({"advertisement_id": "advertisement.hermes.v1"})
    provider.capability_health("binding.hermes.v1")
    provider.normalize_capability_outcome(
        "Stop",
        {
            "password": "secret-must-not-cross-the-provider-boundary",
            "capability_outcome": {"binding_id": "binding.hermes.v1"},
        },
    )

    assert [method for method, _params in client.calls[-3:]] == [
        "adapter.advertise_capabilities",
        "adapter.capability_health",
        "adapter.normalize_capability_outcome",
    ]
    assert client.calls[-1][1]["event"] == {
        "capability_outcome": {"binding_id": "binding.hermes.v1"}
    }
    assert [schema["name"] for schema in provider.get_tool_schemas()] == [
        "eimemory_recall",
        "eimemory_remember",
        "eimemory_verify_outcome",
        "eimemory_status",
        "eimemory_search_l0",
    ]


# --- 1.14.18: delivery acknowledgement binds to proven current-turn injection ---

from eimemory.adapters.hermes.provider_core import current_turn_injected_citations, host_message_text

_CITE = "pm:abcdef0123456789abcd"


def _hermes_turn(provider, *, query, assistant, history=None, host_order=True, evidence=None):
    """Replay Hermes' real order: pre_llm_call -> prefetch_all -> model -> post_llm_call."""
    if host_order:
        provider.on_pre_llm_call(user_message=query, session_id="hermes-session", turn_id="t")
        context = provider.prefetch(query, session_id="hermes-session")
    else:
        context = provider.prefetch(query, session_id="hermes-session")
        provider.on_pre_llm_call(user_message=query, session_id="hermes-session", turn_id="t")
    injected = current_turn_injected_citations(history) if evidence is None else evidence
    provider.on_post_llm_call(user_message=query, assistant_message=assistant,
                              session_id="hermes-session", turn_id="t", injected_citations=injected)
    return context


def _provider(client=None):
    client = client or FakeClient()
    provider = HermesMemoryProviderCore(client=client)
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    return provider, client


def test_pre_llm_call_never_acknowledges_even_when_prefetch_already_returned() -> None:
    provider, client = _provider()
    provider.prefetch("Compare the retrieval contract.", session_id="hermes-session")
    provider.on_pre_llm_call(user_message="Compare the retrieval contract.", session_id="hermes-session")
    assert "adapter.proactive_ack" not in [method for method, _ in client.calls]


def test_host_order_injected_evidence_acks_without_used_feedback() -> None:
    provider, client = _provider()
    query = "Compare the retrieval contract."
    history = [{"role": "assistant", "content": "earlier"},
               {"role": "user", "content": query, "api_content": query + "\n<memory-context>[" + _CITE + "]</memory-context>"},
               {"role": "assistant", "content": "", "tool_calls": []}, {"role": "tool", "content": "x"}]
    _hermes_turn(provider, query=query, assistant="Answer without citations.", history=history)
    ack = next(params for method, params in client.calls if method == "adapter.proactive_ack")
    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert ack["injected_citations"] == [_CITE] and ack["decision_id"] == "pd:hermes-turn"
    assert terminal["used_citations"] == []
    methods = [method for method, _ in client.calls]
    assert methods.index("adapter.proactive_ack") < methods.index("adapter.proactive_terminal")


def test_returned_but_not_injected_context_is_never_acknowledged() -> None:
    provider, client = _provider()
    query = "Compare the retrieval contract."
    # Host dropped the prefetch (timeout/spill/MoA): no api_content sidecar.
    history = [{"role": "user", "content": query}]
    _hermes_turn(provider, query=query, assistant="Answer.", history=history)
    methods = [method for method, _ in client.calls]
    assert "adapter.proactive_ack" not in methods
    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert terminal["used_citations"] == []


def test_assistant_citation_of_this_decision_proves_delivery_and_use() -> None:
    provider, client = _provider()
    _hermes_turn(provider, query="Compare the retrieval contract.",
                 assistant=f"Used [{_CITE}].", history=[{"role": "user", "content": "x"}])
    ack = next(params for method, params in client.calls if method == "adapter.proactive_ack")
    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert ack["injected_citations"] == [_CITE]
    assert terminal["used_citations"] == [_CITE]


def test_foreign_or_forged_citations_are_not_delivery_evidence() -> None:
    provider, client = _provider()
    foreign = "pm:0000000000000000ffff"
    _hermes_turn(provider, query="Compare the retrieval contract.", assistant=f"See [{foreign}].",
                 evidence=[foreign, "not-a-citation", 7])
    assert "adapter.proactive_ack" not in [method for method, _ in client.calls]
    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert terminal["used_citations"] == []


def test_failed_ack_cannot_carry_used_feedback() -> None:
    class AckFails(FakeClient):
        def call_or_bypass(self, method, params):
            if method == "adapter.proactive_ack":
                self.calls.append((method, params))
                return {"ok": True, "result": {"ok": False, "bypassed": True}}
            return super().call_or_bypass(method, params)

    provider, client = _provider(AckFails())
    _hermes_turn(provider, query="Compare the retrieval contract.", assistant=f"Used [{_CITE}].", evidence=[])
    assert not [params for method, params in client.calls if method == "adapter.proactive_terminal"]
    assert provider._outbox.status()["pending_deliveries"] == 1


def test_normalized_host_query_binds_by_unique_citation_evidence() -> None:
    provider, client = _provider()
    # Hermes strips skill scaffolding before prefetch; the hook sees the raw message.
    provider.on_pre_llm_call(user_message="/skill work\nCompare the retrieval contract.", session_id="hermes-session")
    provider.prefetch("Compare the retrieval contract.", session_id="hermes-session")
    provider.on_post_llm_call(user_message="/skill work\nCompare the retrieval contract.",
                              assistant_message="ok", session_id="hermes-session", turn_id="t",
                              injected_citations=[_CITE])
    ack = next(params for method, params in client.calls if method == "adapter.proactive_ack")
    assert ack["decision_id"] == "pd:hermes-turn"


def test_current_turn_evidence_reads_only_newest_user_message() -> None:
    class Guarded(list):
        def __iter__(self):
            raise AssertionError("full Hermes history must not be iterated")

    older = {"role": "user", "content": "old", "api_content": "old [pm:1111111111111111aaaa]"}
    newest = {"role": "user", "content": [{"type": "text", "text": "q"},
                                          {"type": "text", "text": "<memory-context>" + _CITE + "</memory-context>"}]}
    history = Guarded([older, {"role": "assistant", "content": "a"}, newest, {"role": "tool", "content": "t"}])
    assert current_turn_injected_citations(history) == [_CITE]
    assert current_turn_injected_citations(None) == []
    assert current_turn_injected_citations([{"role": "user", "content": "plain"}]) == []
    assert host_message_text([{"type": "text", "text": "a"}, "b", {"type": "image"}]) == "a\nb"


def test_pre_api_request_snapshot_acks_when_post_history_is_cleaned() -> None:
    """Hermes persist cleanup may drop api_content before post_llm_call.

    The exact request sent to the model still carries the injected context.
    Snapshot that payload at pre_api_request; do not treat a cleaned later
    history as proof that the prefetch was dropped.
    """
    provider, client = _provider()
    query = "Compare the retrieval contract."
    request_messages = [
        {"role": "assistant", "content": "earlier"},
        {"role": "user", "content": query + "\n<memory-context>[" + _CITE + "]</memory-context>"},
    ]
    provider.on_pre_llm_call(user_message=query, session_id="hermes-session", turn_id="t")
    provider.prefetch(query, session_id="hermes-session")
    assert provider.observe_model_facing_request(
        request_messages=request_messages, session_id="hermes-session", turn_id="t",
    ) == [_CITE]
    # Post-finalizer history no longer has the sidecar or injected bytes.
    provider.on_post_llm_call(
        user_message=query, assistant_message="Answer without citations.",
        session_id="hermes-session", turn_id="t", injected_citations=[],
    )
    ack = next(params for method, params in client.calls if method == "adapter.proactive_ack")
    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert ack["injected_citations"] == [_CITE] and ack["decision_id"] == "pd:hermes-turn"
    assert terminal["used_citations"] == []


def test_pre_api_request_without_citations_does_not_ack_offered_prefetch() -> None:
    provider, client = _provider()
    query = "Compare the retrieval contract."
    provider.on_pre_llm_call(user_message=query, session_id="hermes-session", turn_id="t")
    provider.prefetch(query, session_id="hermes-session")
    assert provider.observe_model_facing_request(
        request_messages=[{"role": "user", "content": query}],
        session_id="hermes-session", turn_id="t",
    ) == []
    provider.on_post_llm_call(
        user_message=query, assistant_message="Answer.",
        session_id="hermes-session", turn_id="t", injected_citations=[],
    )
    methods = [method for method, _ in client.calls]
    assert "adapter.proactive_ack" not in methods
    terminal = next(params for method, params in client.calls if method == "adapter.proactive_terminal")
    assert terminal["used_citations"] == []


def test_hook_bridge_passes_current_turn_evidence(monkeypatch) -> None:
    import integrations.hermes.eimemory_hook as hook_module  # noqa: F401  (import path check only)
    source = open(hook_module.__file__, encoding="utf-8").read()
    assert "current_turn_injected_citations(kwargs.get(\"conversation_history\"))" in source
    assert "injected_citations=injected" in source
    assert "register_hook(\"pre_api_request\", pre_api_request)" in source
    assert "observe_model_facing_request" in source
    assert "request_messages=kwargs.get(\"request_messages\")" in source


def test_explicit_recall_tool_uses_its_own_long_timeout_client(monkeypatch) -> None:
    from eimemory.adapters.hermes import provider_core

    built = []

    class Client:
        def __init__(self, timeout):
            self.timeout_seconds = timeout
            self.calls = []

        def call_or_bypass(self, method, params):
            self.calls.append(method)
            return {"ok": True, "result": {"ok": True}}

    def fake_from_env(*, hermes_home="", timeout_seconds=None):
        client = Client(timeout_seconds if timeout_seconds is not None else 11.5)
        built.append(client)
        return client

    monkeypatch.setattr(provider_core, "hermes_client_from_env", fake_from_env)
    monkeypatch.setenv("EIMEMORY_ADAPTER_TIMEOUT_SECONDS", "11.5")
    monkeypatch.delenv("EIMEMORY_EXPLICIT_RECALL_TIMEOUT_SECONDS", raising=False)
    provider = HermesMemoryProviderCore()
    provider.initialize("hermes-session", agent_workspace="embodied", agent_context="primary")
    hot, explicit = built[0], built[1]
    assert hot is not explicit and explicit.timeout_seconds == 30.0
    provider._handle_tool_call("eimemory_recall", {"query": "What does Borealis require?"})
    assert explicit.calls == ["adapter.prefetch"] and "adapter.prefetch" not in hot.calls
