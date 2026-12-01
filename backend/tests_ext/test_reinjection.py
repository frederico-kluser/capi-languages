"""Tests for the spontaneous reinjection (ROADMAP §7 T4.5, §3.4).

What is proven here, in the order of the acceptance criteria:

* the canonical ``flags.yaml['reinjection']`` block is the only source of the range,
  the mastery ceiling, the word switch and the detector profile — a missing block
  turns the whole feature off and a malformed one fails loudly;
* selection: due cards first, recurring patterns first, one target per pattern,
  capped at ``targets_per_session[1]`` and topped up to ``[0]`` with the weakest
  cards; a pattern above ``mastered_threshold`` is never selected; the result is
  reproducible for the same injected RNG;
* injection: the targets render in ``[HIDDEN_TARGETS]`` **only** — the prefix is
  ``tutor_core.txt`` byte for byte and its hash does not move;
* detector: one ``structured()`` call per turn, ``spontaneous_live`` reviews of 4
  (fluent) and 3 (hesitant), ``low_confidence`` when only the dialogue transcript
  exists, a quote that is not in the learner's turn is dropped, an unknown
  ``target_id`` is refused by the schema, and the same (turn, target) never writes
  two rows;
* end to end: a target used correctly advances its card while an unused one stays
  due, through the real ``/api/ext/sessions`` and ``/internal`` routes; the optional
  word mode credits the ``words`` preset.
"""

from __future__ import annotations

import random
import sys
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

#: ``app.ext.tutor.prompting`` and the detector import ``llm_router`` lazily; the
#: package lives in the monorepo and is not installed in every venv, exactly as in
#: ``test_tutor.py``/``test_sessions_api.py``.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ROUTER_PACKAGE = _REPO_ROOT / "packages" / "llm_router"
if str(_ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(_ROUTER_PACKAGE))

from app.ext.api import INTERNAL_PREFIX, PUBLIC_PREFIX, build_router  # noqa: E402
from app.ext.api import internal as internal_api  # noqa: E402
from app.ext.api import sessions as sessions_api  # noqa: E402
from app.ext.api.deps import CurrentUser, current_user  # noqa: E402
from app.ext.core import config as ext_config  # noqa: E402
from app.ext.core.clock import frozen_time  # noqa: E402
from app.ext.core.settings import get_settings  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    ErrorNode,
    ProviderUsage,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
    Word,
    WordReviewLog,
)
from app.ext.reinjection import config as reinjection_config  # noqa: E402
from app.ext.reinjection import detector, inject, selector  # noqa: E402
from app.ext.reinjection.detector import DetectionError, TurnEvidence  # noqa: E402
from app.ext.reinjection.inject import InjectionError  # noqa: E402
from app.ext.reinjection.inject import hidden_targets as to_hidden_targets  # noqa: E402
from app.ext.reinjection.selector import SessionPlan, Target  # noqa: E402
from app.ext.srs import cards as card_state  # noqa: E402
from app.ext.srs import queue as srs_queue  # noqa: E402
from app.ext.tutor import prompting  # noqa: E402
from app.ext.tutor.service import reset_registry, start_session  # noqa: E402
from llm_router import FakeRouter  # noqa: E402

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
FROZEN = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
USER = 42
OTHER_USER = 7
SERVICE_TOKEN = "dev-service-token"
DETECTOR_PROFILE = "voice_fast"
TARGET_SENTENCE = "I would push back on that deadline, if I were you."
OTHER_SENTENCE = "Could you walk me through the numbers first?"


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def clean_state() -> Any:
    """Isolate the process-wide plan cache and the tutor registry per test."""
    selector.reset_cache()
    reset_registry()
    yield
    selector.reset_cache()
    reset_registry()


@pytest.fixture(autouse=True)
def fake_router_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No key, no network: the detector's default router is a ``FakeRouter``."""
    monkeypatch.setattr(detector, "default_router", fake_router)


@pytest.fixture
def fake() -> FakeRouter:
    """The router the detector resolves in this test."""
    return fake_router()


