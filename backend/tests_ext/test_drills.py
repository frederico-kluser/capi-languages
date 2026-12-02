"""Tests of the Drills menu: shadowing + HVPT minimal pairs (ROADMAP §7 T6.4).

The two exercises of §7 T6.4 are exercised end to end through the HTTP surface
(``/api/ext/drills``) and through the pure helpers, always offline:

* shadowing (``content/protocols/shadowing.yaml``): 60–90 s excerpt, sentence
  captions, the 5–8 repetition ceiling, the last take stored under the §3.9
  layout and compared through the T5.1 CAPT path (ProsodyScore + contour);
* minimal pairs (``content/drills/minimal_pairs_pb.yaml``): ABX over the ≥ 4
  voices of the T3.4 ``tts_hvpt`` path, production graded by the same
  synchronous CAPT re-evaluation, families ordered by the weakest
  ``ep.error_nodes`` taxonomy.

Two invariants are asserted here, because they are the acceptance criteria that
are easiest to break silently:

* **drills never write the global error scoreboard** — every result carries
  ``counts_in_scoreboard: false`` and the test compares the row counts of every
  ``ep`` table a drill could have touched before and after calling all routes;
* **no threshold or voice count is hardcoded** — the menu follows a mocked
  canonical YAML/flags, and the CAPT path receives the excerpt text as its
  ``ReferenceText`` (two locale passes of ADR-019).

Fixtures reuse the T5.1 fakes (``tests_ext.test_capt``): the CAPT pipeline is
the real one, only the HTTP transport is scripted, so the evidence asserted here
is the canonical ``acoustic_evidence`` document.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.ext.api import PUBLIC_MODULES, PUBLIC_PREFIX, build_router, drills
from app.ext.api.deps import CurrentUser, current_user
from app.ext.capt.azure import (
    CaptAuthError,
    CaptBudgetError,
    CaptConfigurationError,
    CaptProviderError,
)
from app.ext.db.models import (
    Activity,
    DailyPlan,
    ErrorNode,
    FsrsParameters,
    ProviderUsage,
    SessionInsight,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
    Word,
    WordGameAnswer,
    WordGameSession,
    WordReviewLog,
)
from app.ext.tts import memory_service, set_service
from app.ext.tts.cache import MemoryTTSStore
from app.ext.tts.providers import TTSConfigurationError, TTSProviderError
from tests_ext.test_capt import (
    FakeAzureClient,
    _payload,
    _wav,
    install_fork_capt_profiles,
)

USER = 7
EXCERPT_ID = "excerpt_standup"
PAIR_ID = "mp_i_01"
REFERENCE_WORDS = ("the", "ship", "left")

#: Every ``ep`` table a drill must never write (the global error scoreboard and
#: everything the FSRS/plan cycle owns). ``provider_usage`` is intentionally
#: absent: the CAPT/TTS ledger is the only row a drill is allowed to create.
SCOREBOARD_MODELS = (
    VoiceSession,
    Utterance,
    ErrorNode,
    SpokenCard,
    SpokenReviewLog,
    SessionInsight,
    Activity,
    DailyPlan,
    FsrsParameters,
    Word,
    WordGameSession,
    WordGameAnswer,
    WordReviewLog,
)

#: The four voices the ABX block needs (``tts_hvpt`` params.accents in the fake
#: catalogue: us, uk, au, in).
HVPT_ACCENTS = {"us", "uk", "au", "in"}


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def tts_service() -> Iterator[None]:
    """Every test runs against the in-memory TTS service (no network, no cost)."""
    set_service(memory_service())
    yield
    set_service(None)


@pytest.fixture(autouse=True)
def fork_capt_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CAPT engine is kept for forks; the tests install its profile."""
    install_fork_capt_profiles(monkeypatch)


@pytest.fixture(autouse=True)
def audio_store() -> Iterator[MemoryTTSStore]:
    """In-process object store for the recorded last takes (§3.9 layout)."""
    store = MemoryTTSStore(bucket="ep-test")
    drills.set_audio_store(store)
    yield store
    drills.set_audio_store(None)


@pytest.fixture(autouse=True)
def capt_client(fork_capt_config: None) -> Iterator[FakeAzureClient]:
    """The real T5.1 pipeline with a scripted HTTP transport (golden payload)."""
    client = FakeAzureClient(_payload())
    drills.set_capt_client(client)
    yield client
    drills.set_capt_client(None)


@pytest.fixture
def patched_scope(session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the router's own transaction scope at the test session."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(drills, "session_scope", scope)


def build_app(*, override_user: bool = True) -> FastAPI:
    """The drills router mounted the way ``app.ext.api.mount_ext`` does."""
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("drills",)))
    if override_user:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    return application


def client(application: FastAPI | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application or build_app()),
        base_url="http://test",
    )


