"""``/api/ext/drills`` — shadowing and HVPT minimal-pair drills (ROADMAP T6.4).

The two exercises of §7 T6.4, wired to the services that already exist:

* **shadowing** (``content/protocols/shadowing.yaml``) — a 60–90 s excerpt read by
  the T3.4 TTS cache in the three guided speeds, sentence captions for the
  screen, a 5–8 repetition ceiling enforced by the client, and the *last* take
  recorded and compared with the T5.1 CAPT path (ProsodyScore plus the word-level
  contour of the same pass);
* **minimal pairs** (``content/drills/minimal_pairs_pb.yaml``) — ABX perception
  over the ≥ 4 voices of the T3.4 ``tts_hvpt`` path, then production graded by
  the same synchronous CAPT re-evaluation as the take browser (T5.1
  ``sync_takes.evaluate_take``). Pairs are ordered by the weakest
  ``ep.error_nodes`` first.

Two invariants of the task are visible in the contract, not only in this
docstring:

* **drill results never count on the global error scoreboard** — no route here
  writes ``ep.error_nodes``, ``ep.activities``, ``ep.spoken_cards`` or an FSRS
  log, and every result carries ``counts_in_scoreboard: false`` so the property is
  asserted end to end;
* **no client-provided text is trusted blindly** — an imported excerpt is checked
  against the 60–90 s window of ``flags.yaml`` before any TTS is paid.

The optional offline mode (flag ``capt_local``) is reported by the menu but this
router keeps evaluating with the Azure CAPT of T5.1: ``services/capt-local`` is a
separate process (see its README-free ROADMAP note) and the backend seam it needs
is a deployment decision, not a contract change. That limitation is explicit in
the ``capt_local.note_pt`` field instead of being hidden.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.capt.azure import (
    AzureSpeechClient,
    CaptAudioError,
    CaptAuthError,
    CaptBudgetError,
    CaptConfigurationError,
    CaptError,
    CaptNoSpeechError,
    CaptProviderError,
    CaptRateLimitError,
    CaptTimeoutError,
    build_client,
)
from app.ext.capt.sync_takes import MODE_SCRIPTED, evaluate_take
from app.ext.core import config as ext_config
from app.ext.db.models import ErrorNode
from app.ext.db.repo import list_error_nodes
from app.ext.db.session import session_scope
from app.ext.tts.cache import TTSStore, build_store, take_key
from app.ext.tts.providers import TTSError
from app.ext.tts.service import TTSService, get_service, set_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:drills"])

#: ``422`` — the constant was renamed in current Starlette; the literal is what
#: ``backend/constraints.txt`` pins (same seam as ``api/reviews.py``).
HTTP_422_UNPROCESSABLE: Final = int(getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422))

#: Canonical content this router only *reads* (ROADMAP T0.4; never edited here).
SHADOWING_PROTOCOL_PATH: Final = "content/protocols/shadowing.yaml"
MINIMAL_PAIRS_PATH: Final = "content/drills/minimal_pairs_pb.yaml"

#: Activity ids of ``content/taxonomy/keys.yaml`` and ``activities.type`` (§4.3).
SHADOWING_ACTIVITY: Final = "shadowing"
MINIMAL_PAIRS_ACTIVITY: Final = "minimal_pairs"

#: Documented reading rate used only to sanity-check the excerpts (the MP3 does
#: not carry a duration the backend could read without decoding it). 150 wpm is
#: a slow, clear TTS reference — the same order of magnitude the protocol's
#: 60–90 s window implies for a paragraph.
WORDS_PER_MINUTE: Final = 150.0

#: One imported/shadowed passage is a paragraph, not a file (bounded body).
MIN_EXCERPT_CHARS: Final = 120
MAX_EXCERPT_CHARS: Final = 6_000

#: Upper bound of one drill recording: 90 s of PCM16/16 kHz/mono is ~2.9 MB;
#: 20 MB leaves room for a browser that records at 48 kHz before the resample.
MAX_AUDIO_BYTES: Final = 20 * 1024 * 1024

#: Default page of pairs: 8 items = at least four perception pairs (the ABX
#: acceptance criterion) plus the production-only trap forms of each family.
DEFAULT_PAIR_LIMIT: Final = 8
MAX_PAIR_LIMIT: Final = 12

#: Schedule-independent note that travels with every result of this module.
SCOREBOARD_NOTE_PT: Final = (
    "Resultado de drill: não entra no placar global de erros, não altera o FSRS "
    "e não vira card. Serve para a sessão de hoje."
)

#: Feedback of the shadowing protocol can never be an isolated-phoneme guess.
SHADOWING_NOTE_PT: Final = (
    "A comparação é de prosódia (ritmo, acento, pausas), não de fonema isolado. "
    "O áudio de referência é sintetizado; o contorno mostra onde o seu take "
    "divergiu em tempo e acento."
)

#: Production of an isolated word is the least reliable CAPT case (K1).
PRODUCTION_NOTE_PT: Final = (
    "Nota indicativa do CAPT: palavra isolada é o caso menos confiável de "
    "avaliação e não altera o agendamento do FSRS."
)

#: ``capt_local`` service discovery: same explicit-env convention as the T3.4
#: ``EP_TTS_STORE`` seam (settings.py is a shared file owned by other tasks).
CAPT_LOCAL_URL_ENV: Final = "EP_CAPT_LOCAL_URL"

#: Two original 60–90 s passages. The canonical YAML protocol does not ship a
#: transcript (it describes the exercise), so these are the built-in TTS
#: excerpts; users may import their own text through the same validation. A
#: proposal to move them into ``content/`` is in ``.work/roadmap/T6.4.md``.
SHADOWING_EXCERPTS: Final[tuple[dict[str, str], ...]] = (
    {
        "id": "excerpt_standup",
        "title_pt": "Standup de segunda",
        "text": (
            "Let's start with the numbers from last week. We shipped the billing fix "
            "on Thursday, and the error rate dropped to almost zero. The remaining "
            "issue is the export queue: it backs up when a customer asks for a full "
            "year of data. I don't think we need a rewrite. We need to batch the "
            "queries and put a cap on how much we generate at once. On the client "
            "side, two accounts reported that the invoice page is slow, but only on "
            "mobile. Support already has the details, and we're treating it as one "
            "bug, not two. Before we close, I want to be clear about the deadline. "
            "Friday is still realistic for the queue fix, but not for the rewrite. "
            "If anything slips, I'll say so on Wednesday instead of waiting for the "
            "retro. If the export queue slips, the billing work still ships, so the "
            "trade is clear. I will post the updated numbers after lunch, and we can "
            "decide on the rewrite next week. Does anyone see a problem with that plan?"
        ),
    },
    {
        "id": "excerpt_deadline",
        "title_pt": "Negociação de prazo",
        "text": (
            "I understand the deadline matters, and I'm not going to promise something "
            "we can't deliver. Here is what we can do. We can give you the first "
            "version on the twenty-eighth, with the three screens you use every day. "
            "The reporting section is more complicated, because the data has to be "
            "reconciled overnight. If we rush it, you'll get numbers you can't trust, "
            "and that is worse than a delay. What I suggest is a short call on "
            "Thursday so we can agree on the order. You tell us which screen matters "
            "most, and we'll move the scope around it. If the answer is all of them, "
            "then we need to talk about the team, not the date. I'll send the updated "
            "plan today, and I'll flag every assumption we are making. If not, send me "
            "the two screens you cannot live without, and I will come back with a "
            "smaller version that still protects the reporting numbers. We can even "
            "keep the original date for the first release. Does that work for you?"
        ),
    },
)

# --------------------------------------------------------------------------- #
# Injected seams (TTS service, CAPT client, object store)
# --------------------------------------------------------------------------- #
_audio_store: TTSStore | None = None
_capt_client: AzureSpeechClient | None = None


def get_audio_store() -> TTSStore:
    """Process-wide object store for the recorded last takes."""
    global _audio_store
    if _audio_store is None:
        _audio_store = build_store()
    return _audio_store


def set_audio_store(store: TTSStore | None) -> None:
    """Install an object store (tests, or a worker with an injected one)."""
    global _audio_store
    _audio_store = store


def get_capt_client() -> AzureSpeechClient:
    """The configured synchronous CAPT client (built once; raises if unconfigured)."""
    global _capt_client
    if _capt_client is None:
        _capt_client = build_client()
    return _capt_client


def set_capt_client(client: AzureSpeechClient | None) -> None:
    """Install a CAPT client (tests never reach Azure)."""
    global _capt_client
    _capt_client = client


def get_tts_service() -> TTSService:
    """The T3.4 service (reference and ``tts_hvpt`` clip generation)."""
    return get_service()


def set_tts_service(service: TTSService | None) -> None:
    """Install a TTS service (tests use the in-memory one)."""
    set_service(service)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class InvalidExcerpt(ValueError):
    """An imported passage is empty, too short/long or outside the 60–90 s window."""


class ContentError(RuntimeError):
    """A canonical content file is missing a field this router needs."""


# --------------------------------------------------------------------------- #
# Shadowing content
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Excerpt:
    """One shadowing passage: the text the learner shadows and its captions."""

    id: str
    title_pt: str
    text: str
    sentences: tuple[str, ...]
    estimated_seconds: float
    source: Literal["built_in", "imported"]


def count_words(text: str) -> int:
    """Words of a passage (letters/apostrophes/hyphens — the spoken tokens)."""
    return len(re.findall(r"[A-Za-z][A-Za-z'\-]*", text))


def estimate_seconds(text: str) -> float:
    """Estimated native-speed duration of ``text`` at :data:`WORDS_PER_MINUTE`."""
    words = count_words(text)
    return round(words / WORDS_PER_MINUTE * 60.0, 1) if words else 0.0


def split_sentences(text: str) -> tuple[str, ...]:
    """Sentence-level caption cues (paragraph safe; keeps the punctuation)."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return tuple(part.strip() for part in parts if part.strip())


