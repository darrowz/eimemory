from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import math
import re
from typing import Any

from eimemory.contracts.memory_scope import is_task_scoped_memory
from eimemory.knowledge.l1_prompts import EXTRACT_MEMORIES_SYSTEM_PROMPT
from eimemory.persona.correction import correction_from_user_text, persona_feedback_from_user_text


# Tencent L1 types: persona / episodic / instruction.
L1_ATOM_TYPES = frozenset({"persona", "episodic", "instruction", "fact"})

_ASSISTANT_CONCLUSION_PREFIX = "助手结论："
_ASSISTANT_OBSERVATION_PREFIX = "助手根据"


class L1ExtractorUnavailable(RuntimeError):
    """The configured L1 extractor did not produce an authoritative result."""
# Captured turns start with User:. A blank user section must stay blank;
# whitespace after a role label cannot consume the next role's newline.
_USER_LINE = re.compile(r"\AUser:[^\S\r\n]*(.*?)(?=\r?\nAssistant:|\Z)", re.DOTALL)
_ASSISTANT_LINE = re.compile(r"(?:^|\n)Assistant:[^\S\r\n]*(.*?)(?=\r?\nUser:|\Z)", re.DOTALL)
_ONE_SHOT = re.compile(
    r"(这次|本单|帮我翻译|帮我看看这个|帮我查|看一下|看下github|hello|hi\b|你好[啊吗]?)$"
)
_QUESTION = re.compile(
    r"(吗|呢|怎么样|如何|行不行|可不可以|什么时候|为什么|哪[个里]|是否|合适)\s*[?？]?\s*$"
)
_SECRET = re.compile(
    r"(ssh-ed25519|ssh-rsa|BEGIN OPENSSH|BEGIN PRIVATE KEY|password\s*=|token\s*=|vless://|api[_-]?key)",
    re.I,
)
_CRON_WRAP = re.compile(r"\[IMPORTANT: You are running as a scheduled cron", re.I)
_INSTRUCTION_MARKERS = (
    "以后都",
    "以后回答",
    "以后不要",
    "以后别",
    "从现在开始",
    "不要再",
    "别再",
    "先给结论",
    "希望你以后",
)
_PERSONA_MARKERS = (
    "沟通风格",
    "讨厌废话",
    "我这个人",
    "饮食禁忌",
    "我是学",
)
_DEVICE_FACT = re.compile(r'^我(?:现在|目前)?(?:使用|用|拥有)的?(?:手机|电话|电脑|笔记本|路由器).{0,12}(?:是|为|型号)', re.I)
_EPISODIC_MARKERS = ("决定了", "已完成", "签约", "上线了")
_FACT_MARKERS = re.compile(
    r"分工|负责|负责人|归属|属于|对应|账号|帐号|联系人|"
    r"由.{0,24}(?:负责|管理)|(?:账号|帐号).{0,24}(?:是|属于|归|对应)",
    re.I,
)


@dataclass(frozen=True, slots=True)
class L1Atom:
    text: str
    title: str
    memory_type: str
    semantic_key: str
    category: str
    source_message_ids: tuple[str, ...] = ()
    temporal_proposal: dict | None = None


# Backward-compatible alias used by earlier turn-sediment callers.
DistilledFact = L1Atom