async def seed_node(
    session: Any,
    *,
    taxonomy: str = "vowel_collapse",
    pattern_key: str = "vowel_i_ih_merge",
    mastery: float = 0.2,
    user_id: int = USER,
) -> ErrorNode:
    """Insert one ``ep.error_nodes`` row (the weakness the drill prioritises)."""
    node = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description="scripted node",
        ewma_mastery=mastery,
    )
    session.add(node)
    await session.commit()
    return node


async def table_counts(session: Any) -> dict[str, int]:
    """Row count of every scoreboard table (the drill must keep all of them)."""
    counts: dict[str, int] = {}
    for model in SCOREBOARD_MODELS:
        value = (
            await session.execute(select(func.count()).select_from(model))
        ).scalar_one()
        counts[model.__name__] = int(value or 0)
    return counts


def shadowing_text() -> str:
    """The first built-in 60–90 s passage (already validated by the protocol)."""
    return drills.all_excerpts()[0].text


# --------------------------------------------------------------------------- #
# Registration, auth and the typed contract
# --------------------------------------------------------------------------- #
def test_the_drills_module_is_registered_on_the_public_seam() -> None:
    assert "drills" in PUBLIC_MODULES
    assert PUBLIC_PREFIX == "/api/ext"


def test_every_route_is_mounted_under_the_ext_prefix() -> None:
    paths = set(build_app().openapi()["paths"])
    assert paths == {
        "/api/ext/drills",
        "/api/ext/drills/minimal-pairs",
        "/api/ext/drills/minimal-pairs/{pair_id}/production",
        "/api/ext/drills/shadowing/excerpts",
        "/api/ext/drills/shadowing/audio",
        "/api/ext/drills/shadowing/evaluate",
    }


async def test_the_menu_requires_a_bearer_token() -> None:
    async with client(build_app(override_user=False)) as http:
        response = await http.get("/api/ext/drills")
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/ext/drills/minimal-pairs"),
        ("get", "/api/ext/drills/shadowing/excerpts"),
        ("post", "/api/ext/drills/shadowing/audio"),
        ("post", "/api/ext/drills/shadowing/evaluate"),
        ("post", "/api/ext/drills/minimal-pairs/mp_i_01/production"),
    ],
)
async def test_every_paid_or_personal_route_requires_auth(
    method: str, path: str
) -> None:
    async with client(build_app(override_user=False)) as http:
        response = await getattr(http, method)(path)
    assert response.status_code == 401


async def test_the_shadowing_audio_route_is_authenticated_even_with_a_valid_body() -> None:
    async with client(build_app(override_user=False)) as http:
        response = await http.post(
            "/api/ext/drills/shadowing/audio", json={"excerpt_id": EXCERPT_ID}
        )
    assert response.status_code == 401


# --------------------------------------------------------------------------- #
# The menu reads the canonical YAML and flags (no hardcoded numbers)
# --------------------------------------------------------------------------- #
async def test_the_menu_reads_the_shadowing_protocol_facts() -> None:
    async with client() as http:
        response = await http.get("/api/ext/drills")
    assert response.status_code == 200
    body = response.json()
    shadowing = body["shadowing"]
    assert shadowing["activity"] == "shadowing"
    assert shadowing["strand"] == "study"
    assert shadowing["passage_seconds"] == [60, 90]
    assert shadowing["repetitions"] == {"min": 5, "max": 8}
    assert shadowing["session_minutes"] == [10, 15]
    assert shadowing["warning_minutes"] == 10
    assert shadowing["record_last_take"] is True
    assert shadowing["takes_kept"] == 1
    assert "rhythm" in shadowing["feedback_focus"]
    assert "word_stress" in shadowing["feedback_focus"]
    assert "isolated_phoneme_guessing" in shadowing["feedback_avoid"]


async def test_the_protocol_values_are_not_hardcoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        drills,
        "shadowing_protocol",
        lambda: {
            "passage": {"seconds_min": 61, "seconds_max": 92},
            "repetitions": {"min": 6, "max": 9},
            "session": {"minutes_min": 11, "minutes_max": 16},
            "recording": {"record_last_take": False, "takes_kept": 2},
            "feedback": {"focus": ["rhythm"], "avoid": ["accent_erasure"]},
        },
    )
    async with client() as http:
        body = (await http.get("/api/ext/drills")).json()
    shadowing = body["shadowing"]
    assert shadowing["passage_seconds"] == [61, 92]
    assert shadowing["repetitions"] == {"min": 6, "max": 9}
    assert shadowing["session_minutes"] == [11, 16]
    assert shadowing["record_last_take"] is False
    assert shadowing["takes_kept"] == 2
    assert shadowing["feedback_focus"] == ["rhythm"]