def shadowing_protocol() -> dict[str, Any]:
    """The canonical protocol document (read-only; T0.4 owns it)."""
    return ext_config.read_yaml(SHADOWING_PROTOCOL_PATH)


def shadowing_window() -> tuple[int, int]:
    """``passage.seconds_min``..``passage.seconds_max`` of the protocol."""
    passage = shadowing_protocol().get("passage") or {}
    return int(passage.get("seconds_min") or 60), int(passage.get("seconds_max") or 90)


def repetition_bounds() -> tuple[int, int]:
    """``repetitions.min``..``repetitions.max`` of the protocol (5–8 by design)."""
    repetitions = shadowing_protocol().get("repetitions") or {}
    return int(repetitions.get("min") or 5), int(repetitions.get("max") or 8)


def session_bounds() -> tuple[int, int]:
    """``session.minutes_min``..``session.minutes_max`` of the protocol (10–15)."""
    session = shadowing_protocol().get("session") or {}
    return int(session.get("minutes_min") or 10), int(session.get("minutes_max") or 15)


def recording_bounds() -> tuple[bool, int]:
    """``recording.record_last_take`` and ``recording.takes_kept`` of the protocol."""
    recording = shadowing_protocol().get("recording") or {}
    return bool(recording.get("record_last_take", True)), int(recording.get("takes_kept") or 1)


def feedback_focus() -> tuple[str, ...]:
    """The protocol's ``feedback.focus`` list (rhythm, word stress, …)."""
    feedback = shadowing_protocol().get("feedback") or {}
    return tuple(str(item) for item in (feedback.get("focus") or ()))


def feedback_avoid() -> tuple[str, ...]:
    """The protocol's ``feedback.avoid`` list (never an isolated-phoneme guess)."""
    feedback = shadowing_protocol().get("feedback") or {}
    return tuple(str(item) for item in (feedback.get("avoid") or ()))


def build_excerpt(
    *,
    excerpt_id: str,
    title_pt: str,
    text: str,
    source: Literal["built_in", "imported"],
) -> Excerpt:
    """Validate the 60–90 s window and freeze one passage into an :class:`Excerpt`."""
    cleaned = " ".join(text.split())
    if len(cleaned) < MIN_EXCERPT_CHARS:
        raise InvalidExcerpt(
            f"o trecho tem {len(cleaned)} caracteres; o mínimo é {MIN_EXCERPT_CHARS} "
            "(cerca de 60 segundos de fala)"
        )
    if len(cleaned) > MAX_EXCERPT_CHARS:
        raise InvalidExcerpt(
            f"o trecho tem {len(cleaned)} caracteres; o máximo é {MAX_EXCERPT_CHARS} "
            "(cerca de 90 segundos de fala)"
        )
    seconds = estimate_seconds(cleaned)
    low, high = shadowing_window()
    if not low <= seconds <= high:
        raise InvalidExcerpt(
            f"o trecho é estimado em {seconds:.1f} s pela taxa de {WORDS_PER_MINUTE:.0f} "
            f"palavras/min; o protocolo pede {low}–{high} s"
        )
    sentences = split_sentences(cleaned)
    if not sentences:
        raise InvalidExcerpt("o trecho não tem frases para legendar")
    return Excerpt(
        id=excerpt_id,
        title_pt=title_pt,
        text=cleaned,
        sentences=sentences,
        estimated_seconds=seconds,
        source=source,
    )