def extract_l1_atoms(
    *,
    user_text: str = "",
    assistant_text: str = "",
    turn_text: str = "",
    source_message_ids: tuple[str, ...] | list[str] | None = None,
    llm: object | None = None,
    use_llm: bool = False,
    fallback_heuristic: bool = True,
    diagnostics_sink: dict[str, Any] | None = None,
) -> list[L1Atom]:
    """Extract Tencent-style L1 atoms from an L0 turn. Chatter returns empty."""

    diagnostics = diagnostics_sink if diagnostics_sink is not None else {}
    diagnostics.update({
        "input_admission": "unknown",
        "input_reason": "accepted",
        "model_called": False,
        "raw_candidate_count": None,
        "admitted_count": None,
        "filter_reason_counts": {},
        "extractor": "unknown",
    })
    user, assistant = _split_turn(user_text=user_text, assistant_text=assistant_text, turn_text=turn_text)
    supplied_ids = source_message_ids if source_message_ids is not None else ()
    if (not isinstance(supplied_ids, (list, tuple))
            or any(not isinstance(item, str) or not item.strip() for item in supplied_ids)):
        raise ValueError("l1_source_message_ids_invalid")
    ids = tuple(dict.fromkeys(item.strip() for item in supplied_ids))
    image_report = _image_device_report(user, assistant, ids)
    if image_report is not None:
        diagnostics.update(input_admission="accepted", extractor="image_observation", admitted_count=1)
        return [image_report]
    # A question-only user turn can still carry a durable assistant conclusion
    # ("国外小型代采购还能做吗" → the assistant's judgment). Let the LLM see it,
    # but admit only atoms attributed to the assistant. An empty user stays
    # rejected, and the heuristic fallback never reads assistant text.
    assistant_only = False
    if not user or _reject_l1_input(user, use_llm=use_llm):
        reason = _input_rejection_reason(user, use_llm=use_llm)
        if not (user and assistant and use_llm and reason == "input_question_only"):
            diagnostics.update(input_admission="rejected", input_reason=reason, admitted_count=0)
            return []
        assistant_only = True
    if _DEVICE_FACT.search(user) and re.search(r'\bIMEI\b|序列号|\bserial(?: number)?\b', user, re.I):
        diagnostics.update(input_admission="rejected", input_reason="device_identifier", admitted_count=0)
        return []
    diagnostics["input_admission"] = "accepted"
    if use_llm:
        client = llm
        if client is None:
            from eimemory.llm.hermes_adapter import resolve_l1_llm_client

            client = resolve_l1_llm_client()
        if client is None:
            if not fallback_heuristic:
                raise L1ExtractorUnavailable("l1_llm_unavailable")
        else:
            try:
                extracted = _extract_with_llm(client, user=user, assistant=assistant, source_message_ids=ids,
                                              diagnostics_sink=diagnostics, assistant_only=assistant_only)
            except Exception as exc:
                if not fallback_heuristic:
                    raise L1ExtractorUnavailable(
                        f"l1_llm_failed:{type(exc).__name__}"
                    ) from exc
            else:
                # [] is an authoritative "no durable memory in this turn".
                # None means the provider/output contract was unusable.
                if extracted is not None:
                    return extracted
                if not fallback_heuristic:
                    raise L1ExtractorUnavailable("l1_llm_invalid_output")
    if assistant_only:
        # Only the LLM may read an assistant conclusion out of a question turn.
        diagnostics.update(extractor="none", admitted_count=0)
        return []
    # Heuristics cannot split a task constraint from a standing preference.
    diagnostics["extractor"] = "heuristic"
    if is_task_scoped_memory(user):
        diagnostics.update(admitted_count=0, filter_reason_counts={"task_scope": 1})
        return []
    atom_type = _classify_atom_type(user)
    if atom_type is None:
        diagnostics["admitted_count"] = 0
        return []
    feedback = persona_feedback_from_user_text(user)
    correction = feedback or correction_from_user_text(user)
    if atom_type == "instruction":
        raw = user if len(user) >= 8 else str(correction.rule_candidate or user).strip()
        text = raw if raw.startswith(("用户要求", "用户希望")) else f"用户要求 AI {raw.rstrip('。')}。"
    elif atom_type == "persona" and _DEVICE_FACT.search(user):
        text = "用户" + user[1:]
    elif atom_type == "persona":
        from eimemory.identity import operator_subject_prefix

        text = user if user.startswith("用户（") or user.startswith("用户(") else f"{operator_subject_prefix()}{user.rstrip('。')}。"
    else:
        text = user
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        diagnostics["admitted_count"] = 0
        return []
    title = text[:72]
    diagnostics["admitted_count"] = 1
    return [
        L1Atom(
            text=text,
            title=title,
            memory_type=atom_type,
            semantic_key=semantic_key(memory_type=atom_type, title=title),
            category=atom_type,
            source_message_ids=ids,
        )
    ]


