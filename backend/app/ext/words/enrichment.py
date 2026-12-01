"""Word-enrichment worker (ROADMAP §4.5, Appendix A.8, T3.6).

Consumes ``word.created`` and turns a bare term into a playable word: part of
speech, IPA, Brazilian Portuguese translations, homophones, an example pair and
the false-friend warning. The canonical prompt is ``content/prompts/
word_enrichment.txt`` (Appendix A.8 of the ROADMAP, generated from it); the
answer is a JSON object validated against
``content/schemas/word_enrichment.json``.

Rules that the worker — not the model — enforces:

* **The dictionary decides the pronunciation.** When the term is in the CMUdict
  subset, the stored IPA is a CMUdict variant; the model may pick *which* variant
  (``live`` the verb is /lɪv/, not /laɪv/) but cannot invent one. Without a
  CMUdict entry the model's IPA is kept and marked ``ipa_source="model"``.
* **Never invent a word.** A misspelling or a non-English term ends in
  ``needs_review``; the model's ``suggestion`` is only kept when the lexicon
  actually knows that word. The stored ``term`` is never rewritten.
* **Status machine.** ``enriching → ready | needs_review | error`` (the
  transitions are validated by :mod:`app.ext.words.bank`); a re-delivery for an
  already ``ready`` word is a no-op, which keeps the consumer idempotent.
* ``word.enriched`` is published only when the word becomes ``ready``, because
  that is the event the distractor worker consumes (``events.yaml``).

Cost and latency go to ``ep.provider_usage`` through
``app.ext.telemetry.usage.usage_from_completion`` (T2.3); ``meta`` carries metrics
only (never the term itself, only its hash).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Final

import jsonschema
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.db.models import Word
from app.ext.db.session import session_scope
from app.ext.events import Envelope
from app.ext.telemetry.usage import usage_from_completion
from app.ext.words import bank, lexicon

logger = logging.getLogger("app.ext.words.enrichment")

#: Provider profile of ``config/providers.yaml`` used by prompt A.8 (§3.6).
ENRICHMENT_PROFILE: Final = "diagnostic_frontier"

#: Canonical prompt (Appendix A.8) and answer contract of this worker.
PROMPT_NAME: Final = "word_enrichment.txt"
SCHEMA_PATH: Final = "content/schemas/word_enrichment.json"
SCHEMA_NAME: Final = "word_enrichment"

#: Schema version echoed to the model, so a future contract change is visible.
SCHEMA_VERSION: Final = "word_enrichment@1"

#: Statuses from which a word can be enriched again.
ENRICHABLE_STATUSES: Final[frozenset[str]] = frozenset(
    {bank.STATUS_ENRICHING, bank.STATUS_ERROR, bank.STATUS_NEEDS_REVIEW}
)


class EnrichmentError(RuntimeError):
    """The model answer cannot be turned into a valid ``ep.words`` row."""


@dataclass(frozen=True, slots=True)
class EnrichmentOutcome:
    """What happened to one word (the API and the tests read this)."""

    word_id: uuid.UUID
    status: str
    ipa: str | None = None
    ipa_source: str = "none"
    suggestion: str | None = None
    reason: str | None = None
    published: bool = False
    usage_record_ids: tuple[int, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly shape for the API and the logs."""
        return {
            "word_id": str(self.word_id),
            "status": self.status,
            "ipa": self.ipa,
            "ipa_source": self.ipa_source,
            "suggestion": self.suggestion,
            "reason": self.reason,
            "published": self.published,
            "usage_record_ids": list(self.usage_record_ids),
        }


@lru_cache(maxsize=1)
def load_schema() -> dict[str, Any]:
    """The A.8 answer schema (``content/schemas/word_enrichment.json``)."""
    path = ext_config.repo_root() / SCHEMA_PATH
    if not path.is_file():
        raise EnrichmentError(f"missing schema {SCHEMA_PATH} at {path}")
    schema: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return schema


def lexicon_context(term: str) -> dict[str, Any]:
    """The lexical ground truth handed to the model (A.8 input: "lexicon data")."""
    current = lexicon.get_lexicon()
    normalised = lexicon.normalise_term(term)
    return {
        "source": current.ipa_source(normalised),
        "ipa_variants": list(current.pronunciations_for(normalised)),
        "frequency_band": current.frequency_band(normalised),
        "homophones": list(current.homophones(normalised)),
    }


def build_messages(
    word: Word, *, note: str | None = None, translation: str | None = None
) -> list[Any]:
    """System prompt A.8 plus one user message with the term and lexicon data."""
    from llm_router import Message

    system = ext_config.read_prompt(PROMPT_NAME).strip()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "term": word.term,
        "term_norm": word.term_norm,
        "learner_note": note,
        "learner_translation": word.translation_main or translation,
        "lexicon": lexicon_context(word.term),
    }
    return [
        Message(role="system", content=system),
        Message(role="user", content=json.dumps(payload, ensure_ascii=False, sort_keys=True)),
    ]


def validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a model answer against the A.8 schema (defensive, not decorative).

    The router already enforces the schema for real providers; doing it again
    here means a fixture, a cached answer or a future adapter cannot smuggle an
    invalid row into ``ep.words``.
    """
    try:
        jsonschema.validate(instance=payload, schema=load_schema())
    except jsonschema.ValidationError as error:
        location = ".".join(str(part) for part in error.absolute_path) or "<root>"
        raise EnrichmentError(
            f"model answer does not match {SCHEMA_PATH} at {location}: {error.message}"
        ) from error
    return payload


def confirm_suggestion(suggestion: str | None) -> str | None:
    """Keep a suggested spelling only when the lexicon knows that word.

    This is the "never invent a word" guard: a correction the local lexicon cannot
    confirm is dropped instead of being shown to the learner as if it were real.
    """
    if not suggestion:
        return None
    candidate = lexicon.normalise_term(suggestion)
    if not candidate or not lexicon.known(candidate):
        return None
    return candidate


def _clean_english(values: list[str], *, exclude: str) -> list[str]:
    """Lowercase English headwords, deduplicated, without the target itself."""
    cleaned: list[str] = []
    for value in values:
        text = lexicon.normalise_term(value)
        if text and text != exclude and text not in cleaned:
            cleaned.append(text)
    return cleaned


def _clean_translations(values: list[str], *, exclude: list[str]) -> list[str]:
    """Keep Brazilian Portuguese translations as written, minus the known-correct ones."""
    blocked = {_translation_key(value) for value in exclude if value}
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        key = _translation_key(text)
        if not text or not key or key in blocked or key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
    return cleaned


def _translation_key(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def merge_ipa(word: Word, payload: dict[str, Any]) -> tuple[str | None, str]:
    """Pick the pronunciation to store and say where it came from (A.8 + CMUdict).

    Precedence: a model IPA that the CMUdict subset supports (sense-aware choice
    among variants) → the CMUdict default → the model IPA for words the
    dictionary does not carry → nothing.
    """
    current = lexicon.get_lexicon()
    variants = current.pronunciations_for(word.term)
    model_ipa = payload.get("ipa")
    if variants:
        if model_ipa and current.spoken_as(word.term, model_ipa):
            return model_ipa, "cmudict"
        return variants[0], "cmudict"
    if model_ipa:
        return model_ipa, "model"
    return None, "none"


def apply_enrichment(word: Word, payload: dict[str, Any]) -> dict[str, Any]:
    """Copy a validated A.8 answer onto the row and return what changed."""
    ipa, ipa_source = merge_ipa(word, payload)
    term_norm = str(payload["term_norm"]).strip().lower()
    homophones = _clean_english(
        [*payload.get("homophones", []), *lexicon.homophones(word.term)], exclude=word.term_norm
    )
    word.pos = payload.get("part_of_speech") or word.pos
    word.ipa = ipa
    word.translation_main = payload.get("translation_main") or word.translation_main
    correct = [word.translation_main or ""]
    accepted = _clean_translations(payload.get("translations_accepted", []), exclude=correct)
    word.translations_accepted = accepted
    word.homophones = homophones
    word.example_en = payload.get("example_en") or word.example_en
    word.example_pt = payload.get("example_pt") or word.example_pt
    word.false_friend_note = payload.get("false_friend_note") or word.false_friend_note
    return {
        "ipa": ipa,
        "ipa_source": ipa_source,
        "term_norm": term_norm,
        "homophones": homophones,
        "translations_accepted": accepted,
    }


async def _record_usage(result: Any, word: Word, session: AsyncSession) -> tuple[int, ...]:
    """Store the tokens/cost of the A.8 call (metrics only: no learner content)."""
    digest = hashlib.sha256(word.term_norm.encode("utf-8")).hexdigest()[:16]
    try:
        record_ids = await usage_from_completion(
            result.usage,
            profile=ENRICHMENT_PROFILE,
            meta={
                "stage": "word_enrichment",
                "word_id": str(word.id),
                "term_sha256": digest,
                "schema": SCHEMA_VERSION,
            },
            session=session,
        )
    except Exception:  # noqa: BLE001 - telemetry must never lose an enrichment
        logger.warning("could not record the enrichment usage of word %s", word.id, exc_info=True)
        return ()
    return tuple(record_ids)


async def enrich_word(
    session: AsyncSession,
    word_id: uuid.UUID | str,
    *,
    router: Any | None = None,
    note: str | None = None,
    force: bool = False,
) -> EnrichmentOutcome:
    """Enrich one word with the A.8 prompt (the core of the worker).

    ``router`` defaults to :func:`llm_router.get_router`; tests inject
    ``FakeRouter``. ``force`` re-enriches a word that is already ``ready``.
    """
    word = await bank.require_word(session, word_id)
    if word.status == bank.STATUS_READY and not force:
        logger.info("word %s is already ready; nothing to enrich", word.id)
        return EnrichmentOutcome(
            word_id=word.id,
            status=word.status,
            ipa=word.ipa,
            ipa_source=lexicon.get_lexicon().ipa_source(word.term),
        )
    if word.status not in ENRICHABLE_STATUSES and not force:
        raise bank.InvalidTransitionError(
            f"word {word.id} is {word.status!r}; only {sorted(ENRICHABLE_STATUSES)} can be enriched"
        )

    if router is None:
        from llm_router import get_router

        router = get_router()

    messages = build_messages(word, note=note)
    try:
        result = await router.structured(
            ENRICHMENT_PROFILE,
            messages,
            load_schema(),
            schema_name=SCHEMA_NAME,
        )
    except Exception as error:  # noqa: BLE001 - any provider failure is an `error` row
        logger.error("enrichment failed for word %s: %s", word.id, error, exc_info=True)
        word.status = bank.check_transition(word.status, bank.STATUS_ERROR)
        await session.flush()
        return EnrichmentOutcome(
            word_id=word.id, status=word.status, reason=f"{type(error).__name__}: {error}"
        )

    usage_record_ids = await _record_usage(result, word, session)
    try:
        payload = validate_payload(dict(result.data))
    except EnrichmentError as error:
        # A model (or a cached answer) that breaks the contract is an `error` row,
        # not a retry storm: the learner can re-run the enrichment from the UI.
        logger.error("invalid A.8 answer for word %s: %s", word.id, error)
        word.status = bank.check_transition(word.status, bank.STATUS_ERROR)
        await session.flush()
        return EnrichmentOutcome(
            word_id=word.id,
            status=word.status,
            reason=str(error),
            usage_record_ids=usage_record_ids,
        )
    return await _apply_and_publish(session, word, payload, usage_record_ids)


async def _apply_and_publish(
    session: AsyncSession,
    word: Word,
    payload: dict[str, Any],
    usage_record_ids: tuple[int, ...],
) -> EnrichmentOutcome:
    """Apply a validated answer, move the status and publish ``word.enriched``."""
    model_term = str(payload["term_norm"]).strip().lower()
    suggestion = confirm_suggestion(payload.get("suggestion"))
    needs_review_reason: str | None = None

    if payload["status"] == "ready" and model_term != word.term_norm:
        needs_review_reason = (
            f"the model reads {model_term!r} where the bank has {word.term_norm!r}; "
            "confirm the spelling"
        )
        suggestion = suggestion or (model_term if lexicon.known(model_term) else None)

    if payload["status"] == "needs_review" or needs_review_reason:
        word.status = bank.check_transition(word.status, bank.STATUS_NEEDS_REVIEW)
        reason = needs_review_reason or str(payload.get("reason") or "the model asked for review")
        await session.flush()
        logger.info("word %s needs review: %s", word.id, reason)
        return EnrichmentOutcome(
            word_id=word.id,
            status=word.status,
            ipa=word.ipa,
            suggestion=suggestion,
            reason=reason,
            usage_record_ids=usage_record_ids,
        )

    changed = apply_enrichment(word, payload)
    word.status = bank.check_transition(word.status, bank.STATUS_READY)
    await session.flush()
    await bank.publish_word_enriched(word)
    logger.info("word %s enriched (ipa_source=%s)", word.id, changed["ipa_source"])
    return EnrichmentOutcome(
        word_id=word.id,
        status=word.status,
        ipa=changed["ipa"],
        ipa_source=changed["ipa_source"],
        published=True,
        usage_record_ids=usage_record_ids,
    )


async def handle_word_created(envelope: Envelope) -> None:
    """Worker handler for ``word.created`` (``app.ext.workers`` group ``word_enrichment``)."""
    word_id = envelope.payload.get("word_id")
    if not word_id:
        logger.error("word.created without word_id: %s", envelope.payload)
        return
    try:
        async with session_scope() as session:
            await enrich_word(session, word_id)
    except bank.WordNotFoundError:
        logger.error("word.created for unknown word %s (skipping)", word_id)


__all__ = [
    "ENRICHABLE_STATUSES",
    "ENRICHMENT_PROFILE",
    "EnrichmentError",
    "EnrichmentOutcome",
    "PROMPT_NAME",
    "SCHEMA_PATH",
    "apply_enrichment",
    "build_messages",
    "confirm_suggestion",
    "enrich_word",
    "handle_word_created",
    "lexicon_context",
    "load_schema",
    "merge_ipa",
    "validate_payload",
]