def all_excerpts() -> tuple[Excerpt, ...]:
    """The built-in passages, already validated against the protocol window."""
    return tuple(
        build_excerpt(
            excerpt_id=raw["id"],
            title_pt=raw["title_pt"],
            text=raw["text"],
            source="built_in",
        )
        for raw in SHADOWING_EXCERPTS
    )


def excerpt_by_id(excerpt_id: str) -> Excerpt:
    """One built-in passage by id, or :class:`InvalidExcerpt` (422, never 404)."""
    for excerpt in all_excerpts():
        if excerpt.id == excerpt_id:
            return excerpt
    raise InvalidExcerpt(f"trecho embutido desconhecido: {excerpt_id!r}")


def imported_excerpt(text: str) -> Excerpt:
    """An imported transcript, validated and keyed by its content hash."""
    digest = hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:12]
    return build_excerpt(
        excerpt_id=f"imported_{digest}",
        title_pt="Trecho importado",
        text=text,
        source="imported",
    )


def resolve_excerpt(*, excerpt_id: str | None, text: str | None) -> Excerpt:
    """The passage of a request: a built-in id, or imported text (one of them)."""
    if excerpt_id:
        return excerpt_by_id(excerpt_id)
    if text is None or not text.strip():
        raise InvalidExcerpt("envie excerpt_id (trecho embutido) ou text (trecho importado)")
    return imported_excerpt(text)


def shadowing_segment(excerpt: Excerpt) -> str:
    """``{card}`` of the §3.9 ``takes/`` layout for a drill take."""
    digest = hashlib.sha256(excerpt.text.encode("utf-8")).hexdigest()[:16]
    return f"drill-shadowing-{digest}"


def shadowing_take_segment(excerpt: Excerpt, user_id: int) -> str:
    """``{card}`` of a drill take, scoped to the learner who recorded it (T9.2).

    The T9.2 "apagar meus áudios" call erases the raw recordings of one learner;
    a take key without the owner would be unattributable, so the drill take
    carries ``-u<user_id>`` while the reference audio of the excerpt keeps the
    original content-addressed segment (it is paid TTS, not a recording).
    """
    return f"{shadowing_segment(excerpt)}-u{int(user_id)}"


# --------------------------------------------------------------------------- #
# Minimal-pair content
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ContentPair:
    """One canonical pair of ``content/drills/minimal_pairs_pb.yaml``."""

    id: str
    category_id: str
    category_label: str
    taxonomy: str
    kind: str
    a_word: str
    a_ipa: str
    a_gloss: str
    b_word: str
    b_ipa: str
    b_gloss: str
    trap_pt: str
    sentence: str

    @property
    def perception(self) -> bool:
        """Only a real word pair can be presented as ABX (trap forms cannot)."""
        return self.kind == "vowel_contrast"


@dataclass(frozen=True, slots=True)
class PairCategory:
    """One family of the canonical minimal-pair drill."""

    id: str
    label: str
    taxonomy: str
    pair_count: int


def _text(node: Mapping[str, Any], key: str, context: str) -> str:
    value = node.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ContentError(f"{context} has no {key!r}")
    return value.strip()


def minimal_pairs_document() -> dict[str, Any]:
    """The canonical pairs document (read-only; T0.4 owns it)."""
    return ext_config.read_yaml(MINIMAL_PAIRS_PATH)


def content_pairs() -> tuple[ContentPair, ...]:
    """Every canonical pair, flattened in content order."""
    document = minimal_pairs_document()
    pairs: list[ContentPair] = []
    for category in document.get("categories") or ():
        if not isinstance(category, Mapping):
            raise ContentError("minimal_pairs_pb.yaml: a category is not a mapping")
        category_id = _text(category, "id", "category")
        label = _text(category, "label", f"category {category_id}")
        taxonomy = _text(category, "taxonomy", f"category {category_id}")
        for raw in category.get("pairs") or ():
            if not isinstance(raw, Mapping):
                raise ContentError(f"minimal_pairs_pb.yaml: a pair of {category_id} is not a mapping")
            a = raw.get("a") or {}
            b = raw.get("b") or {}
            context = f"pair {raw.get('id')!r}"
            pairs.append(
                ContentPair(
                    id=_text(raw, "id", context),
                    category_id=category_id,
                    category_label=label,
                    taxonomy=taxonomy,
                    kind=_text(raw, "kind", context),
                    a_word=_text(a, "word", f"{context} a"),
                    a_ipa=_text(a, "ipa", f"{context} a"),
                    a_gloss=str(a.get("gloss_pt") or ""),
                    b_word=_text(b, "word", f"{context} b"),
                    b_ipa=_text(b, "ipa", f"{context} b"),
                    b_gloss=str(b.get("gloss_pt") or ""),
                    trap_pt=str(raw.get("trap_pt") or ""),
                    sentence=str(raw.get("sentence") or ""),
                )
            )
    if not pairs:
        raise ContentError(f"{MINIMAL_PAIRS_PATH} has no pairs")
    return tuple(pairs)


def pair_categories() -> tuple[PairCategory, ...]:
    """The five families of the canonical drill, with their pair counts."""
    counts: dict[str, int] = {}
    for pair in content_pairs():
        counts[pair.category_id] = counts.get(pair.category_id, 0) + 1
    categories: list[PairCategory] = []
    seen: set[str] = set()
    for pair in content_pairs():
        if pair.category_id in seen:
            continue
        seen.add(pair.category_id)
        categories.append(
            PairCategory(
                id=pair.category_id,
                label=pair.category_label,
                taxonomy=pair.taxonomy,
                pair_count=counts.get(pair.category_id, 0),
            )
        )
    return tuple(categories)


def pair_by_id(pair_id: str) -> ContentPair | None:
    """One canonical pair by id (``None`` → 404)."""
    for pair in content_pairs():
        if pair.id == pair_id:
            return pair
    return None


@dataclass(frozen=True, slots=True)
class CategoryPriority:
    """One family and the learner's mean mastery of its taxonomy (weakest first)."""

    category: PairCategory
    mastery: float | None


def rank_categories(nodes: Iterable[ErrorNode]) -> list[CategoryPriority]:
    """Order the five families by the weakest ``ep.error_nodes`` taxonomy.

    The mean ``ewma_mastery`` of the learner's nodes of the category's taxonomy
    decides the priority (0 = weak, 1 = mastered). Families with no node are
    *unmeasured*, not weak: they keep their canonical order after the measured
    ones, so the drill never invents a weakness the learner does not have.
    """
    by_taxonomy: dict[str, list[float]] = {}
    for node in nodes:
        try:
            mastery = float(node.ewma_mastery)
        except (TypeError, ValueError):
            continue
        by_taxonomy.setdefault(str(node.taxonomy), []).append(mastery)
    means = {
        taxonomy: sum(values) / len(values)
        for taxonomy, values in by_taxonomy.items()
        if values
    }
    measured = [category for category in pair_categories() if category.taxonomy in means]
    measured.sort(key=lambda category: means[category.taxonomy])
    unmeasured = [
        category for category in pair_categories() if category.taxonomy not in means
    ]
    return [
        CategoryPriority(
            category=category,
            mastery=None if category.taxonomy not in means else round(means[category.taxonomy], 3),
        )
        for category in (*measured, *unmeasured)
    ]