async def test_the_menu_reports_the_five_canonical_families() -> None:
    async with client() as http:
        body = (await http.get("/api/ext/drills")).json()
    minimal = body["minimal_pairs"]
    assert minimal["activity"] == "minimal_pairs"
    assert minimal["pair_count"] == 42
    assert [category["id"] for category in minimal["categories"]] == [
        "i_ih",
        "e_ae",
        "u_uh",
        "coda_epenthesis",
        "palatalization",
    ]
    assert {"vowel_collapse", "pb_epenthesis", "pb_palatalization"} == {
        category["taxonomy"] for category in minimal["categories"]
    }
    assert "indicativa" in minimal["production_step_pt"]
    assert minimal["voices_min"] == 4


async def test_the_voice_minimum_comes_from_flags_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        drills,
        "ext_config",
        SimpleNamespace(flags=lambda: {"word_game": {"hvpt_min_voices": 6}}),
    )
    assert drills.hvpt_min_voices() == 6


async def test_the_menu_reports_the_offline_mode_is_off_by_default() -> None:
    async with client() as http:
        capt_local = (await http.get("/api/ext/drills")).json()["capt_local"]
    assert capt_local["enabled"] is False
    assert capt_local["configured"] is False
    assert capt_local["service_url"] is None
    assert "capt_local" in capt_local["note_pt"]


def test_the_offline_mode_is_reported_when_the_flag_is_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        drills,
        "ext_config",
        SimpleNamespace(profile_flags=lambda name=None: {"capt_local": True}),
    )
    info = drills.capt_local_info()
    assert info.enabled is True
    assert info.configured is False
    assert "services/capt-local" in info.note_pt


def test_the_offline_mode_reports_the_configured_service_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        drills,
        "ext_config",
        SimpleNamespace(profile_flags=lambda name=None: {"capt_local": True}),
    )
    monkeypatch.setenv(drills.CAPT_LOCAL_URL_ENV, "http://capt-local:8100")
    info = drills.capt_local_info()
    assert info.enabled is True
    assert info.configured is True
    assert info.service_url == "http://capt-local:8100"
    assert "capt-local:8100" in info.note_pt


async def test_the_menu_states_that_drills_do_not_count_in_the_scoreboard() -> None:
    async with client() as http:
        body = (await http.get("/api/ext/drills")).json()
    assert body["counts_in_scoreboard"] is False
    assert "placar" in body["scoreboard_note_pt"]


# --------------------------------------------------------------------------- #
# Shadowing content (60–90 s excerpts and their captions)
# --------------------------------------------------------------------------- #
def test_the_built_in_excerpts_are_inside_the_protocol_window() -> None:
    low, high = drills.shadowing_window()
    assert (low, high) == (60, 90)
    excerpts = drills.all_excerpts()
    assert len(excerpts) == 2
    for excerpt in excerpts:
        assert low <= excerpt.estimated_seconds <= high
        assert excerpt.source == "built_in"
        assert excerpt.sentences
        assert " ".join(excerpt.sentences) == excerpt.text


def test_the_word_and_duration_estimators_are_stable() -> None:
    text = "Let's ship the release on Friday. It is already tested."
    assert drills.count_words(text) == 10
    assert drills.estimate_seconds(text) == pytest.approx(4.0)
    assert drills.estimate_seconds("") == 0.0
    assert drills.split_sentences(text) == (
        "Let's ship the release on Friday.",
        "It is already tested.",
    )


def test_an_excerpt_outside_the_window_is_rejected_with_the_documented_reason() -> None:
    # 25 words are above the 120-character minimum but only ~10 s of speech.
    text = " ".join(["release"] * 25)
    with pytest.raises(drills.InvalidExcerpt) as error:
        drills.build_excerpt(
            excerpt_id="short",
            title_pt="Curto",
            text=text,
            source="imported",
        )
    assert "60" in str(error.value)
    assert "90" in str(error.value)


def test_an_imported_excerpt_is_validated_and_keyed_by_its_content() -> None:
    text = shadowing_text()
    first = drills.imported_excerpt(text)
    second = drills.imported_excerpt("  " + text + "  ")
    assert first.source == "imported"
    assert first.id == second.id
    assert first.id.startswith("imported_")
    assert first.text == text


def test_the_excerpt_resolution_prefers_the_built_in_id() -> None:
    excerpt = drills.resolve_excerpt(excerpt_id=EXCERPT_ID, text=None)
    assert excerpt.id == EXCERPT_ID
    with pytest.raises(drills.InvalidExcerpt):
        drills.resolve_excerpt(excerpt_id=None, text=None)


def test_an_unknown_built_in_excerpt_is_an_invalid_excerpt() -> None:
    with pytest.raises(drills.InvalidExcerpt):
        drills.excerpt_by_id("does-not-exist")


