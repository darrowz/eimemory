"""Undated attributed assistant conclusions stay on the ordinary recall route."""

from __future__ import annotations

from contextlib import closing

from eimemory.api.memory import MemoryAPI
from eimemory.knowledge import chat_temporal as temporal
from eimemory.knowledge.chat_temporal import (
    KEY,
    _ordinary_undated_assistant_conclusion,
    ground_assertion,
)
from eimemory.knowledge.l1_pipeline import extract_l1_from_l0_record
from eimemory.llm.command_client import LLMResult
from eimemory.metadata import business_metadata
from eimemory.models.records import RecordEnvelope, ScopeRef
from eimemory.storage.runtime_store import RuntimeStore


SCOPE = ScopeRef(tenant_id="default", user_id="u1", agent_id="a1", workspace_id="w1")
CONCLUSION_WITH_SHIWEI = (
    "助手结论：通用的国外小单代采购缺乏稳定利润，较可行的窄市场是为已指定"
    "中国商品链接和数量的国外小企业提供采购、验货、集运及按真实品名出口服务。"
)


def test_undated_assistant_conclusion_is_not_unresolved_temporal_fact() -> None:
    user = "国外小型代采购还能做吗"
    assert _ordinary_undated_assistant_conclusion(
        CONCLUSION_WITH_SHIWEI, user, source_role="assistant"
    )
    assert ground_assertion(user, CONCLUSION_WITH_SHIWEI) is None


def test_dated_or_corrected_assistant_conclusion_stays_managed() -> None:
    cases = [
        (
            "自2024-01-01起国外代采购别做了吗",
            "助手结论：自2024-01-01起通用国外小单代采购不可行。",
        ),
        (
            "更正一下代采购结论",
            "助手结论：更正：指定链接数量的窄场景仍可做。",
        ),
        (
            "代采购还能做吗",
            "助手结论：撤回：此前不做的判断作废。",
        ),
    ]
    for user, conclusion in cases:
        assert not _ordinary_undated_assistant_conclusion(
            conclusion, user, source_role="assistant"
        )
        grounding = ground_assertion(user, conclusion)
        assert grounding is not None
        assert grounding.get("state") == "unresolved"
        assert grounding.get("schema") == KEY


def test_user_turn_with_date_keeps_conclusion_off_ordinary_exemption() -> None:
    user = "自2024-06-01起代采购还能做吗"
    assert not _ordinary_undated_assistant_conclusion(
        CONCLUSION_WITH_SHIWEI, user, source_role="assistant"
    )
    grounding = ground_assertion(user, CONCLUSION_WITH_SHIWEI)
    assert grounding is not None
    assert grounding.get("state") == "unresolved"


def test_non_assistant_text_is_unchanged() -> None:
    user = "石湾项目预算是多少"
    text = "石湾项目预算是14万元。"
    assert not _ordinary_undated_assistant_conclusion(text, user, source_role="assistant")
    assert not _ordinary_undated_assistant_conclusion(text, user)


def test_existing_unresolved_marker_on_undated_conclusion_stays_ordinary(tmp_path) -> None:
    user = "国外小型代采购还能做吗"
    assistant = "通用的国外小单代采购缺乏稳定利润，较可行的是窄市场。"
    turn = f"User: {user}\nAssistant: {assistant}"

    class Fake:
        def complete(self, *, system_prompt, user_prompt, json_mode=False):
            import json

            return LLMResult(
                text=json.dumps(
                    [
                        {
                            "scene_name": "research",
                            "message_ids": [parent_id],
                            "memories": [
                                {
                                    "content": CONCLUSION_WITH_SHIWEI,
                                    "type": "fact",
                                    "priority": 85,
                                    "source_message_ids": [parent_id],
                                }
                            ],
                        }
                    ],
                    ensure_ascii=False,
                ),
                provider_id="hermes",
                model_id="hermes/configured",
            )

    with closing(RuntimeStore(tmp_path)) as store:
        parent = store.append(
            RecordEnvelope.create(
                kind="memory",
                title="Hermes completed turn",
                summary=turn,
                content={"text": turn, "memory_type": "conversation"},
                scope=SCOPE,
                source="hermes.memory",
                source_id="hermes",
                meta={
                    "memory_layer": "l0",
                    "capture_origin": "turn_sync",
                    "memory_type": "conversation",
                    "runtime_channel": "hermes",
                    "session_id": "s1",
                    "turn_id": "t1",
                },
            )
        )
        parent_id = parent.record_id
        written = extract_l1_from_l0_record(
            MemoryAPI(store), parent, use_llm=True, llm=Fake(), fallback_heuristic=False
        )
        assert len(written) == 1
        atom = store.get_by_exact_ref(written[0]["record_id"], scope=SCOPE, source_id="hermes")
        meta = business_metadata(atom.meta)
        assert meta.get("source_role") == "assistant"
        assert KEY not in meta
        api = MemoryAPI(store)

        def read_clean(sqlite):
            return temporal._existing_grounding(sqlite, api, atom)

        assert store.read_consistent(read_clean) is None

        stamped = atom
        marker = {"schema": KEY, "state": "unresolved", "user_digest": "deadbeef"}
        stamped.meta[KEY] = marker
        stamped.meta.setdefault("business_meta", {})[KEY] = marker

        def read_stamped(sqlite):
            return temporal._existing_grounding(sqlite, api, stamped)

        assert store.read_consistent(read_stamped) is None