def select_pairs(
    priorities: Sequence[CategoryPriority], *, limit: int
) -> list[ContentPair]:
    """Round-robin the prioritized families; perception pairs lead the page.

    The round robin guarantees the ABX block has at least four *perception* pairs
    on the default page even when the weakest family only holds production-only
    trap forms; the final partition only reorders, it never drops a pair.
    """
    buckets: dict[str, list[ContentPair]] = {}
    for pair in content_pairs():
        buckets.setdefault(pair.category_id, []).append(pair)
    cursors: dict[str, int] = {}
    selected: list[ContentPair] = []
    ordered = [priority.category.id for priority in priorities]
    while len(selected) < limit:
        progressed = False
        for category_id in ordered:
            bucket = buckets.get(category_id) or []
            cursor = cursors.get(category_id, 0)
            if cursor >= len(bucket):
                continue
            selected.append(bucket[cursor])
            cursors[category_id] = cursor + 1
            progressed = True
            if len(selected) >= limit:
                break
        if not progressed:
            break
    perception = [pair for pair in selected if pair.perception]
    production_only = [pair for pair in selected if not pair.perception]
    return [*perception, *production_only]


# --------------------------------------------------------------------------- #
# HVPT audio helpers
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Clip:
    """One synthesized word: the voice/accent identity and its signed URL."""

    voice: str
    accent: str
    speed: float
    url: str


async def word_clips(service: TTSService, word: str) -> tuple[list[Clip], str | None]:
    """The ≥ 4-voice HVPT clips of one word, or ``([], reason)`` when TTS fails."""
    try:
        entries = await service.generate_hvpt_audio(word)
    except TTSError as error:
        logger.warning("drill TTS failed for %r: %s", word, error)
        return [], str(error)
    clips: list[Clip] = []
    for entry in entries:
        url = entry.get("url")
        if not isinstance(url, str) or not url:
            continue
        clips.append(
            Clip(
                voice=str(entry.get("voice") or ""),
                accent=str(entry.get("accent") or ""),
                speed=float(entry.get("speed") or 1.0),
                url=url,
            )
        )
    return clips, None


def hvpt_min_voices() -> int:
    """``word_game.hvpt_min_voices`` of ``flags.yaml`` (the ABX minimum)."""
    word_game = ext_config.flags().get("word_game") or {}
    try:
        return max(1, int(word_game.get("hvpt_min_voices") or 4))
    except (TypeError, ValueError):
        return 4


def capt_local_info() -> CaptLocalInfo:
    """The optional offline CAPT flag and whether a service URL is configured."""
    enabled = bool(ext_config.profile_flags().get("capt_local"))
    service_url = (os.environ.get(CAPT_LOCAL_URL_ENV) or "").strip() or None
    if not enabled:
        note = (
            "CAPT local desligado no perfil ativo (flags.yaml profiles.*.capt_local). "
            "As notas de produção vêm do CAPT Azure da T5.1."
        )
    elif service_url is None:
        note = (
            "Flag capt_local ligada, mas nenhum serviço configurado em "
            f"{CAPT_LOCAL_URL_ENV}. O modo offline é um processo separado "
            "(services/capt-local) e não está conectado a este backend."
        )
    else:
        note = (
            f"Serviço capt-local configurado em {service_url}. Este router ainda "
            "avalia pelo CAPT Azure da T5.1; a troca de motor é decisão de deploy."
        )
    return CaptLocalInfo(
        enabled=enabled,
        configured=service_url is not None,
        service_url=service_url,
        note_pt=note,
    )


# --------------------------------------------------------------------------- #
# CAPT helpers (the T5.1 synchronous path)
# --------------------------------------------------------------------------- #
def heard_ipa(evidence: Mapping[str, Any]) -> str | None:
    """The IPA the model heard, rebuilt from the phoneme-level evidence.

    ``normalize`` stores the expected phoneme and, when the provider returned
    ``NBestPhonemes``, the heard alternative. Joining them is an approximation of
    the heard word (the schema is phoneme-level), and the field is documented as
    such instead of pretending to be a second transcription.
    """
    symbols: list[str] = []
    for word in evidence.get("words") or ():
        if not isinstance(word, Mapping):
            continue
        for phoneme in word.get("phonemes") or ():
            if not isinstance(phoneme, Mapping):
                continue
            heard = phoneme.get("heard")
            symbol = heard if isinstance(heard, str) and heard else phoneme.get("phoneme")
            if isinstance(symbol, str) and symbol:
                symbols.append(symbol)
    return f"/{''.join(symbols)}/" if symbols else None


def contour_of(evidence: Mapping[str, Any]) -> list[ContourPointOut]:
    """The word-level time/score envelope of the prosody pass (the contour)."""
    points: list[ContourPointOut] = []
    for word in evidence.get("words") or ():
        if not isinstance(word, Mapping):
            continue
        text = word.get("word")
        if not isinstance(text, str) or not text:
            continue
        points.append(
            ContourPointOut(
                word=text,
                accuracy_score=float(word.get("accuracy_score") or 0.0),
                offset_ms=int(word.get("offset_ms") or 0),
                duration_ms=int(word.get("duration_ms") or 0),
                error_type=str(word.get("error_type") or "none"),
            )
        )
    return points


def pauses_of(evidence: Mapping[str, Any]) -> list[PauseOut]:
    """The pauses reported by the prosody pass (empty when the provider omits them)."""
    prosody = evidence.get("prosody")
    if not isinstance(prosody, Mapping):
        return []
    return [
        PauseOut(start_ms=int(item.get("start_ms") or 0), duration_ms=int(item.get("duration_ms") or 0))
        for item in prosody.get("all_pause_list") or ()
        if isinstance(item, Mapping)
    ]