# --------------------------------------------------------------------------- #
# Shadowing reference audio (T3.4 three guided speeds)
# --------------------------------------------------------------------------- #
async def test_the_built_in_excerpts_are_listed_without_paying_for_tts() -> None:
    async with client() as http:
        response = await http.get("/api/ext/drills/shadowing/excerpts")
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert [item["id"] for item in body["items"]] == [
        "excerpt_standup",
        "excerpt_deadline",
    ]
    assert body["passage_seconds"] == [60, 90]
    assert body["repetitions"] == {"min": 5, "max": 8}
    assert body["session_minutes"] == [10, 15]
    for item in body["items"]:
        assert item["sentences"]
        assert 60 <= item["estimated_seconds"] <= 90


async def test_the_reference_audio_has_the_three_guided_speeds() -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/audio", json={"excerpt_id": EXCERPT_ID}
        )
    assert response.status_code == 200
    body = response.json()
    assert body["excerpt"]["id"] == EXCERPT_ID
    assert [clip["speed"] for clip in body["audio"]] == [0.75, 1.0, 1.15]
    assert all(clip["url"] for clip in body["audio"])
    assert body["reference_audio_url"] in {clip["url"] for clip in body["audio"]}
    assert body["generated"] == 3
    assert body["provider"] and body["model"]


async def test_the_reference_audio_is_reused_from_the_cache_on_a_second_call() -> None:
    async with client() as http:
        first = (await http.post("/api/ext/drills/shadowing/audio", json={"excerpt_id": EXCERPT_ID})).json()
        second = (await http.post("/api/ext/drills/shadowing/audio", json={"excerpt_id": EXCERPT_ID})).json()
    assert first["generated"] == 3
    assert second["generated"] == 0
    assert second["cache_hits"] == 3
    assert second["cost_usd"] == 0.0


async def test_an_imported_excerpt_can_be_synthesized() -> None:
    text = shadowing_text()
    async with client() as http:
        response = await http.post("/api/ext/drills/shadowing/audio", json={"text": text})
    assert response.status_code == 200
    body = response.json()
    assert body["excerpt"]["source"] == "imported"
    assert len(body["audio"]) == 3


async def test_a_short_imported_excerpt_is_a_422() -> None:
    async with client() as http:
        response = await http.post("/api/ext/drills/shadowing/audio", json={"text": "Too short."})
    assert response.status_code == 422
    assert "60" in response.json()["detail"]


async def test_an_unknown_extra_field_is_rejected_by_the_typed_body() -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/audio",
            json={"excerpt_id": EXCERPT_ID, "speed": 2.0},
        )
    assert response.status_code == 422


async def test_a_tts_failure_is_a_503_with_a_factual_detail() -> None:
    class Unavailable:
        async def generate_card_audio(self, card: Any) -> dict[str, Any]:
            raise TTSConfigurationError("no TTS provider configured")

    drills.set_tts_service(Unavailable())  # type: ignore[arg-type]
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/audio", json={"excerpt_id": EXCERPT_ID}
        )
    assert response.status_code == 503
    assert "TTS" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# Shadowing evaluation (last take stored + T5.1 prosody/contour comparison)
# --------------------------------------------------------------------------- #
async def test_the_last_take_is_stored_and_compared_through_the_capt_path(
    patched_scope: None, audio_store: MemoryTTSStore, capt_client: FakeAzureClient
) -> None:
    wav = _wav()
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", wav, "audio/wav")},
            data={"excerpt_id": EXCERPT_ID, "takes": "6"},
        )
    assert response.status_code == 200
    body = response.json()
    # the take was stored under takes/{segment}/{uuid}.wav and its bytes survive
    assert body["take_key"].startswith("takes/drill-shadowing-")
    assert body["take_key"].endswith(".wav")
    assert await audio_store.get(body["take_key"]) == wav
    assert body["take_url"]
    # the comparison is the ProsodyScore plus the word-level contour of T5.1
    assert body["prosody_score"] == 81.0
    assert body["accuracy_score"] == 72.5
    assert body["fluency_score"] == 88.0
    assert body["missing_break"] is True
    assert body["unexpected_break"] is False
    assert body["monotone"] is False
    assert [point["word"] for point in body["contour"]] == list(REFERENCE_WORDS)
    ship = next(point for point in body["contour"] if point["word"] == "ship")
    assert ship["accuracy_score"] == 42.0
    assert ship["error_type"] == "mispronunciation"
    assert body["pauses"] == []
    assert body["rhythm"]["spoken_seconds"] == 3.0
    assert body["rhythm"]["target_seconds"] == pytest.approx(
        drills.estimate_seconds(shadowing_text())
    )
    assert body["takes"] == 6
    assert body["takes_kept"] == 1
    assert body["record_last_take"] is True
    # the CAPT request used the excerpt itself as ReferenceText, two passes (ADR-019)
    assert [request.language for request in capt_client.requests_seen] == ["en-GB", "en-US"]
    assert all(
        request.reference_text == shadowing_text()
        for request in capt_client.requests_seen
    )