def _image_device_report(user: str, assistant: str, ids: tuple[str, ...]) -> L1Atom | None:
    """Retain a bounded, attributed image observation, never a guessed persona.

    The image question is deliberately not treated as a durable user statement.
    Only explicit ownership and labeled model fields in its answer qualify.
    """
    if not re.search(r'\[\d+ image\]|\[Image attached at:', user):
        return None
    clean = assistant.replace('**', '')
    owner = re.match(r'\s*([^，,。\n]{1,24})[，,]这是你的手机[^。\n]{0,40}(?:关于本机|关于手机)', clean)
    if not owner:
        return None
    fields = re.findall(r'(?:^|\n)\s*[-*]?\s*(机型|型号代码)[:：]\s*([^\n。]+)', clean)
    fields = [(key, value.strip()) for key, value in fields
              if 1 < len(value.strip()) <= 80
              and not re.search(r'未知|不明|可能|[？?]|IMEI|序列号|serial', value, re.I)]
    if not fields:
        return None
    text = f'助手根据图片描述：{owner.group(1)}的手机' + '，'.join(f'{k}：{v}' for k, v in fields) + '。'
    return L1Atom(text=text, title=text[:72], memory_type='episodic',
                  semantic_key=semantic_key(memory_type='episodic', title=text[:72]),
                  category='episodic', source_message_ids=ids)


def distill_turn(*, user_text: str = "", assistant_text: str = "", turn_text: str = "") -> L1Atom | None:
    atoms = extract_l1_atoms(user_text=user_text, assistant_text=assistant_text, turn_text=turn_text)
    return atoms[0] if atoms else None


def semantic_key(*, memory_type: str, title: str) -> str:
    normalized = re.sub(r"\s+", " ", f"{memory_type}:{title}".strip().lower())
    return "sk:" + sha256(normalized.encode("utf-8", errors="replace")).hexdigest()[:24]