def rhythm_of(evidence: Mapping[str, Any], reference_text: str) -> RhythmOut:
    """Spoken duration against the excerpt's expected duration at the reference rate."""
    target_seconds = estimate_seconds(reference_text)
    duration_ms = evidence.get("audio_duration_ms")
    if not isinstance(duration_ms, (int, float)) or duration_ms <= 0:
        duration_ms = sum(point.duration_ms + point.offset_ms for point in contour_of(evidence))
    spoken_seconds = round(float(duration_ms) / 1000.0, 2) if duration_ms else 0.0
    words = count_words(reference_text)
    rate = round(words / (spoken_seconds / 60.0), 1) if spoken_seconds > 0 and words else None
    ratio = round(spoken_seconds / target_seconds, 3) if target_seconds > 0 and spoken_seconds else None
    return RhythmOut(
        target_seconds=target_seconds,
        spoken_seconds=spoken_seconds,
        articulation_rate_wpm=rate,
        ratio=ratio,
    )


def prosody_scores(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """ProsodyScore and the break/intonation flags of the canonical evidence."""
    overall = evidence.get("overall") or {}
    prosody = evidence.get("prosody")
    flags = prosody if isinstance(prosody, Mapping) else {}
    return {
        "prosody_score": _float_or_none(overall.get("prosody_score")),
        "accuracy_score": float(overall.get("accuracy_score") or 0.0),
        "fluency_score": _float_or_none(overall.get("fluency_score")),
        "unexpected_break": bool(flags.get("unexpected_break")),
        "missing_break": bool(flags.get("missing_break")),
        "monotone": bool(flags.get("monotone")),
    }


def _float_or_none(value: object) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    return None


def capt_http_error(error: CaptError) -> HTTPException:
    """Map the typed T5.1 failures onto HTTP without leaking provider internals."""
    if isinstance(error, CaptConfigurationError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "CAPT não configurado neste ambiente: a avaliação de pronúncia "
                f"precisa do perfil capt_primary. ({error})"
            ),
        )
    if isinstance(error, CaptBudgetError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"teto de CAPT do mês atingido; o drill não foi cobrado. ({error})",
        )
    if isinstance(error, (CaptAudioError, CaptNoSpeechError)):
        return HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail=str(error))
    if isinstance(error, (CaptAuthError, CaptRateLimitError, CaptTimeoutError, CaptProviderError)):
        return HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"o CAPT não respondeu: {error}",
        )
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error))


async def record_take(
    excerpt: Excerpt,
    data: bytes,
    content_type: str,
    *,
    user_id: int | None = None,
) -> tuple[str, str]:
    """Store the learner's last take under the §3.9 layout; return (key, URL)."""
    store = get_audio_store()
    segment = (
        shadowing_take_segment(excerpt, user_id)
        if user_id is not None
        else shadowing_segment(excerpt)
    )
    key = take_key(segment, str(uuid.uuid4()))
    await store.put(
        key,
        data,
        cache_key=hashlib.sha256(data).hexdigest(),
        content_type=content_type or "audio/wav",
        metadata={
            "ep-kind": "drill-shadowing-take",
            "ep-source": SHADOWING_ACTIVITY,
            "ep-excerpt": excerpt.id,
        },
    )
    return key, await store.signed_url(key)


# --------------------------------------------------------------------------- #
# Wire models — menu
# --------------------------------------------------------------------------- #
class RepetitionOut(BaseModel):
    """The 5–8 repetition ceiling of the protocol."""

    min: int
    max: int


class ShadowingProtocolOut(BaseModel):
    """The protocol facts the shadowing screen must not invent."""

    activity: Literal["shadowing"] = SHADOWING_ACTIVITY
    strand: Literal["study"] = "study"
    passage_seconds: tuple[int, int]
    repetitions: RepetitionOut
    session_minutes: tuple[int, int]
    warning_minutes: int = Field(description="Aviso de sessão no limite inferior (10 min)")
    record_last_take: bool
    takes_kept: int
    feedback_focus: list[str]
    feedback_avoid: list[str]


class ExcerptOut(BaseModel):
    """One 60–90 s passage, with its sentence-level caption cues."""

    id: str
    title_pt: str
    text: str
    sentences: list[str]
    estimated_seconds: float
    source: Literal["built_in", "imported"]


class PairCategoryOut(BaseModel):
    """One family of the minimal-pair drill."""

    id: str
    label: str
    taxonomy: str
    pair_count: int


class MinimalPairsMenuOut(BaseModel):
    """The HVPT drill facts: ≥ 4 voices, then the CAPT production."""

    activity: Literal["minimal_pairs"] = MINIMAL_PAIRS_ACTIVITY
    voices_min: int
    pair_count: int
    categories: list[PairCategoryOut]
    production_step_pt: str


class CaptLocalInfo(BaseModel):
    """The optional offline CAPT mode behind the ``capt_local`` flag."""

    enabled: bool
    configured: bool
    service_url: str | None = None
    note_pt: str


class DrillsMenuOut(BaseModel):
    """``GET /drills``: everything the menu needs, all of it from canonical config."""

    shadowing: ShadowingProtocolOut
    minimal_pairs: MinimalPairsMenuOut
    capt_local: CaptLocalInfo
    counts_in_scoreboard: bool = False
    scoreboard_note_pt: str = SCOREBOARD_NOTE_PT


class ShadowingExcerptsOut(BaseModel):
    """``GET /drills/shadowing/excerpts``: the built-in 60–90 s passages."""

    items: list[ExcerptOut]
    count: int
    passage_seconds: tuple[int, int]
    repetitions: RepetitionOut
    session_minutes: tuple[int, int]


# --------------------------------------------------------------------------- #
# Wire models — minimal pairs
# --------------------------------------------------------------------------- #
class ClipOut(BaseModel):
    """One HVPT clip of a pair word."""

    voice: str
    accent: str
    speed: float
    url: str


class PairWordOut(BaseModel):
    """One side of a canonical pair."""

    word: str
    ipa: str
    gloss_pt: str


class PairOut(BaseModel):
    """One minimal pair with its ≥ 4-voice audio for both words."""

    id: str
    category_id: str
    category_label: str
    taxonomy: str
    kind: str
    perception: bool = Field(description="ABX is possible only when both sides are words")
    production: bool = True
    a: PairWordOut
    b: PairWordOut
    trap_pt: str
    sentence: str
    audio_a: list[ClipOut]
    audio_b: list[ClipOut]
    audio_ready: bool = Field(description="Both perception words have the ≥ 4 required voices")


class CategoryPriorityOut(BaseModel):
    """Why a family comes first: the learner's mastery of its taxonomy."""

    category_id: str
    label: str
    taxonomy: str
    mastery: float | None = None


class MinimalPairsOut(BaseModel):
    """``GET /drills/minimal-pairs``: the weak-first page of canonical pairs."""

    items: list[PairOut]
    count: int
    limit: int
    voices_min: int
    prioritized_by: list[CategoryPriorityOut]
    notice_pt: str | None = None
    counts_in_scoreboard: bool = False
    scoreboard_note_pt: str = SCOREBOARD_NOTE_PT