async def test_the_shadowing_result_never_enters_the_scoreboard(
    patched_scope: None,
) -> None:
    async with client() as http:
        body = (
            await http.post(
                "/api/ext/drills/shadowing/evaluate",
                files={"audio": ("take.wav", _wav(), "audio/wav")},
                data={"excerpt_id": EXCERPT_ID},
            )
        ).json()
    assert body["counts_in_scoreboard"] is False
    assert "placar" in body["scoreboard_note_pt"]
    assert "prosódia" in body["note_pt"]


async def test_the_repetition_ceiling_comes_from_the_protocol(patched_scope: None) -> None:
    async with client() as http:
        too_many = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": EXCERPT_ID, "takes": "9"},
        )
        top = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": EXCERPT_ID, "takes": "8"},
        )
    assert too_many.status_code == 422
    assert "8 repetições" in too_many.json()["detail"]
    assert top.status_code == 200
    assert top.json()["takes"] == 8


async def test_a_take_of_zero_repetitions_is_rejected_by_the_form() -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": EXCERPT_ID, "takes": "0"},
        )
    assert response.status_code == 422


async def test_the_evaluation_requires_audio(patched_scope: None) -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate", data={"excerpt_id": EXCERPT_ID}
        )
    assert response.status_code == 422
    assert response.json()["detail"] == "audio is required"


async def test_an_empty_audio_file_is_a_422(patched_scope: None) -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", b"", "audio/wav")},
            data={"excerpt_id": EXCERPT_ID},
        )
    assert response.status_code == 422
    assert "empty" in response.json()["detail"]


async def test_an_upload_over_the_limit_is_a_413(
    patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drills, "MAX_AUDIO_BYTES", 16)
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": EXCERPT_ID},
        )
    assert response.status_code == 413
    assert "must be at most" in response.json()["detail"]


async def test_a_malformed_wav_is_a_422_from_the_capt_audio_error(
    patched_scope: None,
) -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", b"not a wav", "audio/wav")},
            data={"excerpt_id": EXCERPT_ID},
        )
    assert response.status_code == 422


async def test_silence_is_a_422_instead_of_a_provider_retry(patched_scope: None) -> None:
    drills.set_capt_client(FakeAzureClient({"RecognitionStatus": "NoMatch"}))
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": EXCERPT_ID},
        )
    assert response.status_code == 422


async def test_an_unknown_excerpt_in_the_evaluation_is_a_422(patched_scope: None) -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": "not-a-real-excerpt"},
        )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (CaptAuthError("bad key"), 502),
        (CaptProviderError("boom"), 502),
        (CaptBudgetError("over budget"), 429),
        (CaptConfigurationError("no key"), 503),
    ],
)
async def test_the_typed_capt_errors_are_mapped_to_http(
    patched_scope: None,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected_status: int,
) -> None:
    async def failing(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(drills, "evaluate_take", failing)
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": EXCERPT_ID},
        )
    assert response.status_code == expected_status


async def test_a_missing_capt_configuration_is_a_503(
    patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unconfigured() -> Any:
        raise CaptConfigurationError("AZURE_SPEECH_KEY is not configured")

    drills.set_capt_client(None)
    monkeypatch.setattr(drills, "build_client", unconfigured)
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
            data={"excerpt_id": EXCERPT_ID},
        )
    assert response.status_code == 503
    assert "CAPT" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# Minimal pairs: weak-first selection from the canonical file
# --------------------------------------------------------------------------- #
def test_the_canonical_file_has_forty_two_pairs_in_five_families() -> None:
    pairs = drills.content_pairs()
    assert len(pairs) == 42
    assert len({pair.id for pair in pairs}) == 42
    assert len(drills.pair_categories()) == 5
    assert sum(category.pair_count for category in drills.pair_categories()) == 42
    assert all(pair.trap_pt and pair.sentence for pair in pairs)


def test_only_vowel_contrasts_are_abx_candidates() -> None:
    pairs = drills.content_pairs()
    perception = [pair for pair in pairs if pair.perception]
    assert len(perception) == 25
    assert all(pair.kind == "vowel_contrast" for pair in perception)
    assert all(not pair.perception for pair in pairs if pair.kind == "trap_form")


def test_the_families_are_ranked_by_the_weakest_error_node() -> None:
    nodes = [
        SimpleNamespace(taxonomy="vowel_collapse", ewma_mastery=0.2),
        SimpleNamespace(taxonomy="pb_epenthesis", ewma_mastery=0.9),
    ]
    ranked = drills.rank_categories(nodes)
    assert [item.category.id for item in ranked] == [
        "i_ih",
        "e_ae",
        "u_uh",
        "coda_epenthesis",
        "palatalization",
    ]
    assert [item.mastery for item in ranked] == [0.2, 0.2, 0.2, 0.9, None]