def _extract_with_llm(client: object, *, user: str, assistant: str, source_message_ids: tuple[str, ...],
                      diagnostics_sink: dict[str, Any] | None = None,
                      assistant_only: bool = False) -> list[L1Atom] | None:
    complete = getattr(client, "complete", None)
    if not callable(complete):
        return None
    diagnostics = diagnostics_sink if diagnostics_sink is not None else {}
    diagnostics.update(model_called=True, extractor="llm")
    result = complete(
        system_prompt=EXTRACT_MEMORIES_SYSTEM_PROMPT,
        user_prompt=(
            "【上一个情境】无\n"
            f"【权威来源消息ID】{json.dumps(list(source_message_ids), ensure_ascii=False)}\n"
            f"【原始USER文本SHA256】{sha256(user.encode('utf-8')).hexdigest()}\n"
            f"【背景消息】无\n【待提取的新消息】\nUSER:\n{user}\n\nASSISTANT:\n{assistant}"
        ),
        json_mode=True,
    )
    text = str(getattr(result, "text", "") or "").strip()
    if not text:
        return None
    payload = json.loads(text)
    memories: list[dict] = []
    if isinstance(payload, dict):
        wrappers = [key for key in ("memories", "items", "scenes") if key in payload]
        if len(wrappers) != 1:
            return None
        payload = payload[wrappers[0]]
    if not isinstance(payload, list):
        return None
    for item in payload:
        if not isinstance(item, dict):
            return None
        if "memories" in item:
            if (not isinstance(item["memories"], list)
                    or any(not isinstance(entry, dict) for entry in item["memories"])):
                return None
            memories.extend(item["memories"])
        else:
            memories.append(item)
    # Validate the complete model schema before treating its count as known.
    prepared: list[tuple[str, str, float, tuple[str, ...], dict | None]] = []
    for item in memories:
        if not isinstance(item.get("content"), str) or not item["content"].strip():
            return None
        if not isinstance(item.get("type"), str):
            return None
        content = re.sub(r"\s+", " ", item["content"].strip())
        atom_type = item["type"].strip().lower()
        if atom_type not in L1_ATOM_TYPES or type(item.get("priority")) not in (int, float):
            return None
        try:
            priority = float(item["priority"])
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(priority) or not 0 <= priority <= 100:
            return None
        # A model may select from the captured input, never manufacture evidence.
        requested_ids = item.get("source_message_ids", [])
        if (not isinstance(requested_ids, (list, tuple))
                or any(not isinstance(value, str) or not value.strip() for value in requested_ids)):
            return None
        source_ids = tuple(dict.fromkeys(value.strip() for value in requested_ids)) or source_message_ids
        if any(value not in source_message_ids for value in source_ids):
            return None
        temporal = item.get("temporal") if "temporal" in item else None
        if "temporal" in item and type(temporal) is not dict:
            temporal = {"invalid": True}
        prepared.append((content, atom_type, priority, source_ids, temporal))
    diagnostics["raw_candidate_count"] = len(prepared)
    atoms: list[L1Atom] = []
    filters: dict[str, int] = {}
    for content, atom_type, priority, source_ids, temporal in prepared:
        min_priority = {
            "instruction": 70,
            "persona": 50,
            "episodic": 60,
            "fact": 60,
        }.get(atom_type, 101)
        if priority < min_priority:
            filters["priority_below_threshold"] = filters.get("priority_below_threshold", 0) + 1
            continue
        if _reject_extract(content):
            filters["content_rejected"] = filters.get("content_rejected", 0) + 1
            continue
        if atom_type in {"persona", "instruction"} and (
            is_task_scoped_memory(user) or is_task_scoped_memory(content)
        ):
            filters["task_scope"] = filters.get("task_scope", 0) + 1
            continue
        assistant_attributed = content.startswith(_ASSISTANT_CONCLUSION_PREFIX) or content.startswith(
            _ASSISTANT_OBSERVATION_PREFIX
        )
        if assistant_only and not assistant_attributed:
            filters["question_turn_unattributed"] = filters.get("question_turn_unattributed", 0) + 1
            continue
        if assistant_attributed and atom_type not in {"fact", "episodic"}:
            filters["assistant_attribution_type"] = filters.get("assistant_attribution_type", 0) + 1
            continue
        if atom_type == "instruction" and not content.startswith(("用户要求", "用户希望")):
            filters["instruction_prefix"] = filters.get("instruction_prefix", 0) + 1
            continue
        if atom_type == "persona" and not content.startswith(("用户（", "用户(")):
            filters["persona_prefix"] = filters.get("persona_prefix", 0) + 1
            continue
        title = content[:72]
        atoms.append(
            L1Atom(
                text=content,
                title=title,
                memory_type=atom_type,
                semantic_key=semantic_key(memory_type=atom_type, title=title),
                category=atom_type,
                source_message_ids=source_ids,
                temporal_proposal=temporal,
            )
        )
    diagnostics.update(admitted_count=len(atoms), filter_reason_counts=filters)
    return atoms



def assistant_attribution_for(text: str) -> str | None:
    """Return a stable attribution tag for assistant-attributed L1 text."""

    compact = str(text or "").strip()
    if compact.startswith(_ASSISTANT_CONCLUSION_PREFIX):
        return "assistant_conclusion"
    if compact.startswith(_ASSISTANT_OBSERVATION_PREFIX):
        return "assistant_observation"
    return None


def _split_turn(*, user_text: str, assistant_text: str, turn_text: str) -> tuple[str, str]:
    user = str(user_text or "").strip()
    assistant = str(assistant_text or "").strip()
    blob = str(turn_text or "").strip()
    if not user and blob:
        match = _USER_LINE.search(blob)
        if match:
            user = match.group(1).strip()
    if not assistant and blob:
        match = _ASSISTANT_LINE.search(blob)
        if match:
            assistant = match.group(1).strip()
    return user, assistant


