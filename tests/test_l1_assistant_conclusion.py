"""L1 may keep attributed assistant conclusions; never as user statements."""

from __future__ import annotations

from contextlib import closing

from eimemory.api.memory import MemoryAPI
from eimemory.knowledge.l1_pipeline import L1_EXTRACT_VERSION, extract_l1_from_l0_record
from eimemory.knowledge.sediment import assistant_attribution_for, extract_l1_atoms
from eimemory.llm.command_client import LLMResult
from eimemory.metadata import business_metadata
from eimemory.models.records import RecordEnvelope, ScopeRef
from eimemory.recall.indexing import build_recall_index_document
from eimemory.recall.loadout import assemble_loadout
from eimemory.storage.runtime_store import RuntimeStore


SCOPE = ScopeRef(tenant_id="default", user_id="u1", agent_id="a1", workspace_id="w1")


class _FakeLLM:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0
        self.last_system = ""
        self.last_user = ""

    def complete(self, *, system_prompt: str, user_prompt: str, json_mode: bool = False):
        del json_mode
        self.calls += 1
        self.last_system = system_prompt
        self.last_user = user_prompt
        return LLMResult(text=self.text, provider_id="hermes", model_id="hermes/configured")


def _payload(content: str, atom_type: str = "fact", priority: int = 85) -> str:
    import json

    return json.dumps(
        [
            {
                "scene_name": "research",
                "message_ids": ["m1"],
                "memories": [
                    {
                        "content": content,
                        "type": atom_type,
                        "priority": priority,
                        "source_message_ids": ["m1"],
                    }
                ],
            }
        ],
        ensure_ascii=False,
    )


def test_prompt_allows_attributed_assistant_conclusion_not_as_user_claim() -> None:
    fake = _FakeLLM(
        _payload("助手结论：通用国外小单代采购不建议做，仅指定链接数量的窄场景可做。")
    )
    atoms = extract_l1_atoms(
        user_text="小马去研究下利用中国供应链做国外小型代采购业务",
        assistant_text="通用的「国外小单代采购」别做。没有指定客户就别注册。",
        source_message_ids=["m1"],
        llm=fake,
        use_llm=True,
        fallback_heuristic=False,
    )
    assert fake.calls == 1
    assert "助手结论：" in fake.last_system
    assert "不得把助手回复当作用户陈述" in fake.last_system
    assert len(atoms) == 1
    assert atoms[0].memory_type == "fact"
    assert atoms[0].text.startswith("助手结论：")
    assert assistant_attribution_for(atoms[0].text) == "assistant_conclusion"


def test_assistant_conclusion_as_persona_is_filtered() -> None:
    fake = _FakeLLM(_payload("助手结论：以后少说废话。", atom_type="persona", priority=90))
    diagnostics: dict = {}
    atoms = extract_l1_atoms(
        user_text="小马去研究下利用中国供应链做国外小型代采购业务",
        assistant_text="以后少说废话。",
        source_message_ids=["m1"],
        llm=fake,
        use_llm=True,
        fallback_heuristic=False,
        diagnostics_sink=diagnostics,
    )
    assert atoms == []
    assert diagnostics.get("filter_reason_counts", {}).get("assistant_attribution_type") == 1


def test_empty_user_still_rejects_assistant_only_turn() -> None:
    fake = _FakeLLM(_payload("助手结论：通用代采购别做。"))
    diagnostics: dict = {}
    assert (
        extract_l1_atoms(
            turn_text="User: \nAssistant: 通用代采购别做。",
            source_message_ids=["m1"],
            llm=fake,
            use_llm=True,
            fallback_heuristic=False,
            diagnostics_sink=diagnostics,
        )
        == []
    )
    assert fake.calls == 0
    assert diagnostics["input_reason"] == "empty_user"


def test_persisted_assistant_conclusion_is_primary_and_kept_in_loadout(tmp_path) -> None:
    text = (
        "User: 小马去研究下利用中国供应链做国外小型代采购业务\n"
        "Assistant: 通用的「国外小单代采购」别做。只有指定链接和数量的窄缝值得看。"
    )
    conclusion = "助手结论：通用国外小单代采购不建议做，仅指定链接数量的窄场景可做。"
    assert L1_EXTRACT_VERSION == "l1_extract.v4"
    with closing(RuntimeStore(tmp_path)) as store:
        parent = store.append(
            RecordEnvelope.create(
                kind="memory",
                title="Hermes completed turn",
                summary=text,
                content={"text": text, "memory_type": "conversation"},
                scope=SCOPE,
                source="hermes.memory",
                source_id="hermes",
                meta={
                    "memory_layer": "l0",
                    "capture_origin": "turn_sync",
                    "memory_type": "conversation",
                    "session_id": "s1",
                    "turn_id": "t1",
                },
            )
        )
        fake = _FakeLLM(_payload(conclusion).replace('"m1"', f'"{parent.record_id}"'))
        written = extract_l1_from_l0_record(
            MemoryAPI(store), parent, use_llm=True, llm=fake, fallback_heuristic=False
        )
        assert len(written) == 1
        atom = store.get_by_exact_ref(written[0]["record_id"], scope=SCOPE, source_id="hermes")
        meta = business_metadata(atom.meta)
        assert atom.summary.startswith("助手结论：")
        assert meta["source_role"] == "assistant"
        assert meta["attribution"] == "assistant_conclusion"
        assert meta["l1_type"] == "fact"
        doc = build_recall_index_document(atom)
        assert doc.lane == "primary"
        assert doc.memory_type == "fact"
        loadout = assemble_loadout(
            [
                {
                    "memory_type": "fact",
                    "title": atom.title,
                    "summary": atom.summary,
                    "record_id": atom.record_id,
                },
                {
                    "memory_type": "conversation",
                    "title": parent.title,
                    "summary": parent.summary,
                    "record_id": parent.record_id,
                },
            ],
            limit=5,
        )
        ids = [item["record_id"] for item in loadout["items"]]
        assert atom.record_id in ids
        assert parent.record_id not in ids


def test_question_only_user_still_extracts_attributed_assistant_conclusion() -> None:
    fake = _FakeLLM(
        _payload(
            "助手结论：通用的国外小单代采购缺乏稳定利润。",
            atom_type="episodic",
        )
    )
    diagnostics: dict = {}
    atoms = extract_l1_atoms(
        user_text="国外小型代采购还能做吗",
        assistant_text="通用的国外小单代采购缺乏稳定利润，较可行的是窄市场。",
        source_message_ids=["m1"],
        llm=fake,
        use_llm=True,
        fallback_heuristic=False,
        diagnostics_sink=diagnostics,
    )
    assert fake.calls == 1
    assert diagnostics["input_admission"] == "accepted"
    assert [atom.text for atom in atoms] == ["助手结论：通用的国外小单代采购缺乏稳定利润。"]


def test_question_only_user_drops_unattributed_model_atoms() -> None:
    fake = _FakeLLM(_payload("用户想做国外小型代采购。", atom_type="fact"))
    diagnostics: dict = {}
    atoms = extract_l1_atoms(
        user_text="国外小型代采购还能做吗",
        assistant_text="通用代采购别做。",
        source_message_ids=["m1"],
        llm=fake,
        use_llm=True,
        fallback_heuristic=False,
        diagnostics_sink=diagnostics,
    )
    assert fake.calls == 1
    assert atoms == []
    assert diagnostics.get("filter_reason_counts", {}).get("question_turn_unattributed") == 1
