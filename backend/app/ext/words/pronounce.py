"""Optional pronunciation step of the word game (ROADMAP §4.5 step 3, §7 T6.5).

§4.5 describes a third, **optional** step of a word round: after the translation
step the learner *says the word* and the scripted CAPT of T5.1 assesses it with
``ReferenceText`` = the word, phoneme granularity and IPA — returning the
**expected vs heard IPA** and the PB→EN hint of the taxonomy. This module owns
that step, and nothing else in the game changes:

* **behind the flag** — ``word_game.pronunciation.enabled`` in
  ``config/flags.yaml`` (§3.6). Disconnecting the flag removes the step; the two
  answering steps, the queue and the FSRS grade of T4.6 keep working untouched.
  The canonical block already carries the three keys this module reads, and the
  loader keeps documented in-code fallbacks (``enabled=false``,
  ``affects_rating=false``, ``min_word_precision_to_affect=0.80``,
  ``engine=capt_primary``) so an older generated file cannot crash the game;
* **the score is indicative** — ADR-012: evaluating an isolated word is the least
  reliable CAPT case (Azure per-word r = 0.62, K1 graph K1-2), so
  ``affects_rating`` stays false until the per-word precision of the golden set
  reaches ``min_word_precision_to_affect`` (0.80). :data:`RATING_WRITE_ENABLED`
  is the code gate: no ``ep.word_review_logs`` row is ever written for this step,
  and the measurement that would flip it lives in ``eval/eval_word_pron.py``
  (§R4.7). The decision itself is §R3 ADR-012;
* **the engine is pluggable** — the pronunciation engine is looked up by the
  configured profile name (:data:`ENGINES`). Today the only adapter is
  :class:`CaptPrimaryEngine`, the scripted path of
  :func:`app.ext.capt.sync_takes.evaluate_take` with the ``capt_primary`` profile;
  a better model enters by adding its adapter and its ``providers.yaml`` profile
  and pointing ``word_game.pronunciation.engine`` at it — no game code changes;
* **audio + result are persisted** in ``ep.word_game_answers`` with step
  ``pronounce`` (§3.5): ``audio_s3_uri`` through the T4.2 object-store path
  (WAV PCM16 16 kHz mono, ADR-006, content-addressed so a retried request is
  idempotent), ``capt_json`` with the canonical ``acoustic_evidence`` and
  ``is_correct``/``rt_ms`` with the T4.6 semantics (boolean verdict; nullable
  reaction time bounded by :data:`app.ext.words.game.MAX_RT_MS`);
* **recurrent errors become practice** — two failed pronunciation attempts of the
  same word create one ``minimal_pairs``/``shadowing`` activity through the
  existing ``ep.activities`` path of T3.5 (deduplicated while one is pending).

Nothing here touches the FSRS preset ``words`` or the two-step appearance: the
pronunciation row is appended *after* the translation step and the game's
statistics/queue ignore it (:func:`app.ext.words.game.answer_records`).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.capt import taxonomy_map
from app.ext.capt.azure import (
    MISPRONUNCIATION_THRESHOLD,
    MODE_SCRIPTED,
    AzureSpeechClient,
)
from app.ext.capt.sync_takes import TakeAssessment, evaluate_take
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import Activity, Word, WordGameAnswer, WordGameSession
from app.ext.db.repo import add_activity, list_activities
from app.ext.srs.cards import as_utc, iso_utc, require_utc
from app.ext.tts.cache import TTSStore, utterance_key
from app.ext.verbatim.errors import VerbatimAudioError
from app.ext.verbatim.storage import UtteranceAudioStore, get_audio_store
from app.ext.words import game

logger = logging.getLogger("app.ext.words.pronounce")

#: ``ep.word_game_answers.step`` of this optional step (§3.5).
STEP: Final = "pronounce"

#: Where the canonical knobs live (§3.6) — quoted in every error message.
CONFIG_PATH: Final = "config/flags.yaml['word_game']['pronunciation']"

#: Provider profile of the scripted CAPT engine (§3.6 ``providers.yaml``).
ENGINE_CAPT_PRIMARY: Final = "capt_primary"

#: Documented in-code fallbacks of the flag block (§3.6). The canonical block
#: already carries every one of them; these values only cover a deployment whose
#: generated ``flags.yaml`` predates T6.5.
DEFAULT_ENABLED: Final = False
DEFAULT_AFFECTS_RATING: Final = False
DEFAULT_MIN_WORD_PRECISION: Final = 0.80
DEFAULT_ENGINE: Final = ENGINE_CAPT_PRIMARY

#: Longest accepted WAV of one word attempt (2 MiB ≈ 65 s of 16 kHz mono PCM16).
#: A word is a couple of seconds; the cap is the abuse guard of the route.
MAX_PRONOUNCE_WAV_BYTES: Final = 2 * 1024 * 1024

#: ADR-012: the FSRS write path stays off until §R4.7 measures the per-word
#: precision at or above ``min_word_precision_to_affect``. Flipping the config flag
#: alone never reschedules a word — the decision is §R3 ADR-012.
RATING_WRITE_ENABLED: Final = False

#: Failed pronunciation attempts of one word that make it a *recurrent* error and
#: create a ``minimal_pairs``/``shadowing`` activity (§7 T6.5). Product rule; it
#: has no canonical config key yet (proposed in §R4.7/§3.6 by the T6.5 note).
RECURRENT_ERROR_ATTEMPTS: Final = 2

#: Activity created for a low-accuracy word with no mapped taxonomy deviation.
DEFAULT_PRACTICE_ACTIVITY: Final = "shadowing"

#: Activity types of §4.3 this step may schedule (word-level drills).
PRACTICE_ACTIVITY_TYPES: Final[tuple[str, ...]] = ("minimal_pairs", "shadowing")

#: Human labels of the activities this step proposes (UI copy, not a threshold).
ACTIVITY_LABELS: Final[dict[str, str]] = {
    "minimal_pairs": "Pares mínimos",
    "shadowing": "Shadowing",
}

#: How many taxonomy hints one answer shows (one line each, §4.5).
MAX_HINTS: Final = 3


# --------------------------------------------------------------------------- #
# Typed errors
# --------------------------------------------------------------------------- #
class PronounceError(RuntimeError):
    """The pronunciation step cannot serve the request it was given."""


class PronunciationDisabled(PronounceError):
    """``word_game.pronunciation.enabled`` is false: the step does not exist."""


class PronounceConfigError(PronounceError):
    """``config/flags.yaml['word_game']['pronunciation']`` is unusable."""


class PronounceEngineError(PronounceError):
    """The configured pronunciation engine is not registered."""


class PronounceStateError(PronounceError):
    """The match/word state does not allow the pronunciation step."""


class PronounceAudioError(PronounceError):
    """The uploaded attempt is not the WAV the CAPT path needs (ADR-006)."""


# --------------------------------------------------------------------------- #
# Canonical configuration (§3.6)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class PronounceConfig:
    """The ``word_game.pronunciation`` block of ``config/flags.yaml`` as typed values."""

    enabled: bool = DEFAULT_ENABLED
    affects_rating: bool = DEFAULT_AFFECTS_RATING
    min_word_precision_to_affect: float = DEFAULT_MIN_WORD_PRECISION
    engine: str = DEFAULT_ENGINE
    #: Locale sent to the CAPT engine; ``None`` keeps the project default (en-GB).
    language: str | None = None


def _as_bool(source: Mapping[str, Any], key: str, default: bool) -> bool:
    """Read a boolean; a missing key is the documented fallback, a bad type is an error."""
    if key not in source:
        return default
    value = source[key]
    if not isinstance(value, bool):
        raise PronounceConfigError(f"{CONFIG_PATH}['{key}'] must be a boolean, got {value!r}")
    return value


def _as_fraction(source: Mapping[str, Any], key: str, default: float) -> float:
    """Read a probability in ``[0, 1]``; a missing key is the documented fallback."""
    if key not in source:
        return default
    value = source[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PronounceConfigError(f"{CONFIG_PATH}['{key}'] must be a number, got {value!r}")
    number = float(value)
    if not 0.0 <= number <= 1.0:
        raise PronounceConfigError(f"{CONFIG_PATH}['{key}'] must be in [0, 1], got {value!r}")
    return number


def _as_engine(source: Mapping[str, Any], default: str) -> str:
    """Read the engine profile name; a missing key is the documented fallback."""
    if "engine" not in source:
        return default
    value = source["engine"]
    if not isinstance(value, str) or not value.strip():
        raise PronounceConfigError(
            f"{CONFIG_PATH}['engine'] must be a non-empty profile name, got {value!r}"
        )
    return value.strip()


def load_config(flags: Mapping[str, Any] | None = None) -> PronounceConfig:
    """Read the pronunciation step from ``config/flags.yaml``.

    ``flags`` is the whole document (or a stand-in for tests); the canonical file
    is read when it is omitted. The block is optional on purpose: a generated
    ``flags.yaml`` without it (older deployment) yields the documented defaults,
    while a present-but-malformed block fails loudly instead of enabling a paid
    step by accident.
    """
    source = flags if flags is not None else ext_config.flags()
    if not isinstance(source, Mapping):
        raise PronounceConfigError("config/flags.yaml must be a mapping")
    word_game = source.get("word_game")
    if not isinstance(word_game, Mapping):
        # The T4.6 loader raises for the game block; the optional step just stays off.
        return PronounceConfig()
    pronunciation = word_game.get("pronunciation")
    if pronunciation is None:
        return PronounceConfig()
    if not isinstance(pronunciation, Mapping):
        raise PronounceConfigError(f"{CONFIG_PATH} must be a mapping, got {pronunciation!r}")
    return PronounceConfig(
        enabled=_as_bool(pronunciation, "enabled", DEFAULT_ENABLED),
        affects_rating=_as_bool(pronunciation, "affects_rating", DEFAULT_AFFECTS_RATING),
        min_word_precision_to_affect=_as_fraction(
            pronunciation, "min_word_precision_to_affect", DEFAULT_MIN_WORD_PRECISION
        ),
        engine=_as_engine(pronunciation, DEFAULT_ENGINE),
        language=(
            None
            if pronunciation.get("language") in (None, "")
            else str(pronunciation["language"]).strip() or None
        ),
    )


# --------------------------------------------------------------------------- #
# Pluggable engine
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class EngineAssessment:
    """What one engine returns for one attempt: canonical evidence plus its cost."""

    evidence: dict[str, Any]
    engine: str
    latency_ms: int = 0
    requests: int = 0


class PronunciationEngine(Protocol):
    """The seam a future CAPT model implements; today only :class:`CaptPrimaryEngine`."""

    name: str

    async def assess(
        self,
        audio: bytes,
        *,
        reference_text: str,
        language: str | None = None,
        session: AsyncSession | None = None,
        utterance_id: uuid.UUID | str | None = None,
    ) -> EngineAssessment: ...


class CaptPrimaryEngine:
    """Scripted CAPT through T5.1 (``ReferenceText`` = the word, phoneme IPA).

    ``client_factory`` is the test/diagnostic seam of the T5.1 client; the real
    path builds the configured Azure client and lets :func:`evaluate_take` close
    it. Budget gating and the ``ep.provider_usage`` ledger stay where T5.1 put
    them: inside ``evaluate_take`` (the caller cannot forget to bill).
    """

    name = ENGINE_CAPT_PRIMARY

    def __init__(
        self, client_factory: Callable[[], AzureSpeechClient] | None = None
    ) -> None:
        self._client_factory = client_factory

    async def assess(
        self,
        audio: bytes,
        *,
        reference_text: str,
        language: str | None = None,
        session: AsyncSession | None = None,
        utterance_id: uuid.UUID | str | None = None,
    ) -> EngineAssessment:
        client = self._client_factory() if self._client_factory is not None else None
        try:
            take: TakeAssessment = await evaluate_take(
                audio,
                reference_text=reference_text,
                mode=MODE_SCRIPTED,
                utterance_id=utterance_id,
                language=language,
                client=client,
                session=session,
                record=True,
            )
        finally:
            if client is not None:
                await client.aclose()
        return EngineAssessment(
            evidence=dict(take.evidence),
            engine=self.name,
            latency_ms=int(take.latency_ms),
            requests=int(take.requests),
        )


#: Registry of pronunciation engines by the profile name the config selects.
ENGINES: dict[str, PronunciationEngine] = {}


def register_engine(engine: PronunciationEngine, *, replace: bool = False) -> None:
    """Register one engine under its ``name`` (the pluggability seam)."""
    name = str(getattr(engine, "name", "") or "").strip()
    if not name:
        raise PronounceEngineError("a pronunciation engine needs a non-empty name")
    if name in ENGINES and not replace:
        raise PronounceEngineError(f"a pronunciation engine named {name!r} is already registered")
    ENGINES[name] = engine


def unregister_engine(name: str) -> None:
    """Remove one engine (tests; also the seam to retire a model)."""
    ENGINES.pop(name, None)


def registered_engines() -> tuple[str, ...]:
    """The engine names a ``word_game.pronunciation.engine`` may select."""
    return tuple(sorted(ENGINES))


def engine_for(config: PronounceConfig) -> PronunciationEngine:
    """The configured engine, or :class:`PronounceEngineError` when it is unknown."""
    engine = ENGINES.get(config.engine)
    if engine is None:
        raise PronounceEngineError(
            f"{CONFIG_PATH}['engine'] selects {config.engine!r}, which is not registered; "
            f"known engines: {list(registered_engines())}"
        )
    return engine


def set_capt_client_factory(factory: Callable[[], AzureSpeechClient] | None) -> None:
    """Point the ``capt_primary`` engine at an injected client (tests, diagnostics)."""
    unregister_engine(ENGINE_CAPT_PRIMARY)
    register_engine(CaptPrimaryEngine(factory))


#: Register the engine the canonical profile uses today (§3.6 ``capt_primary``).
register_engine(CaptPrimaryEngine())


# --------------------------------------------------------------------------- #
# One result: expected vs heard IPA, PB hint, indicative verdict
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class PbHint:
    """One taxonomy hint of the PB→EN evidence (label, tip and drill of §4.2/§4.3)."""

    taxonomy: str
    label_pt: str
    tip_pt: str
    expected_ipa: str
    heard_ipa: str
    rule: str
    activities: tuple[str, ...] = ()

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape (the taxonomy content drives the copy, not code)."""
        return {
            "taxonomy": self.taxonomy,
            "label_pt": self.label_pt,
            "tip_pt": self.tip_pt,
            "expected_ipa": self.expected_ipa,
            "heard_ipa": self.heard_ipa,
            "rule": self.rule,
            "activities": list(self.activities),
        }