# --------------------------------------------------------------------------- #
# Wire models — shadowing audio and evaluation
# --------------------------------------------------------------------------- #
class SpeedClipOut(BaseModel):
    """One reference clip of the excerpt at a guided speed."""

    speed: float
    voice: str
    accent: str
    url: str


class ShadowingAudioRequest(BaseModel):
    """Either a built-in ``excerpt_id`` or an imported ``text``."""

    model_config = ConfigDict(extra="forbid")

    excerpt_id: str | None = Field(default=None, max_length=64)
    text: str | None = Field(default=None, max_length=MAX_EXCERPT_CHARS)


class ShadowingAudioOut(BaseModel):
    """``POST /drills/shadowing/audio``: the excerpt plus its T3.4 clips."""

    excerpt: ExcerptOut
    audio: list[SpeedClipOut]
    reference_audio_url: str
    generated: int
    cache_hits: int
    cost_usd: float
    latency_ms: int
    provider: str
    model: str


class ContourPointOut(BaseModel):
    """One word of the prosody contour: when it happened and how it scored."""

    word: str
    accuracy_score: float
    offset_ms: int
    duration_ms: int
    error_type: str


class PauseOut(BaseModel):
    """One pause reported by the prosody pass."""

    start_ms: int
    duration_ms: int


class RhythmOut(BaseModel):
    """Spoken duration against the expected duration of the excerpt."""

    target_seconds: float
    spoken_seconds: float
    articulation_rate_wpm: float | None = None
    ratio: float | None = None


class ShadowingEvaluationOut(BaseModel):
    """``POST /drills/shadowing/evaluate``: ProsodyScore + contour of the last take."""

    prosody_score: float | None
    accuracy_score: float
    fluency_score: float | None
    unexpected_break: bool
    missing_break: bool
    monotone: bool
    contour: list[ContourPointOut]
    pauses: list[PauseOut]
    rhythm: RhythmOut
    takes: int
    takes_kept: int
    record_last_take: bool
    take_key: str
    take_url: str
    counts_in_scoreboard: bool = False
    scoreboard_note_pt: str = SCOREBOARD_NOTE_PT
    note_pt: str = SHADOWING_NOTE_PT


# --------------------------------------------------------------------------- #
# Wire models — production
# --------------------------------------------------------------------------- #
class PhonemeOut(BaseModel):
    """One phoneme of the production attempt, expected vs heard."""

    phoneme: str
    score: float
    expected: bool
    heard: str | None = None


class ProductionDeviationOut(BaseModel):
    """One PB→EN deviation mapped by T5.1 (taxonomy from ``pb_en.yaml``)."""

    taxonomy: str
    word: str
    expected_ipa: str
    heard_ipa: str
    score: float
    rule: str


class ProductionOut(BaseModel):
    """``POST /drills/minimal-pairs/{id}/production``: the indicative CAPT grade."""

    pair_id: str
    target_word: str
    target_ipa: str
    expected_ipa: str
    heard_ipa: str | None
    accuracy_score: float
    pron_score: float | None
    fluency_score: float | None
    phonemes: list[PhonemeOut]
    deviations: list[ProductionDeviationOut]
    indicative: bool = True
    affects_rating: bool = False
    counts_in_scoreboard: bool = False
    scoreboard_note_pt: str = SCOREBOARD_NOTE_PT
    note_pt: str = PRODUCTION_NOTE_PT


# --------------------------------------------------------------------------- #
# Serialization helpers
# --------------------------------------------------------------------------- #
def excerpt_out(excerpt: Excerpt) -> ExcerptOut:
    """Wire shape of one passage."""
    return ExcerptOut(
        id=excerpt.id,
        title_pt=excerpt.title_pt,
        text=excerpt.text,
        sentences=list(excerpt.sentences),
        estimated_seconds=excerpt.estimated_seconds,
        source=excerpt.source,
    )


def clip_out(clip: Clip) -> ClipOut:
    """Wire shape of one HVPT clip."""
    return ClipOut(voice=clip.voice, accent=clip.accent, speed=clip.speed, url=clip.url)


def pair_out(pair: ContentPair, *, audio_a: list[Clip], audio_b: list[Clip], voices_min: int) -> PairOut:
    """Wire shape of one pair, including whether the ABX can actually run."""
    enough_a = len(audio_a) >= voices_min
    enough_b = (not pair.perception) or len(audio_b) >= voices_min
    return PairOut(
        id=pair.id,
        category_id=pair.category_id,
        category_label=pair.category_label,
        taxonomy=pair.taxonomy,
        kind=pair.kind,
        perception=pair.perception,
        production=True,
        a=PairWordOut(word=pair.a_word, ipa=pair.a_ipa, gloss_pt=pair.a_gloss),
        b=PairWordOut(word=pair.b_word, ipa=pair.b_ipa, gloss_pt=pair.b_gloss),
        trap_pt=pair.trap_pt,
        sentence=pair.sentence,
        audio_a=[clip_out(clip) for clip in audio_a],
        audio_b=[clip_out(clip) for clip in audio_b],
        audio_ready=enough_a and enough_b,
    )


def priority_out(priority: CategoryPriority) -> CategoryPriorityOut:
    """Wire shape of one priority row."""
    return CategoryPriorityOut(
        category_id=priority.category.id,
        label=priority.category.label,
        taxonomy=priority.category.taxonomy,
        mastery=priority.mastery,
    )


def phonemes_of(evidence: Mapping[str, Any]) -> list[PhonemeOut]:
    """Flatten the phoneme-level evidence (expected vs heard) of the target word."""
    phonemes: list[PhonemeOut] = []
    for word in evidence.get("words") or ():
        if not isinstance(word, Mapping):
            continue
        for phoneme in word.get("phonemes") or ():
            if not isinstance(phoneme, Mapping):
                continue
            symbol = phoneme.get("phoneme")
            if not isinstance(symbol, str) or not symbol:
                continue
            heard = phoneme.get("heard")
            phonemes.append(
                PhonemeOut(
                    phoneme=symbol,
                    score=float(phoneme.get("score") or 0.0),
                    expected=bool(phoneme.get("expected", True)),
                    heard=heard if isinstance(heard, str) else None,
                )
            )
    return phonemes


def deviations_of(evidence: Mapping[str, Any]) -> list[ProductionDeviationOut]:
    """The PB→EN deviations of the canonical evidence (never invented here)."""
    return [
        ProductionDeviationOut(
            taxonomy=str(item.get("taxonomy") or ""),
            word=str(item.get("word") or ""),
            expected_ipa=str(item.get("expected_ipa") or ""),
            heard_ipa=str(item.get("heard_ipa") or ""),
            score=float(item.get("score") or 0.0),
            rule=str(item.get("rule") or ""),
        )
        for item in evidence.get("deviations") or ()
        if isinstance(item, Mapping)
    ]