def test_an_unmeasured_family_is_not_treated_as_weak() -> None:
    nodes = [SimpleNamespace(taxonomy="pb_palatalization", ewma_mastery=0.85)]
    ranked = drills.rank_categories(nodes)
    assert [item.category.id for item in ranked] == [
        "palatalization",
        "i_ih",
        "e_ae",
        "u_uh",
        "coda_epenthesis",
    ]


def test_an_unparseable_mastery_is_ignored_instead_of_making_a_family_weak() -> None:
    nodes = [
        SimpleNamespace(taxonomy="vowel_collapse", ewma_mastery=None),
        SimpleNamespace(taxonomy="pb_epenthesis", ewma_mastery="not-a-number"),
    ]
    ranked = drills.rank_categories(nodes)
    assert all(item.mastery is None for item in ranked)


def test_the_default_page_puts_the_perception_pairs_first() -> None:
    priorities = drills.rank_categories([])
    selected = drills.select_pairs(priorities, limit=drills.DEFAULT_PAIR_LIMIT)
    assert len(selected) == 8
    perception = [pair for pair in selected if pair.perception]
    assert len(perception) == 6
    assert selected[: len(perception)] == perception
    assert len({pair.category_id for pair in selected}) == 5


def test_the_round_robin_keeps_a_weak_family_first() -> None:
    ranked = drills.rank_categories(
        [SimpleNamespace(taxonomy="vowel_collapse", ewma_mastery=0.1)]
    )
    selected = drills.select_pairs(ranked, limit=8)
    assert selected[0].category_id == "i_ih"
    assert [pair.category_id for pair in selected[:3]] == ["i_ih", "e_ae", "u_uh"]


async def test_the_page_is_ordered_by_the_weakest_seeded_node(
    patched_scope: None, session: Any
) -> None:
    await seed_node(session, taxonomy="vowel_collapse", mastery=0.1)
    await seed_node(
        session,
        taxonomy="pb_epenthesis",
        pattern_key="epenthesis_final_coda",
        mastery=0.95,
    )
    async with client() as http:
        body = (await http.get("/api/ext/drills/minimal-pairs")).json()
    assert [row["category_id"] for row in body["prioritized_by"]] == [
        "i_ih",
        "e_ae",
        "u_uh",
        "coda_epenthesis",
        "palatalization",
    ]
    assert [row["mastery"] for row in body["prioritized_by"]] == [0.1, 0.1, 0.1, 0.95, None]
    assert body["items"][0]["category_id"] == "i_ih"


async def test_the_page_has_the_four_voice_abx_block(patched_scope: None) -> None:
    from app.ext.tts.providers import pinned_voices

    expected_voices = {voice.id for voice in pinned_voices("tts_hvpt")}
    async with client() as http:
        body = (await http.get("/api/ext/drills/minimal-pairs")).json()
    assert body["count"] == body["limit"] == drills.DEFAULT_PAIR_LIMIT
    assert body["voices_min"] == 4
    assert body["counts_in_scoreboard"] is False
    perception = [item for item in body["items"] if item["perception"]]
    assert len(perception) >= 4
    for item in perception:
        assert item["audio_ready"] is True
        for side in ("audio_a", "audio_b"):
            clips = item[side]
            assert len(clips) >= 4
            assert {clip["accent"] for clip in clips} == HVPT_ACCENTS
            assert all(clip["url"] for clip in clips)
            assert {clip["voice"] for clip in clips} == expected_voices


async def test_the_production_only_pairs_come_after_the_perception_ones(
    patched_scope: None,
) -> None:
    async with client() as http:
        body = (await http.get("/api/ext/drills/minimal-pairs")).json()
    flags = [item["perception"] for item in body["items"]]
    assert flags == sorted(flags, reverse=True)
    production_only = [item for item in body["items"] if not item["perception"]]
    assert production_only
    for item in production_only:
        assert item["audio_b"] == []
        assert item["production"] is True


async def test_a_pair_keeps_its_canonical_words_and_ipa(patched_scope: None) -> None:
    async with client() as http:
        body = (await http.get("/api/ext/drills/minimal-pairs")).json()
    ship = next(item for item in body["items"] if item["id"] == PAIR_ID)
    assert ship["a"] == {
        "word": "ship",
        "ipa": "/ʃɪp/",
        "gloss_pt": "enviar, embarcar",
    }
    assert ship["b"] == {"word": "sheep", "ipa": "/ʃiːp/", "gloss_pt": "ovelha"}
    assert ship["taxonomy"] == "vowel_collapse"
    assert ship["trap_pt"]
    assert ship["sentence"]


