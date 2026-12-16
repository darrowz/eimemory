"""Admission must score the host request, not Context entities expansion."""
from eimemory.models.records import RecordEnvelope, ScopeRef
from eimemory.recall.lexical import analyze_lexical_signal, _content_query_terms, _extract_terms, _clean_text
from eimemory.retrieval.answer_requirements import admission_query, requested_attribute
from eimemory.retrieval.engine import GovernedRecallEngine


def _engine():
    engine = GovernedRecallEngine.__new__(GovernedRecallEngine)
    engine._relevance_selector_thresholds = {"non_exact_min_grounding": 0.08}
    return engine


def _item(summary: str, *, title: str = "memory") -> RecordEnvelope:
    return RecordEnvelope.create(
        kind="memory",
        title=title,
        summary=summary,
        content={},
        scope=ScopeRef(),
    )


def test_admission_query_strips_context_entities_suffix():
    q = "检查eimemory\nContext entities: eimemory 1.15.26, recall-quality-fixes"
    assert admission_query(q) == "检查eimemory"
    assert admission_query("plain request") == "plain request"
    assert admission_query("") == ""


def test_context_entities_do_not_impose_release_status_attribute():
    expanded = "检查eimemory\nContext entities: eimemory 1.15.26 部署验收"
    assert requested_attribute(expanded) == "release_status"
    assert requested_attribute(admission_query(expanded)) == ""


def test_grounding_uses_admission_query_not_context_entities():
    engine = _engine()
    item = _item("eimemory 召回质量：检查 grounding 与属性门，确认当前部署状态。")
    expanded = "检查eimemory\nContext entities: eimemory 1.15.26, recall-quality-fixes branch tip"
    # Contaminated hint that would previously overrule the diluted score.
    hints = {
        engine._record_key(item): {
            "_fts_arm_present": True,
            "lexical_signal": {"score": 0.02},
            "vector_score": 0.4,
        }
    }
    score_exp, reason_exp = engine._non_exact_grounding_score(
        query=expanded,
        item=item,
        evidence={"vector_match"},
        component_hints_by_ref=hints,
        graph_grounded_ids=set(),
        vector_min_score=0.12,
        explicit_recall_boundary=False,
    )
    score_lit, _ = engine._non_exact_grounding_score(
        query="检查eimemory",
        item=item,
        evidence={"vector_match"},
        component_hints_by_ref={},
        graph_grounded_ids=set(),
        vector_min_score=0.12,
        explicit_recall_boundary=False,
    )
    assert score_exp >= 0.08, (score_exp, reason_exp)
    assert score_lit >= 0.08
    assert score_exp == score_lit


def test_expanded_query_ignores_contaminated_hint_lexical_signal():
    engine = _engine()
    # Record matches host request weakly under expanded dilution but strongly
    # under literal admission; a high contaminated hint must not be required,
    # and a low one must not block.
    item = _item("查看 eimemory 运行状态与召回空结果率")
    expanded = "查看eimemory\nContext entities: " + ", ".join(
        f"entity-{i}-version-1.15.{i}" for i in range(40)
    )
    hints = {
        engine._record_key(item): {
            "_fts_arm_present": True,
            "lexical_signal": {"score": 0.01},
        }
    }
    score, reason = engine._non_exact_grounding_score(
        query=expanded,
        item=item,
        evidence={"vector_match"},
        component_hints_by_ref=hints,
        graph_grounded_ids=set(),
        vector_min_score=0.12,
        explicit_recall_boundary=False,
    )
    assert score >= 0.08, (score, reason)


def test_chinese_content_terms_prefer_nonoverlapping_segments():
    q = "提交推送部署切换到新版本并验收"
    terms = _extract_terms(_clean_text(q))
    content = _content_query_terms(terms, query_text=q)
    # Overlapping bigrams would keep 交推/送部/署切…; non-overlapping drops them.
    assert "交推" not in content
    assert "提交" in content
    assert "推送" in content
    rec = "已经提交并推送了 eimemory 代码，部署切换还在进行"
    assert analyze_lexical_signal(q, rec).score >= 0.08