@dataclass(frozen=True, slots=True)
class PronunciationResult:
    """The indicative assessment of one spoken word (§4.5 step 3)."""

    term: str
    expected_ipa: str | None
    heard_ipa: str | None
    accuracy_score: float | None
    is_correct: bool
    verdict: str
    indicative: bool
    affects_rating: bool
    engine: str
    hints: tuple[PbHint, ...] = field(default_factory=tuple)
    deviations: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape of the result (no provider credential, no object key)."""
        return {
            "term": self.term,
            "expected_ipa": self.expected_ipa,
            "heard_ipa": self.heard_ipa,
            "accuracy_score": self.accuracy_score,
            "is_correct": self.is_correct,
            "verdict": self.verdict,
            "indicative": self.indicative,
            "affects_rating": self.affects_rating,
            "engine": self.engine,
            "hints": [hint.public() for hint in self.hints],
            "deviations": [dict(item) for item in self.deviations],
        }


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number else None


def _word_report(evidence: Mapping[str, Any], term: str) -> Mapping[str, Any] | None:
    """The CAPT word assessment of the target word (first one when it is absent)."""
    entries = evidence.get("words")
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        return None
    reports = [
        item for item in entries if isinstance(item, Mapping) and str(item.get("word") or "")
    ]
    target = str(term or "").strip().casefold()
    for report in reports:
        if str(report.get("word") or "").strip().casefold() == target:
            return report
    return reports[0] if reports else None


def _ipa_pair(report: Mapping[str, Any] | None) -> tuple[str | None, str | None]:
    """``(expected, heard)`` IPA of one word report, phoneme by phoneme."""
    if report is None:
        return None, None
    phonemes = report.get("phonemes")
    if not isinstance(phonemes, Sequence) or isinstance(phonemes, (str, bytes)):
        return None, None
    expected_parts: list[str] = []
    heard_parts: list[str] = []
    for item in phonemes:
        if not isinstance(item, Mapping):
            continue
        expected = str(item.get("phoneme") or "").strip()
        if not expected:
            continue
        expected_parts.append(expected)
        heard = item.get("heard")
        heard_parts.append(str(heard).strip() if heard else expected)
    expected_ipa = "".join(expected_parts).strip() or None
    heard_ipa = "".join(heard_parts).strip() or None
    return expected_ipa, heard_ipa


def _accuracy(evidence: Mapping[str, Any], report: Mapping[str, Any] | None) -> float | None:
    """Word accuracy, falling back to the full-text accuracy (never invented)."""
    if report is not None:
        score = _number(report.get("accuracy_score"))
        if score is not None:
            return max(0.0, min(100.0, score))
    overall = evidence.get("overall")
    if isinstance(overall, Mapping):
        score = _number(overall.get("accuracy_score"))
        if score is not None:
            return max(0.0, min(100.0, score))
    return None


def word_accuracy(evidence: Mapping[str, Any], word: Word | str) -> float | None:
    """Accuracy of the target word in one CAPT payload (``None`` when unmeasured).

    Public because the gate of ADR-012 is measured by ``eval/eval_word_pron.py``
    with the exact same rule the step shows to the learner: the word report's
    ``accuracy_score`` and, without a word report, the full-text accuracy.
    """
    term = word if isinstance(word, str) else str(getattr(word, "term", ""))
    return _accuracy(evidence, _word_report(evidence, term))


def _hints(evidence: Mapping[str, Any]) -> tuple[PbHint, ...]:
    """Group the acoustic deviations by taxonomy and attach the PB content of §4.2."""
    deviations = evidence.get("deviations")
    if not isinstance(deviations, Sequence) or isinstance(deviations, (str, bytes)):
        return ()
    chosen: dict[str, Mapping[str, Any]] = {}
    scores: dict[str, float] = {}
    for item in deviations:
        if not isinstance(item, Mapping):
            continue
        taxonomy = str(item.get("taxonomy") or "")
        if taxonomy not in taxonomy_map.ACOUSTIC_TAXONOMIES:
            continue
        score = _number(item.get("score"))
        value = 100.0 if score is None else score
        if taxonomy not in chosen or value < scores[taxonomy]:
            chosen[taxonomy] = item
            scores[taxonomy] = value
    content = taxonomy_map.pb_en()
    hints: list[PbHint] = []
    for taxonomy, item in chosen.items():
        node = content.get(taxonomy)
        spec = node if isinstance(node, Mapping) else {}
        hints.append(
            PbHint(
                taxonomy=taxonomy,
                label_pt=str(spec.get("label_pt") or taxonomy),
                tip_pt=str(spec.get("tip_pt") or ""),
                expected_ipa=str(item.get("expected_ipa") or ""),
                heard_ipa=str(item.get("heard_ipa") or ""),
                rule=str(item.get("rule") or ""),
                activities=tuple(str(entry) for entry in spec.get("activities") or ()),
            )
        )
    return tuple(hints[:MAX_HINTS])


def build_result(
    evidence: Mapping[str, Any],
    word: Word,
    *,
    config: PronounceConfig,
    engine: str = DEFAULT_ENGINE,
) -> PronunciationResult:
    """Turn canonical ``acoustic_evidence`` into the indicative step result.

    The verdict is factual: ``clear`` when the word accuracy reaches the
    provider-documented mispronunciation boundary (:data:`MISPRONUNCIATION_THRESHOLD`),
    ``attention`` below it. A CAPT payload without any word report never becomes
    an invented verdict — the accuracy stays ``None`` and the verdict is
    ``unmeasured``.
    """
    report = _word_report(evidence, str(word.term))
    expected_ipa, heard_ipa = _ipa_pair(report)
    if expected_ipa is None:
        expected_ipa = str(word.ipa or "").strip() or None
    accuracy = _accuracy(evidence, report)
    if accuracy is None:
        verdict = "unmeasured"
        is_correct = False
    else:
        is_correct = accuracy >= MISPRONUNCIATION_THRESHOLD
        verdict = "clear" if is_correct else "attention"
    affects_rating = bool(config.affects_rating and RATING_WRITE_ENABLED)
    if config.affects_rating and not RATING_WRITE_ENABLED:
        logger.warning(
            "%s says affects_rating, but ADR-012 keeps the FSRS write path disabled "
            "until the golden set measures the per-word precision",
            CONFIG_PATH,
        )
    raw_deviations = evidence.get("deviations")
    deviations = (
        tuple(dict(item) for item in raw_deviations if isinstance(item, Mapping))
        if isinstance(raw_deviations, Sequence) and not isinstance(raw_deviations, (str, bytes))
        else ()
    )
    return PronunciationResult(
        term=str(word.term),
        expected_ipa=expected_ipa,
        heard_ipa=heard_ipa,
        accuracy_score=None if accuracy is None else round(accuracy, 4),
        is_correct=is_correct,
        verdict=verdict,
        indicative=not affects_rating,
        affects_rating=affects_rating,
        engine=engine,
        hints=_hints(evidence),
        deviations=deviations,
    )


def rating_note(config: PronounceConfig) -> str:
    """Factual explanation of what the indicative score does (never generic praise)."""
    threshold = config.min_word_precision_to_affect
    if config.affects_rating and RATING_WRITE_ENABLED:
        return (
            "Nota validada: a precisão por palavra do golden set atingiu "
            f"{threshold:.0%} e a nota pode alterar o agendamento (ADR-012)."
        )
    return (
        "Nota indicativa: não altera o agendamento (FSRS) até a precisão por "
        f"palavra no golden set atingir {threshold:.0%} (ADR-012)."
    )


# --------------------------------------------------------------------------- #
# Audio of one attempt (T4.2 path: WAV PCM16 16 kHz mono, ADR-006)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class StoredPronunciation:
    """The written WAV of one attempt: object key, content identity and duration."""

    uri: str
    sha256: str
    size_bytes: int
    duration_ms: int


def audio_digest(audio: bytes) -> str:
    """Content identity of one attempt (also the idempotency key of the route)."""
    return hashlib.sha256(audio).hexdigest()


def expected_audio_key(user_id: int, session_id: uuid.UUID | str, digest: str) -> str:
    """The object key the T4.2 store will use for this content (§3.9 layout)."""
    return utterance_key(user_id, str(session_id), digest)


async def store_audio(
    audio: bytes,
    *,
    user_id: int,
    session_id: uuid.UUID | str,
    store: UtteranceAudioStore | TTSStore | None = None,
    max_bytes: int = MAX_PRONOUNCE_WAV_BYTES,
) -> StoredPronunciation:
    """Validate and write one attempt through the T4.2/T3.4 object store.

    The object key is content-addressed (``utterances/{user}/{match}/{sha256}.wav``),
    so a retried upload overwrites the same object instead of accumulating copies,
    and the key doubles as the idempotency key of the answer row.
    """
    if not audio:
        raise PronounceAudioError("the pronunciation attempt is empty")
    if len(audio) > max_bytes:
        raise PronounceAudioError(
            f"the pronunciation attempt is {len(audio)} bytes; the limit is {max_bytes}"
        )
    digest = audio_digest(audio)
    target = _audio_store(store)
    try:
        stored = await target.save_wav(
            user_id=user_id,
            session_id=str(session_id),
            utterance_id=digest,
            wav=audio,
        )
    except VerbatimAudioError as error:
        raise PronounceAudioError(str(error)) from error
    return StoredPronunciation(
        uri=stored.uri,
        sha256=digest,
        size_bytes=stored.size_bytes,
        duration_ms=stored.duration_ms,
    )


def _audio_store(store: UtteranceAudioStore | TTSStore | None) -> UtteranceAudioStore:
    """The T4.2 store: the process-wide one, or the injected backend (tests)."""
    if store is None:
        return get_audio_store()
    if isinstance(store, UtteranceAudioStore):
        return store
    return UtteranceAudioStore(store)


# --------------------------------------------------------------------------- #
# Reading and writing the answer row (§3.5)
# --------------------------------------------------------------------------- #
async def find_answer(
    session: AsyncSession,
    *,
    session_id: uuid.UUID,
    word_id: uuid.UUID,
    audio_uri: str,
) -> WordGameAnswer | None:
    """The row a retry of the same upload already produced (idempotent route)."""
    result = await session.execute(
        select(WordGameAnswer)
        .where(
            WordGameAnswer.session_id == session_id,
            WordGameAnswer.word_id == word_id,
            WordGameAnswer.step == STEP,
            WordGameAnswer.audio_s3_uri == audio_uri,
        )
        .order_by(WordGameAnswer.id)
        .limit(1)
    )
    return result.scalar_one_or_none()


async def word_was_played(
    session: AsyncSession, *, session_id: uuid.UUID, word_id: uuid.UUID
) -> bool:
    """True once the word has at least one answered step in this match.

    The pronunciation step is *after* the word was played (§4.5); it never opens a
    round by itself and never touches the queue.
    """
    total = (
        await session.execute(
            select(func.count())
            .select_from(WordGameAnswer)
            .where(
                WordGameAnswer.session_id == session_id,
                WordGameAnswer.word_id == word_id,
                WordGameAnswer.step.in_(game.PLAYABLE_STEPS),
            )
        )
    ).scalar_one()
    return int(total or 0) > 0


async def count_failed_attempts(
    session: AsyncSession, *, user_id: int, word_id: uuid.UUID
) -> int:
    """Failed pronunciation attempts of one word by one learner (recurrence rule)."""
    statement = (
        select(func.count())
        .select_from(WordGameAnswer)
        .join(WordGameSession, WordGameSession.id == WordGameAnswer.session_id)
        .where(
            WordGameSession.user_id == user_id,
            WordGameAnswer.word_id == word_id,
            WordGameAnswer.step == STEP,
            WordGameAnswer.is_correct.is_(False),
        )
    )
    return int((await session.execute(statement)).scalar_one() or 0)


def _check_rt(rt_ms: int | None) -> int | None:
    """Validate ``rt_ms`` with the T4.6 semantics (nullable, 0..``MAX_RT_MS``)."""
    if rt_ms is None:
        return None
    if isinstance(rt_ms, bool) or not isinstance(rt_ms, int):
        raise PronounceStateError(f"rt_ms must be an integer, got {rt_ms!r}")
    if rt_ms < 0 or rt_ms > game.MAX_RT_MS:
        raise PronounceStateError(f"rt_ms must be between 0 and {game.MAX_RT_MS}, got {rt_ms}")
    return rt_ms


# --------------------------------------------------------------------------- #
# Recurrent errors → practice activity (§4.3, existing T3.5 path)
# --------------------------------------------------------------------------- #
def practice_activity_type(result: PronunciationResult) -> str | None:
    """The drill a recurrent error deserves, from the canonical activity map.

    A mapped taxonomy uses its first word-level drill (``minimal_pairs`` for
    ``vowel_collapse``, ``shadowing`` for the prosody/epenthesis/palatalization
    keys); a low-accuracy word with no mapped deviation falls back to
    :data:`DEFAULT_PRACTICE_ACTIVITY` (repeat the word with the native audio).
    """
    for hint in result.hints:
        for activity in hint.activities:
            if activity in PRACTICE_ACTIVITY_TYPES:
                return activity
    if result.hints:
        return None
    return DEFAULT_PRACTICE_ACTIVITY


def _practice_reason(word: Word, result: PronunciationResult, attempts: int) -> str:
    parts = [
        f'A pronúncia de "{word.term}" ficou abaixo do limiar em {attempts} tentativas.'
    ]
    if result.hints:
        tip = result.hints[0].tip_pt.strip()
        if tip:
            parts.append(tip)
    else:
        parts.append("Repita a palavra com o áudio nativo e depois sozinho.")
    return " ".join(parts)


def _activity_payload(
    word: Word, result: PronunciationResult, attempts: int
) -> dict[str, Any]:
    hint = result.hints[0] if result.hints else None
    return {
        "source": "word_game.pronounce",
        "word_id": str(word.id),
        "term": word.term,
        "taxonomy": None if hint is None else hint.taxonomy,
        "expected_ipa": result.expected_ipa,
        "heard_ipa": result.heard_ipa,
        "accuracy_score": result.accuracy_score,
        "attempts": attempts,
    }


async def _pending_activity_for(
    session: AsyncSession, *, user_id: int, word_id: uuid.UUID, activity_type: str
) -> Activity | None:
    """The pending activity already proposed for this word/type (dedupe)."""
    rows = await list_activities(session, user_id, status="pending")
    for row in rows:
        payload = row.payload_json or {}
        if row.type == activity_type and str(payload.get("word_id")) == str(word_id):
            return row
    return None


async def maybe_create_practice_activity(
    session: AsyncSession,
    *,
    user_id: int,
    word: Word,
    result: PronunciationResult,
    attempts: int,
) -> Activity | None:
    """Create (once) the ``minimal_pairs``/``shadowing`` drill of a recurrent error."""
    if result.is_correct or attempts < RECURRENT_ERROR_ATTEMPTS:
        return None
    activity_type = practice_activity_type(result)
    if activity_type is None:
        return None
    existing = await _pending_activity_for(
        session, user_id=user_id, word_id=word.id, activity_type=activity_type
    )
    if existing is not None:
        return existing
    strand = _activity_strand(activity_type)
    label = ACTIVITY_LABELS.get(activity_type, activity_type)
    return await add_activity(
        session,
        user_id=user_id,
        type=activity_type,
        strand=strand,
        title=f"{label}: {word.term}",
        why_pt=_practice_reason(word, result, attempts),
        payload_json=_activity_payload(word, result, attempts),
        error_node_id=None,
        # ``source_session_id`` is a FK to ep.voice_sessions; a game match is not one.
        source_session_id=None,
        estimated_minutes=5,
        status="pending",
    )


def _activity_strand(activity_type: str) -> str:
    """Strand of the activity from ``content/taxonomy/keys.yaml`` (§4.3)."""
    keys = ext_config.taxonomy_keys()
    activities = keys.get("activities")
    node = activities.get(activity_type) if isinstance(activities, Mapping) else None
    strand = node.get("strand") if isinstance(node, Mapping) else None
    if not isinstance(strand, str) or not strand:
        raise PronounceConfigError(
            f"content/taxonomy/keys.yaml has no strand for activity {activity_type!r}"
        )
    return strand


# --------------------------------------------------------------------------- #
# The step
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class PronunciationOutcome:
    """Everything ``POST /word-game/pronounce`` answers (§3.7, T6.5)."""

    answer_id: int
    session_id: uuid.UUID
    word_id: uuid.UUID
    result: PronunciationResult
    rt_ms: int | None
    pronounced_at: datetime
    latency_ms: int
    requests: int
    already_answered: bool = False
    practice_activity: Mapping[str, Any] | None = None
    config: PronounceConfig | None = None

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape (the object key stays server-side)."""
        payload = {
            "answer_id": self.answer_id,
            "session_id": str(self.session_id),
            "word_id": str(self.word_id),
            **self.result.public(),
            "rt_ms": self.rt_ms,
            "pronounced_at": iso_utc(self.pronounced_at),
            "latency_ms": self.latency_ms,
            "requests": self.requests,
            "already_answered": self.already_answered,
            "rating_note": rating_note(self.config or PronounceConfig()),
            "practice_activity": (
                None if self.practice_activity is None else dict(self.practice_activity)
            ),
        }
        return payload


