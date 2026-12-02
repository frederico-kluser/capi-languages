"""Unit tests of the daily planner core (ROADMAP §7 T7.1).

The deterministic core is a pure function of :class:`PlanContext`, so the three
synthetic profiles of the acceptance criteria are three contexts and not three
databases: weak phonetics, weak syntax and weak fluency must put different
activities on the day, the Four Strands must stay inside the ±5 pp band, the word
game must appear exactly on word days and no activity may repeat three days in a
row. No database, no network, no LLM: the Appendix A.5 call is only exercised
through its schema/validation helpers here.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest

from app.ext.planner.balance import (
    allocate,
    allowed_range,
    day_budget,
    rebalance,
)
from app.ext.planner.config import (
    DEFAULT_SHARES,
    PlanConfig,
    human_focus_days,
    load_plan_config,
    planner_prompt,
)
from app.ext.planner.contracts import (
    STRANDS,
    FluencySnapshot,
    HistoryItem,
    PendingActivity,
    PlanContext,
    PlanDraft,
    PlanOption,
    PlanSource,
    Scenario,
    WeakNode,
)
from app.ext.planner.errors import PlannerConfigError
from app.ext.planner.llm import (
    INSTRUCTION,
    build_messages,
    parse_choices,
    prompt_fingerprint,
    selected_items,
    selection_schema,
)
from app.ext.planner.selection import build_draft, history_index, pick

DAY = date(2026, 12, 2)  # Wednesday (AI role-play day in the protocol)
USER = 7


def scenarios() -> tuple[Scenario, ...]:
    """Four catalog scenarios, one per speech act the tests care about."""
    return (
        Scenario(
            scenario_id="prag_disagree_01",
            speech_act="disagree_politely",
            act_label_pt="Discordar com educação",
            title="O diretor quer trocar a prioridade do sprint",
            persona="sceptical_director",
        ),
        Scenario(
            scenario_id="prag_hedge_01",
            speech_act="calibrated_hedging",
            act_label_pt="Hedging calibrado",
            title="Prometer uma data sem inventar certeza",
            persona="confused_stakeholder",
        ),
        Scenario(
            scenario_id="prag_refuse_01",
            speech_act="refuse_deadline",
            act_label_pt="Recusar prazo",
            title="Cliente quer a entrega na sexta",
            persona="busy_client",
        ),
        Scenario(
            scenario_id="prag_turn_01",
            speech_act="take_hold_turn",
            act_label_pt="Tomar e segurar o turno",
            title="Reunião com interrupções",
            persona="impatient_colleague",
        ),
    )


def node(
    taxonomy: str,
    *,
    pattern_key: str | None = None,
    mastery: float = 0.2,
    recurrence: int = 2,
    node_id: str = "n1",
) -> WeakNode:
    return WeakNode(
        error_node_id=node_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key or f"key_{taxonomy}",
        description=f"padrão {taxonomy}",
        ewma_mastery=mastery,
        recurrence_count=recurrence,
    )


def context(**overrides: object) -> PlanContext:
    base: dict[str, object] = {
        "day": DAY,
        "minutes": 60,
        "shares": dict(DEFAULT_SHARES),
        "tolerance_pp": 5.0,
        "mastered_threshold": 0.85,
        "scenarios": scenarios(),
    }
    base.update(overrides)
    return PlanContext(**base)  # type: ignore[arg-type]


def items_of(draft: PlanDraft) -> dict[str, object]:
    """slot_id -> selected item (deterministic default of the slot)."""
    return {item.slot_id: item for item in selected_items(draft, None)}


# --------------------------------------------------------------------------- #
# Budget and the weekly tolerance
# --------------------------------------------------------------------------- #
def test_the_day_budget_covers_the_four_strands_and_sums_to_the_day() -> None:
    budget = allocate(60, dict(DEFAULT_SHARES))

    assert budget == {"input": 15, "study": 15, "fluency": 15, "output": 15}
    assert sum(budget.values()) == 60


def test_the_budget_is_exact_for_a_short_day() -> None:
    budget = allocate(31, dict(DEFAULT_SHARES))

    assert sum(budget.values()) == 31
    assert set(budget) == set(STRANDS)
    assert max(budget.values()) - min(budget.values()) <= 1


def test_the_draft_allocates_the_whole_day_in_the_four_strands() -> None:
    draft = build_draft(context())

    totals = {strand: 0 for strand in STRANDS}
    for slot in draft.slots:
        totals[slot.strand] += slot.minutes
    assert totals == draft.budget == {"input": 15, "study": 15, "fluency": 15, "output": 15}
    assert sum(slot.minutes for slot in draft.slots) == 60


def test_a_skewed_week_moves_minutes_inside_the_tolerance_band() -> None:
    week = {"input": 60.0, "study": 12.0, "fluency": 12.0, "output": 12.0}
    moved = rebalance(60, dict(DEFAULT_SHARES), week_minutes=week, tolerance_pp=5)

    assert moved.moved > 0
    assert sum(moved.budget.values()) == 60
    assert moved.budget["input"] < 15
    assert moved.budget["study"] > 15
    for strand in STRANDS:
        low, high = allowed_range(60, DEFAULT_SHARES[strand], 5)
        assert low <= moved.budget[strand] <= high


def test_a_balanced_week_leaves_the_day_untouched() -> None:
    week = {strand: 45.0 for strand in STRANDS}

    assert day_budget(60, dict(DEFAULT_SHARES), week_minutes=week) == {
        "input": 15,
        "study": 15,
        "fluency": 15,
        "output": 15,
    }


# --------------------------------------------------------------------------- #
# The three synthetic profiles
# --------------------------------------------------------------------------- #
def test_a_weak_phonetics_profile_shadows_the_acoustic_node_and_drills_pairs() -> None:
    vowel = node("vowel_collapse", pattern_key="ship_sheep", mastery=0.12, node_id="vowel")
    syntax = node("pro_drop_syntax", pattern_key="dummy_it", mastery=0.60, node_id="syntax")
    draft = build_draft(context(weak_nodes=(vowel, syntax)))
    items = items_of(draft)

    shadow = items["study-shadowing"]
    drill = items["study-drill"]
    assert shadow.activity == "shadowing"
    assert shadow.error_node_id == "vowel"
    assert "colapso de vogais" in shadow.title
    assert "domínio" in shadow.why_pt
    assert drill.activity == "minimal_pairs"
    assert drill.error_node_id == "vowel"


def test_a_weak_syntax_profile_repairs_the_pattern_instead_of_pair_drilling() -> None:
    syntax = node("pro_drop_syntax", pattern_key="missing_dummy_it", mastery=0.18, node_id="syntax")
    acoustic = node("stress_timing", pattern_key="syllable_rhythm", mastery=0.70, node_id="acoustic")
    draft = build_draft(context(weak_nodes=(syntax, acoustic)))
    items = items_of(draft)

    drill = items["study-drill"]
    assert drill.activity == "self_repair_drill"
    assert drill.error_node_id == "syntax"
    assert "autorreparo" in drill.title.lower()
    assert "2×" in drill.why_pt or "2 recorrências" in drill.why_pt


def test_a_weak_fluency_profile_practises_chunks_and_turn_taking() -> None:
    mastered = (
        node("vowel_collapse", pattern_key="old_pair", mastery=0.93, node_id="m1"),
        node("pro_drop_syntax", pattern_key="old_it", mastery=0.95, node_id="m2"),
    )
    fluency = FluencySnapshot(
        wpm=84.0, fillers_per_100w=6.4, mean_length_run=4.2, long_pauses=7, samples=3
    )
    draft = build_draft(context(weak_nodes=mastered, fluency=fluency))
    items = items_of(draft)

    drill = items["study-drill"]
    assert drill.activity == "chunk_drill"
    assert "fluência lenta" in drill.why_pt
    assert "84 wpm" in drill.why_pt
    four = items["fluency-432"]
    assert four.activity == "four_three_two"
    assert "muletas/100 palavras" in four.why_pt
    output = items["output-friction"]
    assert output.activity == "pragmatics_roleplay"
    assert output.topic in {"prag_hedge_01", "prag_turn_01"}


def test_the_three_profiles_do_not_pick_the_same_study_drill() -> None:
    acoustic = build_draft(
        context(weak_nodes=(node("vowel_collapse", mastery=0.1, node_id="a"),))
    )
    syntax = build_draft(
        context(weak_nodes=(node("pro_drop_syntax", mastery=0.1, node_id="b"),))
    )
    fluency = build_draft(
        context(
            weak_nodes=(node("vowel_collapse", mastery=0.95, node_id="c"),),
            fluency=FluencySnapshot(wpm=70.0, fillers_per_100w=8.0, samples=2),
        )
    )

    drills = {
        items_of(draft)["study-drill"].activity for draft in (acoustic, syntax, fluency)
    }
    assert drills == {"minimal_pairs", "self_repair_drill", "chunk_drill"}


# --------------------------------------------------------------------------- #
# Word game and pending activities
# --------------------------------------------------------------------------- #
def test_the_word_game_enters_the_study_block_on_word_days() -> None:
    draft = build_draft(context(due_words=4, new_words=3))
    items = items_of(draft)

    word_game = items["study-word-game"]
    assert word_game.activity == "word_game"
    assert word_game.minutes == 5
    assert "4 palavras vencidas" in word_game.why_pt
    assert items["study-shadowing"].minutes == 10
    assert "study-drill" not in items


def test_a_new_word_alone_already_brings_the_word_game() -> None:
    draft = build_draft(context(new_words=1))

    assert "study-word-game" in items_of(draft)


def test_a_day_without_due_or_new_words_has_no_word_game() -> None:
    draft = build_draft(context())

    assert "study-word-game" not in items_of(draft)
    assert items_of(draft)["study-drill"].activity in {"minimal_pairs"}


def test_a_pending_activity_is_reused_with_its_id_and_why() -> None:
    pending = PendingActivity(
        activity_id="0f14e45f-ceea-467f-a1c1-2b3d4e5f6a70",
        type="minimal_pairs",
        strand="study",
        title="Pares mínimos: i–ɪ no contexto de reunião",
        why_pt="O par ship/sheep apareceu três vezes na última sessão.",
        estimated_minutes=5,
        error_node_id="node-1",
    )
    draft = build_draft(
        context(pending_activities=(pending,), weak_nodes=(node("vowel_collapse"),))
    )
    drill = items_of(draft)["study-drill"]

    assert drill.activity_id == pending.activity_id
    assert drill.why_pt == pending.why_pt
    assert drill.error_node_id == "node-1"
    assert drill.source.kind == "activity"


# --------------------------------------------------------------------------- #
# Human friction (§8) and topics
# --------------------------------------------------------------------------- #
def test_the_canonical_calendar_marks_two_workdays_and_the_weekend_human() -> None:
    protocol = {
        "weekly_pattern": [
            {"days": ["mon", "tue", "wed"], "focus_pt": "Role-play com persona na IA."},
            {"days": ["thu", "fri"], "focus_pt": "Substituir a IA por chamada no Episoden."},
            {"days": ["sat", "sun"], "focus_pt": "Toastmasters ou tutor certificado no italki."},
        ]
    }

    focus = human_focus_days(protocol)

    assert set(focus) == {3, 4, 5, 6}
    assert "Episoden" in focus[3]
    assert "Toastmasters" in focus[6]


def test_a_human_day_replaces_the_ai_role_play_with_real_friction() -> None:
    draft = build_draft(
        context(
            day=date(2026, 12, 3),  # Thursday
            human_day=True,
            human_focus_pt="Substituir a IA por chamada no Episoden: pessoa real.",
        )
    )
    output = items_of(draft)["output-friction"]

    assert output.activity == "pragmatics_roleplay"
    assert output.mode == "human"
    assert "Episoden" in output.title
    assert "fricção humana" in output.why_pt
    assert output.source.kind == "human_calendar"


def test_the_role_play_prefers_the_pragmatic_weakness_when_one_exists() -> None:
    hedging = node("pragmatic_hedging", pattern_key="evasive_refusal", mastery=0.2, node_id="hedge")
    draft = build_draft(context(weak_nodes=(hedging,)))
    output = items_of(draft)["output-friction"]

    assert output.topic in {"prag_hedge_01"}
    assert output.error_node_id == "hedge"


def test_topics_are_interleaved_between_the_input_and_fluency_blocks() -> None:
    draft = build_draft(context(recent_topics=("negociação", "sprint", "incidente")))
    items = items_of(draft)

    assert items["input-mining"].topic != items["fluency-432"].topic


def test_the_topic_of_the_last_432_round_is_interleaved() -> None:
    draft = build_draft(
        context(recent_432_topics=("revisão de incidente", "negociação de prazo"))
    )
    four = items_of(draft)["fluency-432"]

    assert four.topic != "revisão de incidente"
    assert "A rodada anterior foi sobre revisão de incidente" in four.why_pt


# --------------------------------------------------------------------------- #
# The "not more than two days in a row" rule
# --------------------------------------------------------------------------- #
def _consecutive_plans(days: list[date]) -> dict[str, list[date]]:
    history: list[HistoryItem] = []
    appearances: dict[str, list[date]] = {}
    weak = (
        node("vowel_collapse", pattern_key="ship_sheep", mastery=0.2, node_id="v"),
        node("pro_drop_syntax", pattern_key="dummy_it", mastery=0.4, node_id="s"),
    )
    config = load_plan_config()
    for day in days:
        weekday = day.weekday()
        ctx = context(
            day=day,
            history=tuple(history),
            weak_nodes=weak,
            human_day=config.is_human_day(weekday),
            human_focus_pt=config.focus_for(weekday),
        )
        draft = build_draft(ctx)
        for item in selected_items(draft, None):
            appearances.setdefault(item.key, []).append(day)
            history.append(HistoryItem(day=day, activity=item.activity, key=item.key))
    return appearances


def test_no_activity_runs_three_days_in_a_row() -> None:
    start = date(2026, 11, 30)  # Monday
    days = [start + timedelta(days=offset) for offset in range(7)]
    appearances = _consecutive_plans(days)

    for key, used_on in appearances.items():
        ordered = sorted(used_on)
        for index in range(len(ordered) - 2):
            window = ordered[index : index + 3]
            assert not (
                window[1] - window[0] == timedelta(days=1)
                and window[2] - window[1] == timedelta(days=1)
            ), f"activity {key!r} was planned on three consecutive days: {window}"


def test_the_history_index_requires_both_of_the_last_two_days() -> None:
    history = [
        HistoryItem(day=DAY - timedelta(days=1), activity="shadowing", key="shadowing:a"),
        HistoryItem(day=DAY - timedelta(days=2), activity="shadowing", key="shadowing:b"),
    ]
    index = history_index(history)

    assert not index.repeated_key("shadowing:a")
    assert index.repeated_type("shadowing")
    assert not index.repeated_type("minimal_pairs")


def test_pick_walks_to_the_next_alternative_when_the_default_repeats() -> None:
    day = date(2026, 12, 1)
    history = [
        HistoryItem(day=day, activity="minimal_pairs", key="minimal_pairs:x"),
        HistoryItem(day=day - timedelta(days=1), activity="minimal_pairs", key="minimal_pairs:x"),
    ]
    index = history_index(history)
    first = PlanOption(
        option_id="a",
        key="minimal_pairs:x",
        activity="minimal_pairs",
        title="Pares mínimos",
        why_pt="porque o par apareceu",
        source=PlanSource(kind="protocol"),
    )
    second = PlanOption(
        option_id="b",
        key="minimal_pairs:y",
        activity="minimal_pairs",
        title="Pares mínimos (outro par)",
        why_pt="porque outro par apareceu",
        source=PlanSource(kind="protocol"),
    )

    assert pick((first, second), index).option_id == "b"


# --------------------------------------------------------------------------- #
# Explanation, source and the A.5 contract
# --------------------------------------------------------------------------- #
def test_every_item_explains_itself_in_portuguese_with_a_source() -> None:
    weak = node("vowel_collapse", pattern_key="ship_sheep", mastery=0.2, node_id="v")
    draft = build_draft(context(weak_nodes=(weak,), due_cards=3, due_words=2, new_words=1))
    items = selected_items(draft, None)

    allowed = {
        "protocol",
        "error_node",
        "activity",
        "fsrs_due",
        "word_game",
        "human_calendar",
    }
    for item in items:
        assert item.why_pt.strip()
        assert len(item.why_pt) <= 400
        assert item.source.kind in allowed
        assert item.source.label_pt
    by_activity = {item.activity: item for item in items}
    assert by_activity["shadowing"].error_node_id == "v"
    assert "3 cards vencidos" in by_activity["mining"].why_pt
    assert by_activity["word_game"].source.kind == "word_game"


def test_the_a5_prompt_is_the_canonical_content_file() -> None:
    draft = build_draft(context())
    messages = build_messages(draft)

    assert messages[0].content == planner_prompt()
    assert INSTRUCTION.splitlines()[0] in messages[1].content
    payload = json.loads(messages[1].content.split("PAYLOAD (JSON):\n", 1)[1])
    assert [slot["slot_id"] for slot in payload["slots"]] == [
        "input-mining",
        "study-shadowing",
        "study-drill",
        "fluency-432",
        "output-friction",
    ]
    assert prompt_fingerprint(messages) == prompt_fingerprint(messages)


def test_the_selection_schema_accepts_an_empty_choice_list() -> None:
    schema = selection_schema()

    assert schema["required"] == ["items"]
    assert schema["properties"]["items"]["type"] == "array"
    assert schema["additionalProperties"] is False


def test_an_llm_choice_cannot_change_minutes_strand_or_activity() -> None:
    draft = build_draft(
        context(
            weak_nodes=(
                node("pro_drop_syntax", pattern_key="dummy_it", mastery=0.2, node_id="s"),
                node("passive_overlap", pattern_key="se_passive", mastery=0.3, node_id="p"),
            )
        )
    )
    slot = next(item for item in draft.slots if item.slot_id == "study-drill")
    alternative = draft.options(slot.slot_id)[1]
    choices = parse_choices(
        draft,
        {
            "items": [
                {
                    "slot_id": slot.slot_id,
                    "option_id": alternative.option_id,
                    "why_pt": "O par ship/sheep apareceu duas vezes na última sessão.",
                }
            ]
        },
    )
    from app.ext.planner.llm import Selection

    selection = Selection(choices=choices, model="fake/voice_fast", prompt_sha256="x")
    item = next(
        item for item in selected_items(draft, selection) if item.slot_id == slot.slot_id
    )

    assert item.activity == alternative.activity
    assert item.minutes == slot.minutes
    assert item.strand == slot.strand
    assert item.why_pt.startswith("O par ship/sheep")


def test_invalid_or_praising_answers_are_dropped_slot_by_slot() -> None:
    draft = build_draft(context())
    first = draft.slots[0]
    choices = parse_choices(
        draft,
        {
            "items": [
                {"slot_id": first.slot_id, "option_id": "not-an-option"},
                {"slot_id": "unknown-slot", "option_id": "whatever"},
                {
                    "slot_id": draft.slots[2].slot_id,
                    "option_id": draft.slots[2].options[0].option_id,
                    "why_pt": "Excelente trabalho, continue assim!",
                },
            ]
        },
    )

    # The invented option and the unknown slot disappear; the valid choice stays,
    # but its praising "why" is dropped so the deterministic explanation is kept.
    assert set(choices) == {draft.slots[2].slot_id}
    assert choices[draft.slots[2].slot_id].why_pt is None


def test_the_document_round_trips_through_json() -> None:
    from app.ext.planner.contracts import PlanDocument, StrandBudget

    draft = build_draft(context())
    document = PlanDocument(
        day=draft.day,
        minutes=draft.minutes,
        generated_at=datetime(2026, 12, 2, 9, 0),
        tolerance_pp=draft.tolerance_pp,
        budget={
            strand: StrandBudget(minutes=draft.budget[strand], share=0.25, target_minutes=15)
            for strand in STRANDS
        },
        items=selected_items(draft, None),
    )
    payload = document.model_dump(mode="json")

    restored = PlanDocument.model_validate(payload)
    assert restored == document
    assert restored.minutes_by_strand() == {"input": 15, "study": 15, "fluency": 15, "output": 15}


# --------------------------------------------------------------------------- #
# Canonical configuration
# --------------------------------------------------------------------------- #
def test_the_canonical_config_matches_the_flags_block() -> None:
    config = load_plan_config()

    assert config.minutes == 60
    assert config.shares == {"input": 0.25, "study": 0.25, "fluency": 0.25, "output": 0.25}
    assert config.tolerance_pp == 5.0
    assert 0 < config.mastered_threshold <= 1
    assert set(config.human_focus) == {3, 4, 5, 6}


def test_the_config_rejects_a_broken_daily_plan_block() -> None:
    with pytest.raises(PlannerConfigError) as error:
        load_plan_config(
            flags_data={"daily_plan": {"minutes": 60, "strands": {"input": 0.5}}},
            protocol_data={},
        )

    assert "must name every strand" in str(error.value)


def test_the_config_rejects_strands_that_do_not_sum_to_one() -> None:
    with pytest.raises(PlannerConfigError) as error:
        load_plan_config(
            flags_data={
                "daily_plan": {
                    "minutes": 60,
                    "strands": {"input": 0.5, "study": 0.5, "fluency": 0.5, "output": 0.5},
                }
            },
            protocol_data={},
        )

    assert "must sum to 1.0" in str(error.value)


def test_plan_config_is_immutable_and_knows_the_human_days() -> None:
    config = PlanConfig(
        minutes=60,
        shares=dict(DEFAULT_SHARES),
        tolerance_pp=5.0,
        mastered_threshold=0.85,
        human_focus={3: "Episoden", 4: "Episoden", 5: "Toastmasters", 6: "Toastmasters"},
    )

    assert config.is_human_day(3)
    assert not config.is_human_day(0)
    assert config.focus_for(5) == "Toastmasters"
    assert config.focus_for(0) is None