def test_howto_content_rescoring_still_clears_threshold():
    q = "更换镜头之前应该先做什么？"
    rec = "更换镜头之前应该先清洁卡口并确认对焦"
    assert analyze_lexical_signal(q, rec).score >= 0.08


def test_question_focus_grounds_topic_without_lowering_floor():
    from eimemory.recall.lexical import question_focus_terms

    assert question_focus_terms("现在项目不好干，能有啥副业可以做") == ("副业",)
    assert question_focus_terms("国外小型代采购还能做吗") == ("国外小型代采购",)
    assert question_focus_terms("现在有什么问题") == ()
    assert question_focus_terms("鸿睿现在什么情况") == ()

    engine = _engine()
    conclusion = _item(
        "助手结论：通用的国外小单代采购缺乏稳定利润，较可行的窄市场是为已指定中国商品链接和数量的国外小企业提供采购、验货、集运及按真实品名出口服务。"
    )
    score, reason = engine._non_exact_grounding_score(
        query="国外小型代采购还能做吗",
        item=conclusion,
        evidence=set(),
        component_hints_by_ref={},
        graph_grounded_ids=set(),
        vector_min_score=0.12,
        explicit_recall_boundary=False,
    )
    assert score >= 0.08, (score, reason)
    assert reason == "question_focus"

    unrelated = _item("shitron 已上线，可以通过 SSH 登录查看服务状态。")
    score_u, reason_u = engine._non_exact_grounding_score(
        query="现在项目不好干，能有啥副业可以做",
        item=unrelated,
        evidence=set(),
        component_hints_by_ref={},
        graph_grounded_ids=set(),
        vector_min_score=0.12,
        explicit_recall_boundary=False,
    )
    assert score_u < 0.08, (score_u, reason_u)


def test_question_focus_strips_modal_and_generic_fluff():
    from eimemory.recall.lexical import question_focus_terms

    assert question_focus_terms("可以做副业吗") == ("副业",)
    assert question_focus_terms("内容是什么") == ()
    assert question_focus_terms("鸿睿现在有什么问题可以问") == ()


def test_preamble_project_complaint_does_not_block_side_hustle_focus():
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )
    from eimemory.recall.lexical import question_focus_terms

    q = "现在项目不好干，能有啥副业可以做"
    conclusion = (
        "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务，"
        "重点识别口径冲突、对外表达风险和招标要点；应书面限定责任、不垫资且不承诺项目获批。"
    )
    assert question_focus_terms(q) == ("副业",)
    assert explicit_project(q) == ""
    assert supports_answer_requirements(q, conclusion, ())
    engine = _engine()
    score, reason = engine._non_exact_grounding_score(
        query=q,
        item=_item(conclusion),
        evidence=set(),
        component_hints_by_ref={},
        graph_grounded_ids=set(),
        vector_min_score=0.12,
        explicit_recall_boundary=False,
    )
    assert score >= 0.08, (score, reason)
    assert reason == "question_focus"


def test_real_preamble_project_still_blocks_unrelated_side_hustle_conclusion():
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )
    from eimemory.recall.lexical import question_focus_terms

    q = "石湾项目，能有啥副业可以做"
    unrelated = (
        "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务。"
    )
    assert question_focus_terms(q) == ("副业",)
    assert explicit_project(q) == "石湾"
    assert not supports_answer_requirements(q, unrelated, ())
    assert supports_answer_requirements(
        q, "石湾项目可以按次做材料审阅，不垫资。", ()
    )


def test_single_clause_project_in_focus_still_enforced():
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )

    q = "鸿睿项目有什么副业"
    assert explicit_project(q) == "鸿睿"
    assert not supports_answer_requirements(
        q, "助手结论：较快变现的副业方向是按次审阅材料。", ()
    )
    assert supports_answer_requirements(
        q, "鸿睿项目的副业方向是按次审阅材料。", ()
    )