def _activity_public(row: Activity) -> dict[str, Any]:
    return {
        "activity_id": str(row.id),
        "type": row.type,
        "title": row.title,
        "strand": row.strand,
        "why_pt": row.why_pt,
    }


async def _replay(
    answer: WordGameAnswer,
    word: Word,
    *,
    config: PronounceConfig,
    engine: str,
) -> PronunciationOutcome:
    """Rebuild the answer of an already-persisted attempt (idempotent retry)."""
    evidence = dict(answer.capt_json or {})
    audit = answer.options_json if isinstance(answer.options_json, Mapping) else {}
    result = build_result(evidence, word, config=config, engine=engine)
    return PronunciationOutcome(
        answer_id=int(answer.id),
        session_id=answer.session_id,
        word_id=answer.word_id,
        result=result,
        rt_ms=answer.rt_ms,
        pronounced_at=as_utc(answer.answered_at),
        latency_ms=int(audit.get("latency_ms") or 0),
        requests=int(audit.get("requests") or 0),
        already_answered=True,
        config=config,
    )


async def pronounce_word(
    session: AsyncSession,
    *,
    session_row: WordGameSession,
    word: Word,
    audio: bytes,
    rt_ms: int | None = None,
    config: PronounceConfig | None = None,
    engine: PronunciationEngine | None = None,
    store: UtteranceAudioStore | TTSStore | None = None,
    now: datetime | None = None,
) -> PronunciationOutcome:
    """Assess one spoken word, persist the row and return the indicative result.

    Steps, in the order the acceptance criterion asks for:

    1. the flag must be on (:class:`PronunciationDisabled` otherwise);
    2. the match must be open and the word must be part of it
       (:class:`PronounceStateError` otherwise) — the step never opens a round;
    3. the WAV is written through the T4.2 store (content-addressed, so a retried
       upload is answered from the existing row without paying the provider again);
    4. the configured engine assesses it with ``ReferenceText`` = the word;
    5. the row is appended to ``ep.word_game_answers`` (step ``pronounce``) and a
       recurrent error proposes one ``minimal_pairs``/``shadowing`` activity.

    The FSRS grade is deliberately **not** applied: ADR-012 keeps the score
    indicative until the golden set validates the per-word precision.
    """
    active = config or load_config()
    if not active.enabled:
        raise PronunciationDisabled(
            f"the pronunciation step is off: set {CONFIG_PATH}['enabled'] = true to use it"
        )
    if session_row.id is None:  # pragma: no cover - ORM rows always have an id
        raise PronounceStateError("the word game session has no id")
    instant = require_utc(now, field="pronunciation instant") if now is not None else utcnow()
    if session_row.ended_at is not None:
        raise PronounceStateError(f"session {session_row.id} is already closed")
    measured_rt = _check_rt(rt_ms)
    session_id = session_row.id
    selected = engine or engine_for(active)

    # A retry of the same bytes must not pay the provider again: the content key is
    # known before the object is written, so the existing row short-circuits.
    digest = audio_digest(audio) if audio else ""
    if digest:
        existing = await find_answer(
            session,
            session_id=session_id,
            word_id=word.id,
            audio_uri=expected_audio_key(word.user_id, session_id, digest),
        )
        if existing is not None:
            return await _replay(
                existing,
                word,
                config=active,
                engine=str((existing.options_json or {}).get("engine") or selected.name),
            )
    if not await word_was_played(session, session_id=session_id, word_id=word.id):
        raise PronounceStateError(
            f"word {word.id} was not played in session {session_id}; the pronunciation "
            "step comes after the translation step (§4.5)"
        )
    stored = await store_audio(
        audio, user_id=word.user_id, session_id=session_id, store=store
    )
    assessment = await selected.assess(
        audio,
        reference_text=str(word.term),
        language=active.language,
        session=session,
        utterance_id=stored.sha256,
    )
    result = build_result(assessment.evidence, word, config=active, engine=assessment.engine)
    answer = WordGameAnswer(
        session_id=session_id,
        word_id=word.id,
        step=STEP,
        options_json={
            "engine": assessment.engine,
            "audio_sha256": stored.sha256,
            "latency_ms": int(assessment.latency_ms),
            "requests": int(assessment.requests),
        },
        chosen=None,
        is_correct=result.is_correct,
        rt_ms=measured_rt,
        replays=0,
        voice=None,
        audio_s3_uri=stored.uri,
        capt_json=assessment.evidence,
        answered_at=instant,
    )
    session.add(answer)
    await session.flush()
    attempts = await count_failed_attempts(
        session, user_id=word.user_id, word_id=word.id
    )
    activity = await maybe_create_practice_activity(
        session,
        user_id=word.user_id,
        word=word,
        result=result,
        attempts=attempts,
    )
    logger.info(
        "pronunciation of word %s assessed by %s: verdict=%s accuracy=%s indicative=%s",
        word.id,
        assessment.engine,
        result.verdict,
        result.accuracy_score,
        result.indicative,
    )
    return PronunciationOutcome(
        answer_id=int(answer.id),
        session_id=session_id,
        word_id=word.id,
        result=result,
        rt_ms=measured_rt,
        pronounced_at=instant,
        latency_ms=int(assessment.latency_ms),
        requests=int(assessment.requests),
        already_answered=False,
        practice_activity=None if activity is None else _activity_public(activity),
        config=active,
    )