def _reject_extract(user: str, *, max_chars: int = 280) -> bool:
    compact = re.sub(r"\s+", " ", user).strip()
    if len(compact) < 6 or len(compact) > max_chars:
        return True
    if _CRON_WRAP.search(compact) or _SECRET.search(compact):
        return True
    if compact in {"好的", "收到", "谢谢", "ok", "OK"}:
        return True
    lowered = compact.lower()
    if _ONE_SHOT.search(compact) or _ONE_SHOT.search(lowered):
        return True
    if _QUESTION.search(compact):
        return True
    if compact.endswith("?") or compact.endswith("？"):
        return True
    if compact.startswith(("查", "查询", "新查询")):
        return True
    if "看下" in compact or "帮我看" in compact:
        return True
    return False


def _reject_l1_input(user: str, *, use_llm: bool) -> bool:
    """Keep a trailing question from erasing a separate user statement.

    This admits the complete original turn to the configured extractor; it
    neither turns a question into a fact nor manufactures a memory itself.
    The deterministic fallback remains conservative about mixed messages.
    """
    maximum = 12_000 if use_llm else 280
    if not _reject_extract(user, max_chars=maximum):
        return False
    compact = re.sub(r"\s+", " ", user).strip()
    if (not use_llm or len(compact) < 6 or len(compact) > maximum
            or _CRON_WRAP.search(compact) or _SECRET.search(compact)):
        return True
    if not (_QUESTION.search(compact) or compact.endswith(("?", "？"))):
        return True
    # Only a separately delimited, non-question segment can rescue a mixed
    # turn. Keep punctuation while checking, so an earlier question cannot
    # become a statement when it is split off.
    segments = re.findall(r"[^。.!！?？;；\n]+(?:[。.!！?？;；\n]|\Z)", user)
    for segment in segments:
        if segment.rstrip().endswith(("?", "？")):
            continue
        statement = segment.strip().rstrip("。.!！;；").strip()
        if statement and not _reject_extract(statement, max_chars=maximum):
            return False
    return True


def _input_rejection_reason(user: str, *, use_llm: bool) -> str:
    """Fixed diagnostics for a rejection already taken by the input branch."""
    compact = re.sub(r"\s+", " ", user).strip()
    if not compact:
        return "empty_user"
    if len(compact) < 6:
        return "input_too_short"
    if len(compact) > (12_000 if use_llm else 280):
        return "input_oversized"
    if _CRON_WRAP.search(compact):
        return "input_cron_wrapper"
    if _SECRET.search(compact):
        return "input_sensitive"
    if _QUESTION.search(compact) or compact.endswith(("?", "？")):
        return "input_question_only"
    return "input_non_memory"


def _is_chatter(user: str) -> bool:
    return _reject_extract(user)


def _classify_atom_type(user: str) -> str | None:
    if any(marker in user for marker in _INSTRUCTION_MARKERS):
        return "instruction"
    if _DEVICE_FACT.search(user):
        from eimemory.retrieval.answer_requirements import requested_attribute, supports_requested_attribute
        attribute = requested_attribute(user + "是什么型号？")
        if attribute and supports_requested_attribute(attribute, user):
            return "persona"
    if any(marker in user for marker in _PERSONA_MARKERS):
        return "persona"
    if any(marker in user for marker in _EPISODIC_MARKERS) and "这次" not in user:
        return "episodic"
    if _FACT_MARKERS.search(user):
        return "fact"
    feedback = persona_feedback_from_user_text(user)
    if feedback is None:
        return None
    if feedback.category in {"verbosity", "tone", "latency", "memory"}:
        return "instruction"
    if feedback.category in {"correctness", "resourcefulness"}:
        return "instruction"
    return "persona"