def test_leading_deixis_de_is_not_part_of_project_identity():
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )

    shiwan = "助手结论：石湾项目可以按次提供审阅服务作为副业。"
    unrelated = "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务。"
    for q in ("现在的石湾项目，能有啥副业可以做", "现在的石湾项目有什么副业"):
        assert explicit_project(q) == "石湾", q
        assert supports_answer_requirements(q, shiwan, ())
        assert not supports_answer_requirements(q, unrelated, ())
    assert explicit_project("目前的石湾项目进度") == "石湾"
    assert explicit_project("当前的鸿睿项目进度") == "鸿睿"
    assert explicit_project("现在的项目") == ""

    side = "现在项目不好干，能有啥副业可以做"
    conclusion = (
        "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务，"
        "重点识别口径冲突、对外表达风险和招标要点；应书面限定责任、不垫资且不承诺项目获批。"
    )
    assert explicit_project(side) == ""
    assert supports_answer_requirements(side, conclusion, ())


def test_leading_possessive_or_demonstrative_de_is_not_project_identity():
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )

    shiwan = "助手结论：石湾项目可以按次提供审阅服务作为副业。"
    unrelated = "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务。"
    for prefix in ("我的", "我们的", "你的", "你们的", "他的", "她的", "这个的", "那个的", "现在的"):
        q = f"{prefix}石湾项目有什么副业"
        assert explicit_project(q) == "石湾", q
        assert supports_answer_requirements(q, shiwan, ()), q
        assert not supports_answer_requirements(q, unrelated, ()), q
        assert explicit_project(f"{prefix}项目") == "", prefix

    assert explicit_project("石湾项目有什么副业") == "石湾"
    # 的 that belongs to the captured span itself is not a possessive prefix.
    assert explicit_project("目的的石湾项目") == "目的的石湾"

    side = "现在项目不好干，能有啥副业可以做"
    conclusion = (
        "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务，"
        "重点识别口径冲突、对外表达风险和招标要点；应书面限定责任、不垫资且不承诺项目获批。"
    )
    assert explicit_project(side) == ""
    assert supports_answer_requirements(side, conclusion, ())


def test_leading_speaker_possessor_classes_are_not_project_identity():
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )

    shiwan = "助手结论：石湾项目可以按次提供审阅服务作为副业。"
    unrelated = "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务。"
    prefixes = (
        "咱们的", "咱的", "大家的", "本人的", "自己的",
        "我的", "我们的", "你的", "你们的", "他的", "她的",
        "这个的", "那个的", "现在的", "目前的", "当前的",
    )
    for prefix in prefixes:
        q = f"{prefix}石湾项目有什么副业"
        assert explicit_project(q) == "石湾", q
        assert supports_answer_requirements(q, shiwan, ()), q
        assert not supports_answer_requirements(q, unrelated, ()), q
        assert explicit_project(f"{prefix}项目") == "", prefix

    assert explicit_project("石湾项目有什么副业") == "石湾"
    # 的 inside a content noun is not a possessive marker.
    assert explicit_project("目的的石湾项目") == "目的的石湾"

    side = "现在项目不好干，能有啥副业可以做"
    conclusion = (
        "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务，"
        "重点识别口径冲突、对外表达风险和招标要点；应书面限定责任、不垫资且不承诺项目获批。"
    )
    assert explicit_project(side) == ""
    assert supports_answer_requirements(side, conclusion, ())