def target_word_evidence(evidence: Mapping[str, Any], word: str) -> Mapping[str, Any] | None:
    """The word assessment of the target (first word when the normaliser lists many)."""
    rows = [item for item in evidence.get("words") or () if isinstance(item, Mapping)]
    if not rows:
        return None
    for row in rows:
        if str(row.get("word") or "").strip().lower() == word.strip().lower():
            return row
    return rows[0]


# --------------------------------------------------------------------------- #
# Routes — menu
# --------------------------------------------------------------------------- #
@router.get("/drills", response_model=DrillsMenuOut)
async def get_drills_menu(
    user: Annotated[CurrentUser, Depends(current_user)],
) -> DrillsMenuOut:
    """The Drills menu: protocol facts, canonical families and the flags."""
    del user  # authenticated caller; the menu itself needs no per-user state
    passage = shadowing_window()
    repetitions = repetition_bounds()
    session = session_bounds()
    record_last_take, takes_kept = recording_bounds()
    pairs = content_pairs()
    document = minimal_pairs_document()
    drill_design = document.get("drill_design") or {}
    return DrillsMenuOut(
        shadowing=ShadowingProtocolOut(
            passage_seconds=passage,
            repetitions=RepetitionOut(min=repetitions[0], max=repetitions[1]),
            session_minutes=session,
            warning_minutes=session[0],
            record_last_take=record_last_take,
            takes_kept=takes_kept,
            feedback_focus=list(feedback_focus()),
            feedback_avoid=list(feedback_avoid()),
        ),
        minimal_pairs=MinimalPairsMenuOut(
            voices_min=hvpt_min_voices(),
            pair_count=len(pairs),
            categories=[
                PairCategoryOut(
                    id=category.id,
                    label=category.label,
                    taxonomy=category.taxonomy,
                    pair_count=category.pair_count,
                )
                for category in pair_categories()
            ],
            production_step_pt=str(
                drill_design.get("production_step")
                or "A nota de CAPT é indicativa e não altera o FSRS até ser validada."
            ),
        ),
        capt_local=capt_local_info(),
    )


# --------------------------------------------------------------------------- #
# Routes — minimal pairs
# --------------------------------------------------------------------------- #
@router.get("/drills/minimal-pairs", response_model=MinimalPairsOut)
async def get_minimal_pairs(
    user: Annotated[CurrentUser, Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAIR_LIMIT)] = DEFAULT_PAIR_LIMIT,
) -> MinimalPairsOut:
    """The weak-first page of pairs, with ≥ 4-voice audio for the ABX block."""
    async with session_scope() as session:
        nodes = await list_error_nodes(session, user.id)
    priorities = rank_categories(nodes)
    selected = select_pairs(priorities, limit=limit)
    service = get_tts_service()
    voices_min = hvpt_min_voices()
    items: list[PairOut] = []
    failures: list[str] = []
    for pair in selected:
        audio_a, reason_a = await word_clips(service, pair.a_word)
        if reason_a:
            failures.append(pair.a_word)
        audio_b: list[Clip] = []
        if pair.perception:
            audio_b, reason_b = await word_clips(service, pair.b_word)
            if reason_b:
                failures.append(pair.b_word)
        item = pair_out(pair, audio_a=audio_a, audio_b=audio_b, voices_min=voices_min)
        if not item.audio_ready and not reason_a and not pair.perception:
            failures.append(pair.a_word)
        items.append(item)
    notice = None
    if failures:
        notice = (
            "Áudio HVPT indisponível para: "
            + ", ".join(dict.fromkeys(failures))
            + ". Sem as vozes mínimas o bloco ABX não roda; a produção continua disponível."
        )
    return MinimalPairsOut(
        items=items,
        count=len(items),
        limit=limit,
        voices_min=voices_min,
        prioritized_by=[priority_out(priority) for priority in priorities],
        notice_pt=notice,
    )


# --------------------------------------------------------------------------- #
# Routes — shadowing
# --------------------------------------------------------------------------- #
@router.get("/drills/shadowing/excerpts", response_model=ShadowingExcerptsOut)
async def list_shadowing_excerpts(
    user: Annotated[CurrentUser, Depends(current_user)],
) -> ShadowingExcerptsOut:
    """The built-in passages (no TTS is paid to list them)."""
    del user  # authenticated caller; the list is canonical content
    excerpts = all_excerpts()
    low, max_repetitions = repetition_bounds()
    return ShadowingExcerptsOut(
        items=[excerpt_out(excerpt) for excerpt in excerpts],
        count=len(excerpts),
        passage_seconds=shadowing_window(),
        repetitions=RepetitionOut(min=low, max=max_repetitions),
        session_minutes=session_bounds(),
    )


@router.post("/drills/shadowing/audio", response_model=ShadowingAudioOut)
async def prepare_shadowing_audio(
    body: ShadowingAudioRequest,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> ShadowingAudioOut:
    """Generate (or reuse from cache) the TTS reference of one excerpt."""
    del user  # authenticated caller: the reference audio is a paid TTS call
    try:
        excerpt = resolve_excerpt(excerpt_id=body.excerpt_id, text=body.text)
    except InvalidExcerpt as error:
        raise HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail=str(error)) from error
    service = get_tts_service()
    try:
        result = await service.generate_card_audio(
            {"id": shadowing_segment(excerpt), "target_sentence": excerpt.text}
        )
    except TTSError as error:
        logger.warning("shadowing TTS failed for %s: %s", excerpt.id, error)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"o TTS de referência não respondeu para este trecho: {error}",
        ) from error
    clips = [
        SpeedClipOut(
            speed=float(entry.get("speed") or 1.0),
            voice=str(entry.get("voice") or ""),
            accent=str(entry.get("accent") or ""),
            url=str(entry.get("url") or ""),
        )
        for entry in result.get("audio") or ()
        if isinstance(entry, Mapping) and entry.get("url")
    ]
    clips.sort(key=lambda clip: clip.speed)
    if not clips:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="o TTS não devolveu nenhum clipe para o trecho",
        )
    reference = str(result.get("reference_audio_url") or clips[0].url)
    return ShadowingAudioOut(
        excerpt=excerpt_out(excerpt),
        audio=clips,
        reference_audio_url=reference,
        generated=int(result.get("generated") or 0),
        cache_hits=int(result.get("cache_hits") or 0),
        cost_usd=float(result.get("cost_usd") or 0.0),
        latency_ms=int(result.get("latency_ms") or 0),
        provider=str(result.get("provider") or ""),
        model=str(result.get("model") or ""),
    )