__all__ = [
    "ACTIVITY_LABELS",
    "CONFIG_PATH",
    "DEFAULT_AFFECTS_RATING",
    "DEFAULT_ENABLED",
    "DEFAULT_ENGINE",
    "DEFAULT_MIN_WORD_PRECISION",
    "DEFAULT_PRACTICE_ACTIVITY",
    "ENGINES",
    "ENGINE_CAPT_PRIMARY",
    "MAX_HINTS",
    "MAX_PRONOUNCE_WAV_BYTES",
    "PRACTICE_ACTIVITY_TYPES",
    "RATING_WRITE_ENABLED",
    "RECURRENT_ERROR_ATTEMPTS",
    "STEP",
    "CaptPrimaryEngine",
    "EngineAssessment",
    "PbHint",
    "PronounceAudioError",
    "PronounceConfig",
    "PronounceConfigError",
    "PronounceEngineError",
    "PronounceError",
    "PronounceStateError",
    "PronunciationDisabled",
    "PronunciationEngine",
    "PronunciationOutcome",
    "PronunciationResult",
    "StoredPronunciation",
    "audio_digest",
    "build_result",
    "count_failed_attempts",
    "engine_for",
    "expected_audio_key",
    "find_answer",
    "load_config",
    "maybe_create_practice_activity",
    "practice_activity_type",
    "pronounce_word",
    "rating_note",
    "register_engine",
    "registered_engines",
    "set_capt_client_factory",
    "store_audio",
    "unregister_engine",
    "word_accuracy",
    "word_was_played",
]