def test_project_identity_strips_stacked_grammar_frames():
    """GrammarFrame* + ContentName (+ linking 的); not one-off phrase lists."""
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )

    shiwan = "助手结论：石湾项目可以按次提供审阅服务作为副业。"
    unrelated = "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务。"
    cases = (
        "石湾的项目有什么副业",
        "现在石湾项目有什么副业",
        "我石湾项目有什么副业",
        "我们现在的石湾项目有什么副业",
        "那个新的石湾项目有什么副业",
        "新的石湾项目有什么副业",
        "昨天的石湾项目有什么副业",
        "所有的石湾项目有什么副业",
        "上次的石湾项目有什么副业",
        "手上的石湾项目有什么副业",
        "现在的石湾项目有什么副业",
        "咱们的石湾项目有什么副业",
    )
    for q in cases:
        assert explicit_project(q) == "石湾", q
        assert supports_answer_requirements(q, shiwan, ()), q
        assert not supports_answer_requirements(q, unrelated, ()), q

    assert explicit_project("目的的石湾项目") == "目的的石湾"
    assert explicit_project("我的项目") == ""
    assert explicit_project("咱们的项目") == ""
    assert explicit_project("石湾项目，能有啥副业可以做") == "石湾"
    assert not supports_answer_requirements(
        "石湾项目，能有啥副业可以做", unrelated, ()
    )

    side = "现在项目不好干，能有啥副业可以做"
    conclusion = (
        "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务，"
        "重点识别口径冲突、对外表达风险和招标要点；应书面限定责任、不垫资且不承诺项目获批。"
    )
    assert explicit_project(side) == ""
    assert supports_answer_requirements(side, conclusion, ())



def test_project_identity_keeps_content_de_and_bound_single_char_stems():
    """1.15.125: no regression versus 1.15.123; keep 1.15.124 frame peeling."""
    from eimemory.retrieval.answer_requirements import (
        explicit_project,
        supports_answer_requirements,
    )

    shiwan = "助手结论：石湾项目可以按次提供审阅服务作为副业。"
    unrelated = "助手结论：基于现有资料，较快变现的副业方向是按次提供可研和合作材料审阅服务。"

    # Four 1.15.124 regressions: 的 ending a content word, 本 carved by a
    # first-alternation match.
    assert explicit_project("目的项目") == "目的"
    assert explicit_project("别的项目") == "别的"
    assert explicit_project("本次石湾项目") == "石湾"
    assert explicit_project("本来石湾项目") == "石湾"
    # Same class: content 的 after a peeled frame; 本/该/此/某 inside words.
    for q, want in (
        ("新的目的项目", "目的"),
        ("我的目的项目", "目的"),
        ("本来的目的项目", "目的"),
        ("以前的别的项目", "别的"),
        ("那次的目的项目", "目的"),
        ("本溪项目进度", "本溪"),
        ("本溪的项目", "本溪"),
        ("本次本溪项目", "本溪"),
        ("此刻的石湾项目", "此刻的石湾"),
        ("本省石湾项目", "本省石湾"),
        ("该市的石湾项目", "该市的石湾"),
        ("某市石湾项目", "某市石湾"),
        ("某些项目", "某些"),
        ("俺们的石湾项目", "石湾"),
    ):
        assert explicit_project(q) == want, q

    # Intended 1.15.124 improvements stay.
    for q in (
        "石湾的项目有什么副业",
        "现在石湾项目有什么副业",
        "我石湾项目有什么副业",
        "我们现在的石湾项目有什么副业",
        "那个新的石湾项目有什么副业",
        "新的石湾项目有什么副业",
        "昨天的石湾项目有什么副业",
        "所有的石湾项目有什么副业",
        "咱们的石湾项目有什么副业",
        "本次的石湾项目有什么副业",
        "本的石湾项目有什么副业",
    ):
        assert explicit_project(q) == "石湾", q
        assert supports_answer_requirements(q, shiwan, ()), q
        assert not supports_answer_requirements(q, unrelated, ()), q

    # Must-keep cases.
    assert explicit_project("目的的石湾项目") == "目的的石湾"
    assert explicit_project("福建的项目") == "福建"
    assert explicit_project("石湾项目") == "石湾"
    for q in (
        "我的项目", "咱们的项目", "本项目进度", "该项目进度", "本次项目",
        "新的项目", "俺们项目", "他的的项目",
        "现在项目不好干，能有啥副业可以做",
    ):
        assert explicit_project(q) == "", q