async def test_the_page_respects_the_limit_bounds(patched_scope: None) -> None:
    async with client() as http:
        zero = await http.get("/api/ext/drills/minimal-pairs?limit=0")
        too_many = await http.get("/api/ext/drills/minimal-pairs?limit=13")
        small = await http.get("/api/ext/drills/minimal-pairs?limit=2")
    assert zero.status_code == 422
    assert too_many.status_code == 422
    assert small.status_code == 200
    assert small.json()["count"] == 2


async def test_a_voice_shortage_is_reported_without_losing_production(
    patched_scope: None,
) -> None:
    class ThreeVoices:
        async def generate_hvpt_audio(self, term: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return [
                {"voice": f"v{index}", "accent": accent, "speed": 1.0, "url": f"u{index}"}
                for index, accent in enumerate(("us", "uk", "au"))
            ]

    drills.set_tts_service(ThreeVoices())  # type: ignore[arg-type]
    async with client() as http:
        body = (await http.get("/api/ext/drills/minimal-pairs")).json()
    assert body["notice_pt"]
    assert "Áudio HVPT indisponível" in body["notice_pt"]
    for item in body["items"]:
        assert item["audio_ready"] is False
        assert item["production"] is True


def test_the_hvpt_failure_helper_returns_the_reason() -> None:
    class Offline:
        async def generate_hvpt_audio(self, term: Any, **kwargs: Any) -> list[dict[str, Any]]:
            raise TTSProviderError("fake", "offline")

    import asyncio

    clips, reason = asyncio.run(drills.word_clips(Offline(), "ship"))  # type: ignore[arg-type]
    assert clips == []
    assert reason and "offline" in reason


# --------------------------------------------------------------------------- #
# Production: indicative CAPT grade of one side of a pair
# --------------------------------------------------------------------------- #
async def test_the_production_grade_comes_from_the_scripted_capt_path(
    patched_scope: None, capt_client: FakeAzureClient
) -> None:
    async with client() as http:
        response = await http.post(
            f"/api/ext/drills/minimal-pairs/{PAIR_ID}/production",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["pair_id"] == PAIR_ID
    assert body["target_word"] == "ship"
    assert body["target_ipa"] == "/ʃɪp/"
    assert body["expected_ipa"] == "/ʃɪp/"
    assert body["accuracy_score"] == 42.0
    assert body["pron_score"] == 78.4
    assert body["fluency_score"] == 88.0
    heard = next(phoneme for phoneme in body["phonemes"] if phoneme["phoneme"] == "ɪ")
    assert heard["heard"] == "i"
    assert heard["score"] == 40.0
    deviation = body["deviations"][0]
    assert deviation["taxonomy"] == "vowel_collapse"
    assert deviation["word"] == "ship"
    assert deviation["expected_ipa"] == "ʃɪp"
    assert deviation["heard_ipa"] == "ʃip"
    assert deviation["rule"].startswith("vowel_i_ih_merge")
    assert body["heard_ipa"] == "/ðʃiplɛft/"
    # the reference text of the CAPT pass is the pair word itself
    assert capt_client.requests_seen[0].reference_text == "ship"


async def test_the_production_grade_is_indicative_and_never_schedules(
    patched_scope: None,
) -> None:
    async with client() as http:
        body = (
            await http.post(
                f"/api/ext/drills/minimal-pairs/{PAIR_ID}/production",
                files={"audio": ("take.wav", _wav(), "audio/wav")},
            )
        ).json()
    assert body["indicative"] is True
    assert body["affects_rating"] is False
    assert body["counts_in_scoreboard"] is False
    assert "indicativa" in body["note_pt"]


async def test_an_unknown_pair_is_a_404(patched_scope: None) -> None:
    async with client() as http:
        response = await http.post(
            "/api/ext/drills/minimal-pairs/not-a-pair/production",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
        )
    assert response.status_code == 404
    assert "minimal_pairs_pb.yaml" in response.json()["detail"]


async def test_production_requires_audio(patched_scope: None) -> None:
    async with client() as http:
        response = await http.post(f"/api/ext/drills/minimal-pairs/{PAIR_ID}/production")
    assert response.status_code == 422
    assert response.json()["detail"] == "audio is required"


async def test_production_rejects_an_empty_upload(patched_scope: None) -> None:
    async with client() as http:
        response = await http.post(
            f"/api/ext/drills/minimal-pairs/{PAIR_ID}/production",
            files={"audio": ("take.wav", b"", "audio/wav")},
        )
    assert response.status_code == 422


async def test_production_maps_a_provider_failure_to_502(
    patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing(*args: Any, **kwargs: Any) -> Any:
        raise CaptProviderError("azure is down")

    monkeypatch.setattr(drills, "evaluate_take", failing)
    async with client() as http:
        response = await http.post(
            f"/api/ext/drills/minimal-pairs/{PAIR_ID}/production",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
        )
    assert response.status_code == 502


async def test_production_maps_a_missing_configuration_to_503(
    patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unconfigured() -> Any:
        raise CaptConfigurationError("AZURE_SPEECH_KEY is not configured")

    drills.set_capt_client(None)
    monkeypatch.setattr(drills, "build_client", unconfigured)
    async with client() as http:
        response = await http.post(
            f"/api/ext/drills/minimal-pairs/{PAIR_ID}/production",
            files={"audio": ("take.wav", _wav(), "audio/wav")},
        )
    assert response.status_code == 503


# --------------------------------------------------------------------------- #
# Serialization helpers (canonical evidence -> wire)
# --------------------------------------------------------------------------- #
def test_the_prosody_scores_are_read_from_the_canonical_evidence() -> None:
    evidence = {
        "overall": {"accuracy_score": 70.0, "fluency_score": 80.0, "prosody_score": 65.0},
        "prosody": {"unexpected_break": True, "missing_break": False, "monotone": True},
    }
    scores = drills.prosody_scores(evidence)
    assert scores == {
        "prosody_score": 65.0,
        "accuracy_score": 70.0,
        "fluency_score": 80.0,
        "unexpected_break": True,
        "missing_break": False,
        "monotone": True,
    }


def test_the_rhythm_is_derived_from_the_audio_duration_and_the_excerpt() -> None:
    evidence = {"audio_duration_ms": 60_000, "words": [], "overall": {}}
    rhythm = drills.rhythm_of(evidence, " ".join(["word"] * 150))
    assert rhythm.target_seconds == 60.0
    assert rhythm.spoken_seconds == 60.0
    assert rhythm.ratio == 1.0
    assert rhythm.articulation_rate_wpm == 150.0


def test_the_contour_and_the_pauses_tolerate_missing_fields() -> None:
    assert drills.contour_of({}) == []
    assert drills.pauses_of({}) == []
    evidence = {
        "words": [{"word": "ship", "accuracy_score": 42.0}],
        "prosody": {"all_pause_list": [{"start_ms": 100, "duration_ms": 200}]},
    }
    contour = drills.contour_of(evidence)
    assert contour[0].word == "ship"
    assert contour[0].duration_ms == 0
    assert contour[0].error_type == "none"
    assert drills.pauses_of(evidence)[0].start_ms == 100
    assert drills.heard_ipa({}) is None


def test_the_content_error_is_raised_for_a_broken_canonical_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        drills,
        "minimal_pairs_document",
        lambda: {"categories": [{"id": "i_ih", "taxonomy": "vowel_collapse", "pairs": []}]},
    )
    with pytest.raises(drills.ContentError):
        drills.content_pairs()


# --------------------------------------------------------------------------- #
# The scoreboard invariant, asserted end to end
# --------------------------------------------------------------------------- #
async def test_no_drill_route_writes_the_global_error_scoreboard(
    patched_scope: None, session: Any
) -> None:
    await seed_node(session, taxonomy="vowel_collapse", mastery=0.3)
    before = await table_counts(session)
    wav = _wav()
    async with client() as http:
        menu = await http.get("/api/ext/drills")
        pairs = await http.get("/api/ext/drills/minimal-pairs")
        audio = await http.post(
            "/api/ext/drills/shadowing/audio", json={"excerpt_id": EXCERPT_ID}
        )
        shadowing = await http.post(
            "/api/ext/drills/shadowing/evaluate",
            files={"audio": ("take.wav", wav, "audio/wav")},
            data={"excerpt_id": EXCERPT_ID, "takes": "6"},
        )
        production = await http.post(
            f"/api/ext/drills/minimal-pairs/{PAIR_ID}/production",
            files={"audio": ("take.wav", wav, "audio/wav")},
        )
    assert [menu.status_code, pairs.status_code, audio.status_code] == [200, 200, 200]
    assert [shadowing.status_code, production.status_code] == [200, 200]
    for response, key in (
        (menu, "counts_in_scoreboard"),
        (pairs, "counts_in_scoreboard"),
        (shadowing, "counts_in_scoreboard"),
        (production, "counts_in_scoreboard"),
    ):
        assert response.json()[key] is False
    after = await table_counts(session)
    assert after == before, "a drill route wrote a scoreboard table"
    # the only rows a drill may add are the TTS/CAPT ledger entries
    usage = (
        await session.execute(select(func.count()).select_from(ProviderUsage))
    ).scalar_one()
    assert int(usage) > 0
    # and the error node of the learner is untouched (same mastery, same count)
    node = (await session.execute(select(ErrorNode))).scalar_one()
    assert float(node.ewma_mastery) == pytest.approx(0.3)
    assert node.recurrence_count == 1
    assert uuid.UUID(str(node.id))