@router.post("/drills/shadowing/evaluate", response_model=ShadowingEvaluationOut)
async def evaluate_shadowing(
    user: Annotated[CurrentUser, Depends(current_user)],
    audio: Annotated[UploadFile | None, File()] = None,
    text: Annotated[str | None, Form(max_length=MAX_EXCERPT_CHARS)] = None,
    excerpt_id: Annotated[str | None, Form(max_length=64)] = None,
    takes: Annotated[int, Form(ge=1, le=12)] = 1,
) -> ShadowingEvaluationOut:
    """Record the last take and compare it through the T5.1 CAPT path."""
    if audio is None:
        raise HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail="audio is required")
    if audio.size is not None and audio.size > MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {audio.size}",
        )
    data = await audio.read()
    if not data:
        raise HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail="audio is empty")
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {len(data)}",
        )
    try:
        excerpt = resolve_excerpt(excerpt_id=excerpt_id, text=text)
    except InvalidExcerpt as error:
        raise HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail=str(error)) from error
    record_last_take, takes_kept = recording_bounds()
    _low, max_repetitions = repetition_bounds()
    if takes > max_repetitions:
        raise HTTPException(
            status_code=HTTP_422_UNPROCESSABLE,
            detail=(
                f"takes={takes} passa do teto de {max_repetitions} repetições do protocolo: "
                "troque de trecho em vez de repetir de novo"
            ),
        )
    take_key_value, take_url = await record_take(
        excerpt, data, audio.content_type or "audio/wav", user_id=user.id
    )
    try:
        client = get_capt_client()
    except CaptConfigurationError as error:
        raise capt_http_error(error) from error
    async with session_scope() as session:
        try:
            take = await evaluate_take(
                data,
                reference_text=excerpt.text,
                mode=MODE_SCRIPTED,
                client=client,
                session=session,
            )
        except CaptError as error:
            raise capt_http_error(error) from error
    evidence = take.evidence
    scores = prosody_scores(evidence)
    return ShadowingEvaluationOut(
        prosody_score=scores["prosody_score"],
        accuracy_score=scores["accuracy_score"],
        fluency_score=scores["fluency_score"],
        unexpected_break=scores["unexpected_break"],
        missing_break=scores["missing_break"],
        monotone=scores["monotone"],
        contour=contour_of(evidence),
        pauses=pauses_of(evidence),
        rhythm=rhythm_of(evidence, excerpt.text),
        takes=takes,
        takes_kept=takes_kept,
        record_last_take=record_last_take,
        take_key=take_key_value,
        take_url=take_url,
    )


# --------------------------------------------------------------------------- #
# Routes — production
# --------------------------------------------------------------------------- #
@router.post("/drills/minimal-pairs/{pair_id}/production", response_model=ProductionOut)
async def evaluate_production(
    pair_id: str,
    user: Annotated[CurrentUser, Depends(current_user)],
    audio: Annotated[UploadFile | None, File()] = None,
) -> ProductionOut:
    """Grade one spoken target of a canonical pair with the T5.1 CAPT path."""
    del user  # indicative grade only; nothing is scheduled or scored globally
    pair = pair_by_id(pair_id)
    if pair is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"minimal pair {pair_id!r} not found in {MINIMAL_PAIRS_PATH}",
        )
    if audio is None:
        raise HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail="audio is required")
    if audio.size is not None and audio.size > MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {audio.size}",
        )
    data = await audio.read()
    if not data:
        raise HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail="audio is empty")
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"audio must be at most {MAX_AUDIO_BYTES} bytes, got {len(data)}",
        )
    try:
        client = get_capt_client()
    except CaptConfigurationError as error:
        raise capt_http_error(error) from error
    async with session_scope() as session:
        try:
            take = await evaluate_take(
                data,
                reference_text=pair.a_word,
                mode=MODE_SCRIPTED,
                client=client,
                session=session,
            )
        except CaptError as error:
            raise capt_http_error(error) from error
    evidence = take.evidence
    overall = evidence.get("overall") or {}
    word = target_word_evidence(evidence, pair.a_word) or {}
    word_accuracy = word.get("accuracy_score")
    return ProductionOut(
        pair_id=pair.id,
        target_word=pair.a_word,
        target_ipa=pair.a_ipa,
        expected_ipa=pair.a_ipa,
        heard_ipa=heard_ipa(evidence),
        accuracy_score=float(
            word_accuracy if isinstance(word_accuracy, (int, float)) else overall.get("accuracy_score") or 0.0
        ),
        pron_score=_float_or_none(overall.get("pron_score")),
        fluency_score=_float_or_none(overall.get("fluency_score")),
        phonemes=phonemes_of(evidence),
        deviations=deviations_of(evidence),
    )


__all__ = [
    "CAPT_LOCAL_URL_ENV",
    "CaptLocalInfo",
    "Clip",
    "ContentError",
    "ContentPair",
    "DEFAULT_PAIR_LIMIT",
    "DrillsMenuOut",
    "Excerpt",
    "InvalidExcerpt",
    "MAX_AUDIO_BYTES",
    "MAX_PAIR_LIMIT",
    "MINIMAL_PAIRS_PATH",
    "PRODUCTION_NOTE_PT",
    "SCOREBOARD_NOTE_PT",
    "SHADOWING_ACTIVITY",
    "SHADOWING_EXCERPTS",
    "SHADOWING_NOTE_PT",
    "SHADOWING_PROTOCOL_PATH",
    "ShadowingExcerptsOut",
    "all_excerpts",
    "build_excerpt",
    "capt_http_error",
    "capt_local_info",
    "clip_out",
    "content_pairs",
    "contour_of",
    "count_words",
    "deviations_of",
    "estimate_seconds",
    "evaluate_production",
    "evaluate_shadowing",
    "excerpt_by_id",
    "excerpt_out",
    "feedback_avoid",
    "feedback_focus",
    "get_audio_store",
    "get_capt_client",
    "get_drills_menu",
    "get_minimal_pairs",
    "get_tts_service",
    "heard_ipa",
    "hvpt_min_voices",
    "imported_excerpt",
    "list_shadowing_excerpts",
    "minimal_pairs_document",
    "pair_by_id",
    "pair_categories",
    "pair_out",
    "pauses_of",
    "phonemes_of",
    "prepare_shadowing_audio",
    "priority_out",
    "rank_categories",
    "record_take",
    "recording_bounds",
    "repetition_bounds",
    "resolve_excerpt",
    "rhythm_of",
    "router",
    "select_pairs",
    "session_bounds",
    "set_audio_store",
    "set_capt_client",
    "set_tts_service",
    "shadowing_protocol",
    "shadowing_segment",
    "shadowing_take_segment",
    "shadowing_window",
    "split_sentences",
    "target_word_evidence",
    "word_clips",
]