@pytest.fixture
def patched_scope(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point both routers at the test session (no global engine, no file)."""

    @asynccontextmanager
    async def scope() -> Any:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(sessions_api, "session_scope", scope)
    monkeypatch.setattr(internal_api, "session_scope", scope)


@pytest.fixture
def livekit_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Minimal, fake ``LIVEKIT_*`` configuration (never a real credential)."""
    monkeypatch.setenv("LIVEKIT_URL", "wss://ep-test.livekit.cloud")
    monkeypatch.setenv("LIVEKIT_API_KEY", "APItest")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s3cret-test")  # noqa: S105
    monkeypatch.setenv("LIVEKIT_AGENT_NAME", "ep-voice-engine")
    monkeypatch.setenv("EP_LEARNER_GOAL", "C1 for work meetings")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


_ROUTER = FakeRouter()


def fake_router() -> FakeRouter:
    """Process-wide fake router of this module (queued per test, cleared by ``fake``)."""
    return _ROUTER


@pytest.fixture(autouse=True)
def clear_fake_router() -> Any:
    _ROUTER.structured_answers.clear()
    _ROUTER.prompts.clear()
    yield
    _ROUTER.structured_answers.clear()
    _ROUTER.prompts.clear()


def canonical_config(**overrides: Any) -> reinjection_config.ReinjectionConfig:
    """The canonical block with optional overrides (words, caps, threshold)."""
    return replace(reinjection_config.load_config(), **overrides)


def drop_reinjection_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate a ``flags.yaml`` that predates T4.5 (every other block intact)."""
    data = dict(ext_config.flags())
    data.pop("reinjection", None)

    def flags() -> dict[str, Any]:
        return data

    # ``config.clear_config_cache`` calls ``flags.cache_clear()`` on teardown.
    flags.cache_clear = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(ext_config, "flags", flags)


async def make_node(
    session: Any,
    *,
    taxonomy: str = "pro_drop_syntax",
    pattern_key: str = "missing_dummy_it",
    recurrence: int = 1,
    mastery: float = 0.20,
    user_id: int = USER,
) -> ErrorNode:
    node = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description=f"desc {pattern_key}",
        recurrence_count=recurrence,
        ewma_mastery=mastery,
    )
    session.add(node)
    await session.flush()
    return node


async def make_card(
    session: Any,
    node: ErrorNode | None = None,
    *,
    user_id: int = USER,
    status: str = "active",
    due_at: datetime | None = None,
    sentence: str = TARGET_SENTENCE,
    prompt_cue: str = "Recuse o prazo do cliente sem parecer evasivo",
    state: dict[str, Any] | None = None,
    retention: float = 0.90,
) -> SpokenCard:
    card = SpokenCard(
        user_id=user_id,
        error_node_id=None if node is None else node.id,
        source="insight" if node is not None else "manual",
        prompt_cue=prompt_cue,
        target_sentence=sentence,
        status=status,
        due_at=due_at,
        desired_retention=retention,
        fsrs_state_json=state,
        tags=[],
    )
    session.add(card)
    await session.flush()
    return card


def word_state(word_id: uuid.UUID, *, stability_days: float, now: datetime = NOW) -> dict[str, Any]:
    """A complete ``fsrs_state_json`` document with a chosen stability (§4.5)."""
    document = card_state.serialise_state(card_state.new_card(word_id, now=now))
    document["stability"] = float(stability_days)
    return document


async def make_word(
    session: Any,
    term: str,
    *,
    stability_days: float | None = 10.0,
    user_id: int = USER,
    status: str = "ready",
    due_at: datetime | None = None,
) -> Word:
    word = Word(
        user_id=user_id,
        term=term,
        term_norm=term.casefold(),
        status=status,
        source="manual",
        translations_accepted=[],
        homophones=[],
        due_at=due_at,
        fsrs_state_json=None,
    )
    session.add(word)
    await session.flush()
    if stability_days is not None:
        word.fsrs_state_json = word_state(word.id, stability_days=stability_days)
        await session.flush()
    return word


def plan_for(
    targets: list[Target], *, session_id: str = "session-1", user_id: int = USER
) -> SessionPlan:
    return selector.new_plan(session_id=session_id, user_id=user_id, targets=targets, now=NOW)


def target_of(card: SpokenCard, node: ErrorNode) -> Target:
    return selector.card_target_from(card, node)


def verdict_payload(*items: tuple[str, bool, bool, str]) -> dict[str, Any]:
    return {
        "results": [
            {
                "target_id": target_id,
                "produced": produced,
                "fluent": fluent,
                "evidence_quote": quote,
            }
            for target_id, produced, fluent, quote in items
        ]
    }


def learner_turn(
    text: str = f"{TARGET_SENTENCE} Anyway, that is my position.", **kwargs: Any
) -> TurnEvidence:
    defaults: dict[str, Any] = {
        "learner_text": text,
        "tutor_text": "The client wants it on Friday. What do you say?",
        "source": "dialogue",
        "session_id": "session-1",
        "turn_key": "turn-3",
    }
    defaults.update(kwargs)
    return TurnEvidence(**defaults)


async def review_logs(session: Any) -> list[SpokenReviewLog]:
    statement = select(SpokenReviewLog).order_by(SpokenReviewLog.id)
    return list((await session.execute(statement)).scalars().all())


async def word_logs(session: Any) -> list[WordReviewLog]:
    statement = select(WordReviewLog).order_by(WordReviewLog.id)
    return list((await session.execute(statement)).scalars().all())


def utc(value: datetime | None) -> datetime | None:
    """The aware UTC instant of a value read back from SQLite."""
    return None if value is None else card_state.as_utc(value)


def internal_app() -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(INTERNAL_PREFIX, ("internal",)))
    return application


def public_app(transport: httpx.AsyncBaseTransport | None) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("sessions",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    application.state.livekit_transport = transport
    return application


async def make_voice_session(session: Any, *, user_id: int = USER) -> VoiceSession:
    row = VoiceSession(
        user_id=user_id,
        kind="roleplay",
        engine="cascade",
        persona="sceptical_director",
        scenario="prag_refuse_01",
        started_at=FROZEN,
    )
    session.add(row)
    await session.commit()
    return row


# --------------------------------------------------------------------------- #
# Configuration (flags.yaml['reinjection'])
# --------------------------------------------------------------------------- #
def test_canonical_block_is_the_source_of_the_rules() -> None:
    config = reinjection_config.load_config()

    assert config.targets_range == (3, 5)
    assert config.mastered_threshold == pytest.approx(0.85)
    assert config.include_words is False
    assert config.words_per_session == 2
    assert config.enabled is True
    assert config.detector_profile == DETECTOR_PROFILE
    # The detector profile must resolve through config/providers.yaml (§3.6).
    assert ext_config.profile(reinjection_config.detector_profile(config))["model"]


def test_missing_block_turns_the_feature_off(monkeypatch: pytest.MonkeyPatch) -> None:
    drop_reinjection_block(monkeypatch)

    assert reinjection_config.enabled() is False
    assert reinjection_config.config_or_none() is None


def test_explicit_enabled_false_turns_the_feature_off() -> None:
    data = {"reinjection": {**ext_config.flags()["reinjection"], "enabled": False}}

    assert reinjection_config.enabled(data) is False
    assert reinjection_config.config_or_none(data) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"targets_per_session": [5, 3]},
        {"targets_per_session": [3]},
        {"targets_per_session": [3, 9]},
        {"mastered_threshold": 1.5},
        {"include_words": "yes"},
        {"words_per_session": 9},
    ],
)
def test_malformed_block_fails_loudly(overrides: dict[str, Any]) -> None:
    data = {"reinjection": {**ext_config.flags()["reinjection"], **overrides}}

    with pytest.raises(reinjection_config.ReinjectionConfigError):
        reinjection_config.load_config(data)


def test_detector_profile_must_exist_in_providers_yaml() -> None:
    config = canonical_config(detector_profile="not_a_profile")

    with pytest.raises(reinjection_config.ReinjectionConfigError):
        reinjection_config.detector_profile(config)


# --------------------------------------------------------------------------- #
# Selection: order, caps, mastered exclusion, determinism
# --------------------------------------------------------------------------- #
async def test_selection_prefers_due_cards_and_recurring_patterns(session: Any) -> None:
    for index in range(7):
        node = await make_node(
            session,
            pattern_key=f"pattern_{index}",
            recurrence=index + 1,
            mastery=0.10 + index / 100,
        )
        await make_card(
            session, node, due_at=NOW - timedelta(hours=index + 1), sentence=f"Line {index}."
        )

    targets = await selector.select_card_targets(session, USER, now=NOW)

    assert len(targets) == 5  # targets_per_session[1]
    assert [target.recurrence for target in targets] == [7, 6, 5, 4, 3]
    assert all(target.kind == "card" for target in targets)
    assert all(target.taxonomy == "pro_drop_syntax" for target in targets)
    assert all(target.pattern_key.startswith("pattern_") for target in targets)


async def test_selection_tops_up_to_the_minimum_with_the_weakest_cards(session: Any) -> None:
    due_node = await make_node(session, pattern_key="due_pattern", recurrence=2, mastery=0.10)
    await make_card(session, due_node, due_at=NOW - timedelta(hours=1), sentence="Due one.")
    weak_node = await make_node(session, pattern_key="future_pattern", recurrence=1, mastery=0.05)
    await make_card(
        session, weak_node, due_at=NOW + timedelta(days=3), sentence="Not due yet but weak."
    )
    strong_node = await make_node(session, pattern_key="strong_pattern", recurrence=9, mastery=0.80)
    await make_card(
        session, strong_node, due_at=NOW + timedelta(days=3), sentence="Not due and strong."
    )

    targets = await selector.select_card_targets(session, USER, now=NOW)

    # One due card plus the two weakest of the future ones: "3–5" is a range.
    assert [target.pattern_key for target in targets] == [
        "due_pattern",
        "future_pattern",
        "strong_pattern",
    ]


async def test_selection_never_exceeds_the_due_cards_when_they_are_enough(session: Any) -> None:
    for index in range(3):
        node = await make_node(session, pattern_key=f"p_{index}", recurrence=index + 1)
        await make_card(
            session, node, due_at=NOW - timedelta(minutes=index + 1), sentence=f"Due {index}."
        )
    future = await make_node(session, pattern_key="future", recurrence=99, mastery=0.01)
    await make_card(session, future, due_at=NOW + timedelta(days=1), sentence="Future card.")

    targets = await selector.select_card_targets(session, USER, now=NOW)

    assert [target.recurrence for target in targets] == [3, 2, 1]
    assert "future" not in [target.pattern_key for target in targets]


async def test_selection_of_two_eligible_cards_returns_both(session: Any) -> None:
    for index in range(2):
        node = await make_node(session, pattern_key=f"p_{index}")
        await make_card(
            session, node, due_at=NOW - timedelta(minutes=index + 1), sentence=f"Only {index}."
        )

    # The minimum is a floor, not a quota: two eligible cards are two targets.
    assert len(await selector.select_card_targets(session, USER, now=NOW)) == 2


async def test_mastered_patterns_are_excluded_but_the_threshold_itself_is_not(
    session: Any,
) -> None:
    mastered = await make_node(session, pattern_key="mastered_pattern", recurrence=99, mastery=0.90)
    await make_card(session, mastered, due_at=NOW - timedelta(days=2), sentence="Mastered.")
    at_threshold = await make_node(session, pattern_key="at_threshold", recurrence=5, mastery=0.85)
    await make_card(
        session, at_threshold, due_at=NOW - timedelta(days=1), sentence="Borderline."
    )
    weak = await make_node(session, pattern_key="weak_pattern", recurrence=1, mastery=0.10)
    await make_card(session, weak, due_at=NOW - timedelta(hours=1), sentence="Weak.")

    targets = await selector.select_card_targets(session, USER, now=NOW)
    keys = [target.pattern_key for target in targets]

    assert "mastered_pattern" not in keys
    assert keys == ["at_threshold", "weak_pattern"]


async def test_one_target_per_error_node(session: Any) -> None:
    node = await make_node(session, pattern_key="shared_pattern", recurrence=3)
    await make_card(session, node, due_at=NOW - timedelta(hours=3), sentence="First card.")
    await make_card(session, node, due_at=NOW - timedelta(hours=2), sentence="Second card.")
    other = await make_node(session, pattern_key="other_pattern", recurrence=1)
    await make_card(session, other, due_at=NOW - timedelta(hours=1), sentence="Other card.")

    targets = await selector.select_card_targets(session, USER, now=NOW)

    assert len(targets) == 2
    assert {target.pattern_key for target in targets} == {"shared_pattern", "other_pattern"}
    assert targets[0].text == "First card."  # the most overdue card of the node wins


async def test_cards_without_an_error_node_are_not_hidden_targets(session: Any) -> None:
    await make_card(session, None, due_at=NOW - timedelta(days=1), sentence="Unlinked card.")
    node = await make_node(session)
    await make_card(session, node, due_at=NOW - timedelta(hours=1), sentence="Linked card.")

    targets = await selector.select_card_targets(session, USER, now=NOW)

    assert [target.text for target in targets] == ["Linked card."]


async def test_selection_is_reproducible_with_the_same_seed(session: Any) -> None:
    for index in range(6):
        node = await make_node(session, pattern_key=f"tie_{index}", recurrence=2)
        await make_card(session, node, due_at=NOW - timedelta(hours=1), sentence=f"Tie {index}.")

    first = await selector.select_card_targets(session, USER, now=NOW, rng=random.Random(7))
    second = await selector.select_card_targets(session, USER, now=NOW, rng=random.Random(7))

    assert [target.target_id for target in first] == [target.target_id for target in second]


async def test_ties_are_broken_by_the_injected_rng(session: Any) -> None:
    for index in range(8):
        node = await make_node(session, pattern_key=f"tie_{index}", recurrence=2)
        await make_card(session, node, due_at=NOW - timedelta(hours=1), sentence=f"Tie {index}.")

    orders = [
        [
            target.target_id
            for target in await selector.select_card_targets(
                session, USER, now=NOW, rng=random.Random(seed)
            )
        ]
        for seed in (1, 2, 3)
    ]

    assert len({tuple(order) for order in orders}) > 1


async def test_a_mastered_only_learner_gets_no_target(session: Any) -> None:
    node = await make_node(session, mastery=0.99)
    await make_card(session, node, due_at=NOW - timedelta(days=30))

    assert await selector.select_card_targets(session, USER, now=NOW) == []


async def test_suspended_cards_are_not_selected(session: Any) -> None:
    node = await make_node(session)
    await make_card(session, node, status="suspended", due_at=NOW - timedelta(days=1))

    assert await selector.select_card_targets(session, USER, now=NOW) == []


async def test_another_users_cards_are_never_selected(session: Any) -> None:
    node = await make_node(session, user_id=OTHER_USER)
    await make_card(session, node, user_id=OTHER_USER, due_at=NOW - timedelta(days=1))

    assert await selector.select_card_targets(session, USER, now=NOW) == []


async def test_plan_for_session_is_cached_and_reproducible(session: Any) -> None:
    node = await make_node(session)
    await make_card(session, node, due_at=NOW - timedelta(hours=1))

    first = await selector.plan_for_session(session, session_id="s-1", user_id=USER, now=NOW)
    second = await selector.plan_for_session(session, session_id="s-2", user_id=USER, now=NOW)

    assert first.session_id == "s-1"
    assert second.session_id == "s-2"
    assert first.targets == second.targets  # same seed -> same deterministic plan
    assert selector.get_cache().plan("s-1") is first


# --------------------------------------------------------------------------- #
# Injection: the tail, never the prefix
# --------------------------------------------------------------------------- #
def tutor_session() -> Any:
    return start_session(
        session_id=str(uuid.uuid4()),
        user_id=USER,
        persona="sceptical_director",
        scenario="prag_refuse_01",
        kind="roleplay",
        derive_targets=False,
    )


def injected_context(session_: Any, targets: list[Target]) -> Any:
    return inject.build_with_targets(
        plan_for(targets),
        build=lambda **kwargs: prompting.build_context(session_, (), **kwargs),
    )


async def test_prefix_hash_does_not_change_when_targets_are_injected(session: Any) -> None:
    node = await make_node(session)
    card = await make_card(session, node, due_at=NOW - timedelta(hours=1))
    target = target_of(card, node)
    session_ = tutor_session()

    baseline = prompting.build_context(session_, ())
    context = injected_context(session_, [target])

    assert context.prefix_sha256 == baseline.prefix_sha256
    assert context.prefix == prompting.render_prefix()
    assert context.prefix_bytes == baseline.prefix_bytes
    assert context.hidden_targets == to_hidden_targets([target])


async def test_targets_render_only_in_the_hidden_targets_block(session: Any) -> None:
    node = await make_node(session)
    card = await make_card(session, node, due_at=NOW - timedelta(hours=1))
    target = target_of(card, node)

    context = injected_context(tutor_session(), [target])

    assert inject.MARKER in context.tail
    assert target.text in context.tail
    assert f"pattern: {target.taxonomy}/{target.pattern_key}" in context.tail
    assert target.text not in context.prefix
    # The block *header* is canonical in the prefix (tutor_core.txt names it); the
    # rendered bullets and the target never are.
    assert f"- {target.text}" not in context.prefix
    assert f"pattern: {target.taxonomy}/{target.pattern_key}" not in context.prefix
    assert inject.EMPTY not in context.tail.splitlines()
    # The tail is still the last message of the context (§3.4 step 3).
    assert context.messages[-1].role == "user"
    assert context.messages[-1].content == context.tail


async def test_injection_refuses_a_target_that_leaked_into_the_prefix() -> None:
    target = Target(
        target_id=str(uuid.uuid4()),
        kind="card",
        text=TARGET_SENTENCE,
        taxonomy="pro_drop_syntax",
        pattern_key="missing_dummy_it",
    )

    with pytest.raises(InjectionError):
        inject.assert_targets_only_in_tail([target], prefix=f"prefix {target.text}", tail="tail")

    with pytest.raises(InjectionError):
        inject.assert_targets_only_in_tail(
            [target], prefix="clean prefix", tail=f"{inject.MARKER}\n{inject.EMPTY}\n{target.text}"
        )

    with pytest.raises(InjectionError):
        inject.assert_targets_only_in_tail(
            [target],
            prefix=f"see {target.taxonomy}/{target.pattern_key}",
            tail=f"{inject.MARKER}\n{target.text}",
        )

    # The *header* is canonical in the prefix (tutor_core.txt names the block).
    inject.assert_targets_only_in_tail(
        [target], prefix=f"{inject.MARKER} is a block", tail=f"{inject.MARKER}\n{target.text}"
    )


async def test_injection_refuses_a_changed_prefix_hash() -> None:
    context = prompting.build_context(tutor_session(), ())

    with pytest.raises(InjectionError):
        inject.assert_prefix_unchanged("0" * 64, context)

    inject.assert_prefix_unchanged(context.prefix_sha256, context)


def test_injection_refuses_a_non_canonical_prefix() -> None:
    with pytest.raises(InjectionError):
        inject.assert_prefix_is_canonical("not the canonical core prompt")

    inject.assert_prefix_is_canonical(ext_config.read_prompt("tutor_core.txt"))


async def test_wire_targets_use_the_context_api_shape(session: Any) -> None:
    node = await make_node(session)
    card = await make_card(session, node, due_at=NOW - timedelta(hours=1))

    wire = inject.wire_targets([target_of(card, node)])

    assert wire == [
        {
            "target_sentence": TARGET_SENTENCE,
            "taxonomy": node.taxonomy,
            "pattern_key": node.pattern_key,
        }
    ]
    assert set(wire[0]) == {"target_sentence", "taxonomy", "pattern_key"}


# --------------------------------------------------------------------------- #
# Detector: one structured call, 4 fluent / 3 hesitant, quote guard
# --------------------------------------------------------------------------- #
async def detector_fixture(session: Any) -> tuple[SessionPlan, list[Target], SpokenCard, ErrorNode]:
    node = await make_node(session)
    card = await make_card(session, node, due_at=NOW - timedelta(hours=1))
    target = target_of(card, node)
    return plan_for([target]), [target], card, node


async def test_detector_credits_a_fluent_use_with_rating_4(session: Any, fake: FakeRouter) -> None:
    plan, targets, card, _node = await detector_fixture(session)
    fake.queue_structured(
        DETECTOR_PROFILE, verdict_payload((targets[0].target_id, True, True, TARGET_SENTENCE))
    )

    result = await detector.detect(
        session, plan, learner_turn(), router=fake, now=NOW, since=NOW - timedelta(hours=1)
    )

    logs = await review_logs(session)
    assert len(logs) == 1
    assert logs[0].rating == detector.RATING_FLUENT == 4
    assert logs[0].mode == "spontaneous_live"
    assert logs[0].card_id == card.id
    payload = logs[0].semantic_json["reinjection"]
    assert payload["target_id"] == targets[0].target_id
    assert payload["evidence_quote"] == TARGET_SENTENCE
    assert payload["source"] == "dialogue"
    assert payload["low_confidence"] is True
    assert payload["detector_profile"] == DETECTOR_PROFILE
    assert result.low_confidence is True
    assert result.reviewed == (targets[0].target_id,)
    # One call per turn, on the detector profile.
    assert len(fake.prompts) == 1
    assert fake.prompts[0][0] == DETECTOR_PROFILE
    # The paid call is recorded in ep.provider_usage (T2.3, "nada hardcoded").
    assert result.usage_recorded is True
    usage = (await session.execute(select(ProviderUsage))).scalars().all()
    assert {row.unit for row in usage} == {"tokens_in", "tokens_out"}
    assert all(row.profile == DETECTOR_PROFILE for row in usage)


async def test_detector_rates_a_hesitant_use_with_3(session: Any, fake: FakeRouter) -> None:
    plan, targets, _card, _node = await detector_fixture(session)
    fake.queue_structured(
        DETECTOR_PROFILE,
        verdict_payload((targets[0].target_id, True, False, "push back on that deadline")),
    )

    await detector.detect(session, plan, learner_turn(), router=fake, now=NOW)

    assert [log.rating for log in await review_logs(session)] == [3]


async def test_detector_does_not_credit_a_use_it_did_not_see(
    session: Any, fake: FakeRouter
) -> None:
    plan, targets, card, _node = await detector_fixture(session)
    fake.queue_structured(
        DETECTOR_PROFILE, verdict_payload((targets[0].target_id, False, False, ""))
    )

    result = await detector.detect(
        session, plan, learner_turn("I will think about it."), router=fake, now=NOW
    )

    assert await review_logs(session) == []
    assert result.reviewed == ()
    assert result.verdicts[0].produced is False
    assert utc(card.due_at) <= NOW  # untouched


async def test_detector_drops_a_quote_that_is_not_in_the_turn(
    session: Any, fake: FakeRouter
) -> None:
    plan, targets, card, _node = await detector_fixture(session)
    fake.queue_structured(
        DETECTOR_PROFILE,
        verdict_payload((targets[0].target_id, True, True, "a sentence the learner never said")),
    )

    result = await detector.detect(
        session, plan, learner_turn("I will think about it."), router=fake, now=NOW
    )

    assert await review_logs(session) == []
    assert result.produced == ()
    assert [verdict.rejected for verdict in result.rejected] == ["quote_not_in_learner_turn"]
    assert utc(card.due_at) <= NOW


async def test_detector_requires_a_quote_when_it_claims_production(
    session: Any, fake: FakeRouter
) -> None:
    plan, targets, _card, _node = await detector_fixture(session)
    fake.queue_structured(
        DETECTOR_PROFILE, verdict_payload((targets[0].target_id, True, True, ""))
    )

    result = await detector.detect(session, plan, learner_turn(), router=fake, now=NOW)

    assert await review_logs(session) == []
    assert [verdict.rejected for verdict in result.rejected] == ["missing_quote"]


async def test_detector_schema_closes_the_target_enum(session: Any, fake: FakeRouter) -> None:
    plan, _targets, _card, _node = await detector_fixture(session)
    fake.queue_structured(
        DETECTOR_PROFILE, verdict_payload((str(uuid.uuid4()), True, True, TARGET_SENTENCE))
    )

    with pytest.raises(DetectionError):
        await detector.detect(session, plan, learner_turn(), router=fake, now=NOW)

    assert await review_logs(session) == []


async def test_detector_is_idempotent_per_turn_and_target(
    session: Any, fake: FakeRouter
) -> None:
    plan, targets, _card, _node = await detector_fixture(session)
    for _ in range(2):
        fake.queue_structured(
            DETECTOR_PROFILE,
            verdict_payload((targets[0].target_id, True, True, TARGET_SENTENCE)),
        )
    evidence = learner_turn()

    await detector.detect(
        session, plan, evidence, router=fake, now=NOW, since=NOW - timedelta(hours=1)
    )
    second = await detector.detect(
        session,
        plan,
        evidence,
        router=fake,
        now=NOW + timedelta(seconds=5),
        since=NOW - timedelta(hours=1),
    )

    assert len(await review_logs(session)) == 1
    assert second.reviewed == ()


async def test_detector_is_idempotent_without_a_database_anchor(
    session: Any, fake: FakeRouter
) -> None:
    plan, targets, _card, _node = await detector_fixture(session)
    for _ in range(2):
        fake.queue_structured(
            DETECTOR_PROFILE,
            verdict_payload((targets[0].target_id, True, False, TARGET_SENTENCE)),
        )

    await detector.detect(session, plan, learner_turn(), router=fake, now=NOW, since=None)
    await detector.detect(session, plan, learner_turn(), router=fake, now=NOW, since=None)

    assert len(await review_logs(session)) == 1


async def test_detector_makes_no_call_without_targets(session: Any, fake: FakeRouter) -> None:
    result = await detector.detect(
        session, plan_for([]), learner_turn(), router=fake, now=NOW
    )

    assert result.skipped == "no-targets"
    assert fake.prompts == []


async def test_verbatim_evidence_is_not_low_confidence(session: Any, fake: FakeRouter) -> None:
    plan, targets, _card, _node = await detector_fixture(session)
    fake.queue_structured(
        DETECTOR_PROFILE, verdict_payload((targets[0].target_id, True, True, TARGET_SENTENCE))
    )

    result = await detector.detect(
        session, plan, learner_turn(source="verbatim", turn_key="turn-4"), router=fake, now=NOW
    )

    logs = await review_logs(session)
    assert result.low_confidence is False
    assert logs[0].semantic_json["reinjection"]["low_confidence"] is False
    assert logs[0].semantic_json["reinjection"]["source"] == "verbatim"


def test_detection_schema_is_closed_and_ordered() -> None:
    schema = detector.detection_schema(["a", "b"])

    assert schema["properties"]["results"]["items"]["properties"]["target_id"]["enum"] == ["a", "b"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["results"]["maxItems"] == 2
    with pytest.raises(DetectionError):
        detector.detection_schema([])


def test_detection_prompt_is_the_canonical_candidate() -> None:
    prompt = detector.DETECTION_PROMPT

    assert "learner_turn" in prompt and "evidence_quote" in prompt
    assert "Return only the JSON object" in prompt
    assert "fluent" in prompt and "produced" in prompt


# --------------------------------------------------------------------------- #
# End to end: a used target advances the scheduler, an unused one stays due
# --------------------------------------------------------------------------- #
async def test_used_target_advances_the_scheduler_and_unused_one_stays_due(
    session: Any, fake: FakeRouter
) -> None:
    used_node = await make_node(session, pattern_key="used_pattern", recurrence=3)
    used_card = await make_card(
        session, used_node, due_at=NOW - timedelta(hours=2), sentence=TARGET_SENTENCE
    )
    unused_node = await make_node(session, pattern_key="unused_pattern", recurrence=2)
    unused_card = await make_card(
        session, unused_node, due_at=NOW - timedelta(hours=1), sentence=OTHER_SENTENCE
    )

    targets = await selector.select_card_targets(session, USER, now=NOW)
    assert {target.target_id for target in targets} == {str(used_card.id), str(unused_card.id)}
    fake.queue_structured(
        DETECTOR_PROFILE,
        verdict_payload((str(used_card.id), True, True, TARGET_SENTENCE)),
    )

    result = await detector.detect(
        session,
        plan_for(targets),
        learner_turn(f"{TARGET_SENTENCE} Let us move on."),
        router=fake,
        now=NOW,
        since=NOW - timedelta(minutes=30),
    )

    await session.refresh(used_card)
    await session.refresh(unused_card)
    assert result.reviewed == (str(used_card.id),)
    assert utc(used_card.due_at) > NOW  # the scheduler moved the card forward
    assert used_card.fsrs_state_json is not None
    assert utc(unused_card.due_at) <= NOW  # never used: still due
    due_now = await srs_queue.due_cards(session, USER, now=NOW)
    assert [card.id for card in due_now] == [unused_card.id]


# --------------------------------------------------------------------------- #
# Optional word targets (flags.yaml['reinjection']['include_words'])
# --------------------------------------------------------------------------- #
async def test_word_targets_come_from_the_consolidating_band(session: Any) -> None:
    await make_word(session, "learning", stability_days=1.0)
    consolidating = await make_word(session, "consolidating", stability_days=10.0)
    await make_word(session, "mastered", stability_days=30.0)
    await make_word(session, "brand new", stability_days=None)

    config = canonical_config(include_words=True)
    targets = await selector.select_word_targets(session, USER, now=NOW, config=config)

    assert [target.target_id for target in targets] == [str(consolidating.id)]
    assert targets[0].kind == "word"
    assert targets[0].tier == "consolidating"
    assert targets[0].taxonomy == "collocation_gap"
    assert targets[0].pattern_key == "word:consolidating"


async def test_word_targets_are_off_by_default(session: Any) -> None:
    await make_word(session, "consolidating", stability_days=10.0)

    assert await selector.select_word_targets(session, USER, now=NOW) == []
    assert reinjection_config.load_config().include_words is False


async def test_word_targets_respect_the_per_session_cap(session: Any) -> None:
    for index in range(4):
        await make_word(session, f"word{index}", stability_days=5.0 + index)

    config = canonical_config(include_words=True)
    targets = await selector.select_word_targets(session, USER, now=NOW, config=config)

    assert len(targets) == config.words_per_session == 2


async def test_word_tier_bounds_come_from_the_config(session: Any) -> None:
    bounds = selector.load_tier_bounds()

    assert bounds.tier_of(None) == "new"
    assert bounds.tier_of(1.0) == "learning"
    assert bounds.tier_of(3.0) == "consolidating"
    assert bounds.tier_of(21.0) == "mastered"


async def test_word_review_credit_advances_the_words_preset(
    session: Any, fake: FakeRouter
) -> None:
    word = await make_word(session, "leverage", stability_days=10.0, due_at=NOW - timedelta(days=1))
    target = selector.word_target_from(word, tier="consolidating", stability=10.0)
    fake.queue_structured(
        DETECTOR_PROFILE,
        verdict_payload((target.target_id, True, True, "we can leverage that")),
    )

    result = await detector.detect(
        session,
        plan_for([target], session_id="session-words"),
        learner_turn("We can leverage that in the meeting."),
        router=fake,
        now=NOW,
        since=NOW - timedelta(minutes=10),
    )

    logs = await word_logs(session)
    assert len(logs) == 1
    assert logs[0].word_id == word.id
    assert logs[0].mode == "spontaneous_live"
    assert logs[0].rating == 4
    assert logs[0].session_id is None  # the FK points at a game session (§3.5)
    await session.refresh(word)
    assert utc(word.due_at) > NOW
    assert result.word_log_ids == (logs[0].id,)
    assert await review_logs(session) == []  # the card preset is untouched


async def test_word_review_is_not_duplicated_within_the_session(
    session: Any, fake: FakeRouter
) -> None:
    word = await make_word(session, "leverage", stability_days=10.0)
    target = selector.word_target_from(word, tier="consolidating", stability=10.0)
    for _ in range(2):
        fake.queue_structured(
            DETECTOR_PROFILE,
            verdict_payload((target.target_id, True, False, "we can leverage that")),
        )

    for _ in range(2):
        await detector.detect(
            session,
            plan_for([target], session_id="session-words"),
            learner_turn("We can leverage that in the meeting."),
            router=fake,
            now=NOW,
            since=NOW - timedelta(minutes=10),
        )

    assert len(await word_logs(session)) == 1


# --------------------------------------------------------------------------- #
# Wiring: session creation, the context route and the turn route
# --------------------------------------------------------------------------- #
async def test_session_creation_freezes_the_plan(
    session: Any, patched_scope: None, livekit_env: None
) -> None:
    node = await make_node(session)
    card = await make_card(session, node, due_at=FROZEN - timedelta(hours=1))
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"id": "AD_1", "room": "ep"})
    )

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=public_app(transport)), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/ext/sessions",
                json={"kind": "roleplay", "persona": "sceptical_director"},
            )

    assert response.status_code == 201, response.text
    session_id = response.json()["session_id"]
    plan = selector.get_cache().plan(session_id)
    assert plan is not None
    assert [target.target_id for target in plan.targets] == [str(card.id)]


async def test_session_creation_is_inert_when_the_block_is_missing(
    session: Any, patched_scope: None, livekit_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop_reinjection_block(monkeypatch)
    node = await make_node(session)
    await make_card(session, node, due_at=FROZEN - timedelta(hours=1))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"id": "AD_1"}))

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=public_app(transport)), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/ext/sessions", json={"kind": "conversation", "persona": None}
            )

    assert response.status_code == 201, response.text
    assert selector.get_cache().plan(response.json()["session_id"]) is None


async def test_context_route_renders_the_selected_targets_in_the_tail(
    session: Any, patched_scope: None
) -> None:
    node = await make_node(session)
    card = await make_card(session, node, due_at=FROZEN - timedelta(hours=1))
    row = await make_voice_session(session)

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=internal_app()), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/internal/sessions/{row.id}/context",
                headers={"X-Service-Token": SERVICE_TOKEN},
            )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["prefix"] == ext_config.read_prompt("tutor_core.txt")
    assert payload["hidden_targets"] == [
        {
            "target_sentence": card.target_sentence,
            "taxonomy": node.taxonomy,
            "pattern_key": node.pattern_key,
        }
    ]
    tail = payload["tail"]
    assert card.target_sentence in tail
    assert card.target_sentence not in payload["prefix"]
    assert inject.EMPTY not in tail.splitlines()
    assert tail.rstrip().endswith("none")  # the ACOUSTIC_EVIDENCE block is the last one


async def test_context_route_renders_none_without_eligible_cards(
    session: Any, patched_scope: None
) -> None:
    row = await make_voice_session(session)

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=internal_app()), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/internal/sessions/{row.id}/context",
                headers={"X-Service-Token": SERVICE_TOKEN},
            )

    payload = response.json()
    assert payload["hidden_targets"] == []
    assert inject.EMPTY in payload["tail"].splitlines()


async def test_context_route_is_inert_when_the_block_is_missing(
    session: Any, patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop_reinjection_block(monkeypatch)
    node = await make_node(session)
    await make_card(session, node, due_at=FROZEN - timedelta(hours=1))
    row = await make_voice_session(session)

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=internal_app()), base_url="http://test"
        ) as client:
            response = await client.get(
                f"/internal/sessions/{row.id}/context",
                headers={"X-Service-Token": SERVICE_TOKEN},
            )

    assert response.status_code == 200, response.text
    assert response.json()["hidden_targets"] == []
    assert inject.EMPTY in response.json()["tail"].splitlines()


async def test_turn_route_credits_the_used_target(
    session: Any, patched_scope: None, fake: FakeRouter
) -> None:
    node = await make_node(session)
    card = await make_card(session, node, due_at=FROZEN - timedelta(hours=1))
    row = await make_voice_session(session)
    fake.queue_structured(
        DETECTOR_PROFILE, verdict_payload((str(card.id), True, True, TARGET_SENTENCE))
    )
    payload = {
        "turns": [
            {"turn_index": 1, "speaker": "tutor", "text": "What do you say?"},
            {"turn_index": 2, "speaker": "learner", "text": f"{TARGET_SENTENCE} Let us move on."},
        ]
    }

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=internal_app()), base_url="http://test"
        ) as client:
            response = await client.post(
                f"/internal/sessions/{row.id}/turns",
                json=payload,
                headers={"X-Service-Token": SERVICE_TOKEN},
            )

    assert response.status_code == 200, response.text
    logs = await review_logs(session)
    assert len(logs) == 1
    assert logs[0].mode == "spontaneous_live"
    assert logs[0].rating == 4
    assert logs[0].utterance_id is not None
    utterance = await session.get(Utterance, logs[0].utterance_id)
    assert utterance is not None and utterance.speaker == "learner"


async def test_turn_route_is_idempotent_when_the_worker_retries(
    session: Any, patched_scope: None, fake: FakeRouter
) -> None:
    node = await make_node(session)
    card = await make_card(session, node, due_at=FROZEN - timedelta(hours=1))
    row = await make_voice_session(session)
    for _ in range(2):
        fake.queue_structured(
            DETECTOR_PROFILE, verdict_payload((str(card.id), True, False, TARGET_SENTENCE))
        )
    payload = {
        "turns": [{"turn_index": 2, "speaker": "learner", "text": f"{TARGET_SENTENCE} Done."}]
    }

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=internal_app()), base_url="http://test"
        ) as client:
            for _ in range(2):
                response = await client.post(
                    f"/internal/sessions/{row.id}/turns",
                    json=payload,
                    headers={"X-Service-Token": SERVICE_TOKEN},
                )
                assert response.status_code == 200, response.text

    assert len(await review_logs(session)) == 1


async def test_turn_route_survives_a_detector_failure(
    session: Any, patched_scope: None, fake: FakeRouter
) -> None:
    node = await make_node(session)
    await make_card(session, node, due_at=FROZEN - timedelta(hours=1))
    row = await make_voice_session(session)
    fake.queue_failure(DETECTOR_PROFILE, RuntimeError("provider down"))
    payload = {
        "turns": [{"turn_index": 2, "speaker": "learner", "text": f"{TARGET_SENTENCE} Done."}]
    }

    with frozen_time(FROZEN):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=internal_app()), base_url="http://test"
        ) as client:
            response = await client.post(
                f"/internal/sessions/{row.id}/turns",
                json=payload,
                headers={"X-Service-Token": SERVICE_TOKEN},
            )

    assert response.status_code == 200, response.text
    assert await review_logs(session) == []
    utterance = await session.scalar(
        select(Utterance).where(Utterance.session_id == row.id, Utterance.speaker == "learner")
    )
    assert utterance is not None  # the turn is the evidence and it was persisted


# --------------------------------------------------------------------------- #
# Evidence source (verbatim preferred, dialogue flagged)
# --------------------------------------------------------------------------- #
def test_evidence_prefers_the_verbatim_transcript() -> None:
    from app.ext.reinjection import evidence_from_utterance

    utterance = Utterance(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=USER,
        turn_index=3,
        speaker="learner",
        transcript_stream="i would push back on that deadline",
        transcript_verbatim="I would, um, push back on that deadline",
    )

    evidence = evidence_from_utterance(utterance, session_id=utterance.session_id)

    assert evidence is not None
    assert evidence.source == "verbatim"
    assert evidence.learner_text == "I would, um, push back on that deadline"
    assert evidence.low_confidence is False
    assert evidence.utterance_id == utterance.id


def test_evidence_falls_back_to_the_dialogue_transcript() -> None:
    from app.ext.reinjection import evidence_from_utterance

    utterance = Utterance(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=USER,
        turn_index=3,
        speaker="learner",
        transcript_stream="I would push back on that deadline",
    )

    evidence = evidence_from_utterance(utterance, session_id=utterance.session_id)

    assert evidence is not None
    assert evidence.source == "dialogue"
    assert evidence.low_confidence is True


def test_evidence_of_an_empty_turn_is_none() -> None:
    from app.ext.reinjection import evidence_from_utterance

    utterance = Utterance(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=USER,
        turn_index=3,
        speaker="learner",
    )

    assert evidence_from_utterance(utterance, session_id=utterance.session_id) is None


# --------------------------------------------------------------------------- #
# Package surface
# --------------------------------------------------------------------------- #
def test_public_surface_matches_the_documented_api() -> None:
    import app.ext.reinjection as package

    for name in package.__all__:
        assert hasattr(package, name), name
    # The api seam imports this package without `llm_router` installed, so neither
    # the router nor the canonical prompting engine may be imported at module level.
    module_imports = _module_level_imports(package.inject) | _module_level_imports(
        package.detector
    )
    assert "app.ext.tutor.prompting" not in module_imports
    assert "llm_router" not in module_imports


def _module_level_imports(module: Any) -> set[str]:
    """``from x import y`` targets executed at import time of ``module``."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(module))
    return {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module
    }
