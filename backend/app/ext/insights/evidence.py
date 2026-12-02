"""Evidence payload of the insights synthesizer (ROADMAP §4, §4.1, §7 T3.5).

The synthesizer is only allowed to reason about what actually happened in the
session, so the payload is deliberately small and fully sourced:

* **verbatim transcript**, grouped by ``ep.utterances.id``. ``transcript_stream``
  (the dialogue STT) is never read here — it is display-only (§3.5, principle P4).
  An utterance without a verbatim transcript is left out of the payload entirely;
  citing it is then an invalid citation, which is the point;
* **learner profile** (CEFR level, professional domain, goals, languages). The
  upstream ``users`` table has no domain/goal column yet, so the caller may pass
  one (T4.4/T7.5 seam) and :data:`DEFAULT_PROFILE` is the honest fallback;
* **the 10 most similar ``ep.error_nodes``**, ranked by T2.2's hybrid search
  (``app.ext.db.search.find_similar_error_nodes``: pgvector HNSW + full-text rank
  fusion on PostgreSQL, the same fusion in Python on SQLite — §4.1 "busca híbrida");
* **the taxonomy and the taxonomy→activity map** from ``content/taxonomy/keys.yaml``;
* **fluency metrics** already measured for the session (``ep.utterances.wpm``,
  ``filler_count``, ``mean_length_run``, ``long_pause_count``). In v1 there is no
  acoustic evidence, but these columns are telemetry, not inference.

``EvidenceBundle`` is also constructible from a plain mapping
(:meth:`EvidenceBundle.from_mapping`) so the eval harness (``eval/eval_synthesizer.py``)
and the tests can exercise the prompt, the validator and the scorer without a
database.
"""

from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.db.models import ErrorNode, Utterance, VoiceSession
from app.ext.db.search import find_similar_error_nodes
from app.ext.insights import acoustic as acoustic_evidence
from app.ext.insights.contracts import insight_limits, insights_schema
from app.ext.insights.errors import (
    InsightsConfigError,
    InsightsEvidenceError,
)
from app.ext.insights.llm import default_router
from app.ext.insights.mastery import (
    MasteryChange,
)
from app.ext.insights.mastery import (
    mastered_threshold as read_mastered_threshold,
)

logger = logging.getLogger(__name__)

#: How many similar error nodes travel with the evidence (ROADMAP §4.1, §7 T3.5).
SIMILAR_NODES = 10

#: Characters of learner speech sent to the embeddings profile (about 1.5k tokens).
MAX_EMBED_CHARS = 6_000

#: Words ignored by the lexical half of the hybrid ranking.
_STOPWORDS = frozenset(
    """
    a an the and or but if then than that this these those to of in on at by for from with
    without about into over under is are was were be been being am do does did done have has
    had having i you he she it we they me him her us them my your his its our their as so not
    no yes just very really too also there here what which who whom when where why how can
    could should would will shall may might must
    """.split()
)

_TOKEN_RE = re.compile(r"[a-z0-9']+")


def normalise_text(value: str) -> str:
    """NFKC, case-folded, whitespace-collapsed text (the quote-matching rule, §4.1)."""
    folded = unicodedata.normalize("NFKC", str(value)).casefold()
    folded = folded.replace("\u2019", "'").replace("\u2018", "'")
    folded = folded.replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(folded.split())


def tokens(value: str) -> set[str]:
    """Content tokens of a text, used by the lexical half of the hybrid search."""
    found = _TOKEN_RE.findall(normalise_text(value))
    return {token for token in found if token not in _STOPWORDS and len(token) > 1}


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity of two vectors (0.0 when either is empty or degenerate)."""
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right, strict=True):
        dot += a * b
        left_norm += a * a
        right_norm += b * b
    if left_norm <= 0.0 or right_norm <= 0.0:
        return 0.0
    return dot / (math.sqrt(left_norm) * math.sqrt(right_norm))


@dataclass(frozen=True, slots=True)
class LearnerProfile:
    """Who the learner is, from the prompt's point of view (§4.1 "perfil do aluno")."""

    level: str = "B2"
    professional_domain: str = ""
    goals: tuple[str, ...] = ()
    native_language: str = "pt-BR"
    target_language: str = "en-GB"

    def as_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "professional_domain": self.professional_domain,
            "goals": list(self.goals),
            "native_language": self.native_language,
            "target_language": self.target_language,
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> LearnerProfile:
        if not data:
            return cls()
        goals = data.get("goals") or ()
        if isinstance(goals, str):
            goals = (goals,)
        return cls(
            level=str(data.get("level") or "B2"),
            professional_domain=str(data.get("professional_domain") or ""),
            goals=tuple(str(goal) for goal in goals),
            native_language=str(data.get("native_language") or "pt-BR"),
            target_language=str(data.get("target_language") or "en-GB"),
        )


#: Fallback profile of the human this product is built for (ROADMAP §1, §R7).
DEFAULT_PROFILE = LearnerProfile(
    level="B2",
    professional_domain="professional B2B software work (meetings, standups, negotiation)",
    goals=("reach C1/C2 spoken English for work",),
)


@dataclass(frozen=True, slots=True)
class UtteranceEvidence:
    """One verbatim turn of the session (``ep.utterances``, §3.5)."""

    utterance_id: str
    turn_index: int
    speaker: str
    verbatim: str
    duration_ms: int | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "utterance_id": self.utterance_id,
            "turn_index": self.turn_index,
            "speaker": self.speaker,
            "verbatim": self.verbatim,
        }
        if self.duration_ms is not None:
            payload["duration_ms"] = self.duration_ms
        return payload


@dataclass(frozen=True, slots=True)
class ErrorNodeEvidence:
    """One existing error node offered to the model (§4.1 dedup input)."""

    id: str
    taxonomy: str
    pattern_key: str
    description: str
    recurrence_count: int
    ewma_mastery: float
    last_seen_at: str | None = None
    similarity: float = 0.0
    embedding: tuple[float, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "taxonomy": self.taxonomy,
            "pattern_key": self.pattern_key,
            "description": self.description,
            "recurrence_count": self.recurrence_count,
            "ewma_mastery": round(self.ewma_mastery, 3),
            "last_seen_at": self.last_seen_at,
        }


@dataclass(frozen=True, slots=True)
class EvidenceBundle:
    """Everything the synthesizer may look at, and nothing else."""

    session_id: str
    user_id: int
    kind: str
    utterances: tuple[UtteranceEvidence, ...]
    learner_profile: LearnerProfile = DEFAULT_PROFILE
    persona: str | None = None
    scenario: str | None = None
    similar_error_nodes: tuple[ErrorNodeEvidence, ...] = ()
    taxonomy: Mapping[str, Any] = field(default_factory=dict)
    activity_map: Mapping[str, Any] = field(default_factory=dict)
    fluency_metrics: Mapping[str, Any] = field(default_factory=dict)
    limits: Mapping[str, Any] = field(default_factory=dict)
    version: int = 1
    acoustic: tuple[acoustic_evidence.AcousticUtterance, ...] = ()
    mastery_changes: tuple[MasteryChange, ...] = ()
    mastered_threshold: float | None = None

    # -- views -------------------------------------------------------------
    def learner_utterances(self) -> tuple[UtteranceEvidence, ...]:
        return tuple(item for item in self.utterances if item.speaker == "learner")

    def has_learner_evidence(self) -> bool:
        """True when at least one learner turn has a verbatim transcript."""
        return bool(self.learner_utterances())

    def verbatims(self) -> dict[str, str]:
        """``utterance_id -> verbatim``; only ids that can be cited."""
        return {item.utterance_id: item.verbatim for item in self.utterances}

    def speakers(self) -> dict[str, str]:
        return {item.utterance_id: item.speaker for item in self.utterances}

    def utterance(self, utterance_id: str) -> UtteranceEvidence | None:
        for item in self.utterances:
            if item.utterance_id == utterance_id:
                return item
        return None

    def acoustic_index(self) -> acoustic_evidence.AcousticIndex:
        """Measured acoustic evidence indexed by ``utterance_id`` (v2, P3)."""
        return acoustic_evidence.AcousticIndex.from_utterances(self.acoustic)

    def mastery_ceiling(self) -> float:
        """The configured "mastered" ceiling of the error graph (T6.3).

        Resolved lazily: the canonical ``flags.yaml`` value is read on use, never
        frozen into the class definition at import time.
        """
        if self.mastered_threshold is None:
            return read_mastered_threshold()
        return float(self.mastered_threshold)

    def _movement(self) -> dict[str, MasteryChange]:
        return {change.node_id: change for change in self.mastery_changes}

    def node_payload(self, node: ErrorNodeEvidence) -> dict[str, Any]:
        """One error node as the prompt sees it (v2 adds the mastery movement)."""
        payload = node.as_dict()
        if self.version >= 2:
            change = self._movement().get(node.id)
            payload["mastered"] = node.ewma_mastery > self.mastery_ceiling()
            payload["mastery_movement"] = None if change is None else change.as_dict()
        return payload

    # -- contract for the prompt -------------------------------------------
    def prompt_payload(self, *, version: int | None = None) -> dict[str, Any]:
        """The single JSON document handed to the model after the system prompt."""
        resolved = self.version if version is None else int(version)
        payload: dict[str, Any] = {
            "session": {
                "session_id": self.session_id,
                "kind": self.kind,
                "persona": self.persona,
                "scenario": self.scenario,
            },
            "learner_profile": self.learner_profile.as_dict(),
            "utterances": [item.as_dict() for item in self.utterances],
            "existing_error_nodes": [
                self.node_payload(node) for node in self.similar_error_nodes
            ],
            "taxonomy": dict(self.taxonomy),
            "activity_map": dict(self.activity_map),
            "fluency_metrics": dict(self.fluency_metrics),
            "limits": dict(self.limits),
        }
        if resolved >= 2:
            payload["version"] = 2
            keep = int(self.limits.get("acoustic_max_deviations", 0) or 0) or None
            payload["acoustic_evidence"] = acoustic_evidence.prompt_payload(
                self.acoustic, max_deviations=keep
            )
            payload["mastery"] = {
                "threshold": round(self.mastery_ceiling(), 3),
                "changes": [change.as_dict() for change in self.mastery_changes],
            }
        return payload

    def prompt_json(self, *, version: int | None = None) -> str:
        return json.dumps(
            self.prompt_payload(version=version), ensure_ascii=False, indent=2
        )

    # -- database-free constructor (eval harness, tests) --------------------
    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> EvidenceBundle:
        """Build a bundle from the JSON shape :meth:`prompt_payload` emits.

        Used by ``eval/eval_synthesizer.py`` (golden fixtures) and by tests. It
        validates the minimum needed to run the validator and never invents data.
        """
        session = payload.get("session") or {}
        session_id = str(session.get("session_id") or payload.get("session_id") or "")
        if not session_id:
            raise InsightsEvidenceError("evidence fixture has no session.session_id")
        raw_utterances = payload.get("utterances") or ()
        if not isinstance(raw_utterances, (list, tuple)):
            raise InsightsEvidenceError("evidence fixture 'utterances' must be a list")
        utterances: list[UtteranceEvidence] = []
        for index, raw in enumerate(raw_utterances):
            if not isinstance(raw, Mapping):
                raise InsightsEvidenceError(f"utterances[{index}] must be an object")
            verbatim = str(raw.get("verbatim") or "").strip()
            utterance_id = str(raw.get("utterance_id") or "")
            if not utterance_id or not verbatim:
                raise InsightsEvidenceError(
                    f"utterances[{index}] needs utterance_id and verbatim"
                )
            utterances.append(
                UtteranceEvidence(
                    utterance_id=utterance_id,
                    turn_index=int(raw.get("turn_index", index)),
                    speaker=str(raw.get("speaker") or "learner"),
                    verbatim=verbatim,
                    duration_ms=raw.get("duration_ms"),
                )
            )
        nodes = tuple(
            ErrorNodeEvidence(
                id=str(raw.get("id") or ""),
                taxonomy=str(raw.get("taxonomy") or ""),
                pattern_key=str(raw.get("pattern_key") or ""),
                description=str(raw.get("description") or ""),
                recurrence_count=int(raw.get("recurrence_count") or 0),
                ewma_mastery=float(raw.get("ewma_mastery") or 0.0),
                last_seen_at=raw.get("last_seen_at"),
            )
            for raw in (payload.get("existing_error_nodes") or ())
            if isinstance(raw, Mapping)
        )
        keys = ext_config.taxonomy_keys()
        metrics = payload.get("fluency_metrics") or compute_fluency_metrics(())
        version = int(payload.get("version") or 1)
        if version not in {1, 2}:
            raise InsightsEvidenceError(f"evidence fixture version {version} is not supported")
        acoustic = tuple(
            acoustic_evidence.AcousticUtterance.from_mapping(item)
            for item in (payload.get("acoustic_evidence") or ())
            if isinstance(item, Mapping)
        )
        mastery = payload.get("mastery") or {}
        mastery_changes = tuple(
            MasteryChange.from_mapping(item)
            for item in (mastery.get("changes") or ())
            if isinstance(item, Mapping)
        )
        threshold = mastery.get("threshold")
        return cls(
            session_id=session_id,
            user_id=int(payload.get("user_id") or 0),
            kind=str(session.get("kind") or payload.get("kind") or "conversation"),
            persona=session.get("persona"),
            scenario=session.get("scenario"),
            utterances=tuple(utterances),
            learner_profile=LearnerProfile.from_mapping(payload.get("learner_profile")),
            similar_error_nodes=nodes,
            taxonomy=dict(keys.get("taxonomy") or {}),
            activity_map=dict(keys.get("activities") or {}),
            fluency_metrics=dict(metrics),
            limits=insight_limits(),
            version=version,
            acoustic=acoustic,
            mastery_changes=mastery_changes,
            mastered_threshold=None if threshold is None else float(threshold),
        )


# --------------------------------------------------------------------------- #
# Fluency metrics: persisted telemetry, never inferred from text (§4.1)
# --------------------------------------------------------------------------- #
def _fluency_bounds() -> tuple[dict[str, float], dict[str, int]]:
    """``minimum``/``maximum`` of ``$defs.fluencyMetrics`` (never hardcoded)."""
    definition = (insights_schema().get("$defs") or {}).get("fluencyMetrics") or {}
    properties = definition.get("properties") or {}
    floats: dict[str, float] = {}
    integers: dict[str, int] = {}
    for name, spec in properties.items():
        if not isinstance(spec, Mapping):
            continue
        if spec.get("type") == "integer":
            integers[name] = int(spec.get("maximum", 0))
        else:
            floats[name] = float(spec.get("maximum", 0.0))
    return floats, integers


def _clamp(value: float, maximum: float) -> float:
    return round(max(0.0, min(float(maximum), value)), 2)


def compute_fluency_metrics(rows: Sequence[Any]) -> dict[str, Any]:
    """Aggregate the per-utterance fluency columns of ``ep.utterances`` (§3.5).

    ``wpm`` and ``mean_length_run`` are word-weighted means of the learner turns
    that carry a value; ``fillers_per_100w`` is computed from the filler counts and
    the verbatim word count; ``long_pauses`` is a sum. When T4.2 has not measured a
    column yet the metric is ``0`` — the schema requires the key, and 0 is the only
    honest value for "not measured" (the prompt says so explicitly).
    """
    floats_max, ints_max = _fluency_bounds()
    learner = [row for row in rows if getattr(row, "speaker", "") == "learner"]
    words = 0
    for row in learner:
        words += len(str(getattr(row, "transcript_verbatim", "") or "").split())

    def weighted(attribute: str) -> float:
        total = 0.0
        weights = 0.0
        for row in learner:
            value = getattr(row, attribute, None)
            if value is None:
                continue
            weight = len(str(getattr(row, "transcript_verbatim", "") or "").split()) or 1
            total += float(value) * weight
            weights += weight
        return total / weights if weights else 0.0

    fillers = sum(int(getattr(row, "filler_count", 0) or 0) for row in learner)
    pauses = sum(int(getattr(row, "long_pause_count", 0) or 0) for row in learner)
    fillers_per_100w = (100.0 * fillers / words) if words else 0.0
    return {
        "wpm": _clamp(weighted("wpm"), floats_max.get("wpm", 400.0)),
        "fillers_per_100w": _clamp(
            fillers_per_100w, floats_max.get("fillers_per_100w", 100.0)
        ),
        "mean_length_run": _clamp(
            weighted("mean_length_run"), floats_max.get("mean_length_run", 200.0)
        ),
        "long_pauses": min(pauses, ints_max.get("long_pauses", 500)),
    }


# --------------------------------------------------------------------------- #
# Error-node ranking: hybrid cosine + lexical, fused with RRF (§4.1)
# --------------------------------------------------------------------------- #
async def _query_embedding(router: Any, text: str) -> list[float] | None:
    if not text.strip():
        return None
    try:
        vectors = await router.embed([text[:MAX_EMBED_CHARS]])
    except Exception as error:  # noqa: BLE001 - the lexical half still works
        logger.warning("could not embed the session evidence (%s); ranking lexically", error)
        return None
    if not vectors:
        return None
    try:
        return [float(value) for value in vectors[0]]
    except (TypeError, ValueError):
        logger.warning("the embeddings profile returned a non-numeric vector")
        return None


async def rank_error_nodes(
    session: AsyncSession,
    user_id: int,
    query_text: str,
    *,
    limit: int = SIMILAR_NODES,
    router: Any | None = None,
) -> list[ErrorNodeEvidence]:
    """The ``limit`` nodes of ``user_id`` most similar to ``query_text`` (§4.1).

    Delegates the ranking to T2.2's :func:`app.ext.db.search.find_similar_error_nodes`
    (pgvector + ``ts_rank_cd`` with a weighted RRF on PostgreSQL, the same fusion in
    Python on SQLite). This module only owns *what* is searched: the learner's session
    text and its embedding. When the embeddings profile is unavailable the query
    embedding is omitted and the search degrades to its full-text arm instead of
    failing synthesis.
    """
    if limit <= 0:
        return []
    statement = select(ErrorNode).where(ErrorNode.user_id == user_id)
    has_embedding = (
        await session.execute(
            statement.where(ErrorNode.embedding.is_not(None)).limit(1)
        )
    ).scalar_one_or_none()
    vector = (
        await _query_embedding(router or default_router(), query_text)
        if has_embedding is not None
        else None
    )
    matches = await find_similar_error_nodes(
        session, user_id, query_text, limit, embedding=vector
    )
    return [_node_evidence(match.node, similarity=match.score) for match in matches]


def _node_evidence(node: ErrorNode, *, similarity: float = 0.0) -> ErrorNodeEvidence:
    return ErrorNodeEvidence(
        id=str(node.id),
        taxonomy=node.taxonomy,
        pattern_key=node.pattern_key,
        description=node.description,
        recurrence_count=int(node.recurrence_count),
        ewma_mastery=float(node.ewma_mastery),
        last_seen_at=_iso(node.last_seen_at),
        similarity=similarity,
        embedding=tuple(float(value) for value in (node.embedding or ())),
    )


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    try:
        return value.isoformat()
    except AttributeError:  # pragma: no cover - defensive for exotic drivers
        return str(value)


# --------------------------------------------------------------------------- #
# The database builder
# --------------------------------------------------------------------------- #
async def _load_session(session: AsyncSession, session_id: uuid.UUID | str) -> VoiceSession:
    try:
        session_uuid = uuid.UUID(str(session_id))
    except (TypeError, ValueError) as error:
        raise InsightsEvidenceError(f"session_id {session_id!r} is not a UUID") from error
    row = (
        await session.execute(select(VoiceSession).where(VoiceSession.id == session_uuid))
    ).scalar_one_or_none()
    if row is None:
        raise InsightsEvidenceError(f"voice session {session_uuid} not found")
    return row


async def session_has_learner_evidence(
    session: AsyncSession, session_id: uuid.UUID | str
) -> bool:
    """True when the session has at least one citable learner turn (v2 pre-check).

    The v2 worker checks this *before* applying the review-driven mastery movement:
    a session with nothing to synthesize must not commit a mastery update that no
    persisted insight will ever mark as applied. Raises
    :class:`InsightsEvidenceError` for a session that does not exist, exactly like
    :func:`build_evidence`.
    """
    row = await _load_session(session, session_id)
    statement = select(Utterance.transcript_verbatim).where(
        Utterance.session_id == row.id,
        Utterance.speaker == "learner",
        Utterance.transcript_verbatim.is_not(None),
    )
    texts = (await session.execute(statement)).scalars().all()
    return any(str(text or "").strip() for text in texts)


async def build_evidence(
    session: AsyncSession,
    session_id: uuid.UUID | str,
    *,
    learner_profile: LearnerProfile | Mapping[str, Any] | None = None,
    router: Any | None = None,
    similar_limit: int = SIMILAR_NODES,
    version: int = 1,
    mastery_changes: Sequence[MasteryChange] = (),
    mastered_threshold: float | None = None,
) -> EvidenceBundle:
    """Assemble the evidence payload of one session (ROADMAP §7 T3.5, criterion 1).

    ``version=2`` adds the multimodal evidence of T6.3: the persisted acoustic
    evidence of every turn (enabled engines only) and the mastery movement applied
    by this synthesis. v1 stays byte-for-byte the text-only bundle.

    Raises :class:`InsightsEvidenceError` when the session does not exist; a session
    with no verbatim learner turn yields a bundle with an empty
    :meth:`EvidenceBundle.learner_utterances`, which the worker treats as "nothing
    to synthesize" instead of an error.
    """
    if version not in {1, 2}:
        raise InsightsConfigError(f"insights evidence version {version} is not supported")
    row = await _load_session(session, session_id)
    statement = (
        select(Utterance)
        .where(Utterance.session_id == row.id)
        .order_by(Utterance.turn_index.asc(), Utterance.created_at.asc())
    )
    turns = list((await session.execute(statement)).scalars().all())
    utterances: list[UtteranceEvidence] = []
    for turn in turns:
        verbatim = (turn.transcript_verbatim or "").strip()
        if not verbatim:
            # transcript_stream is display-only and must never become evidence (§3.5).
            continue
        utterances.append(
            UtteranceEvidence(
                utterance_id=str(turn.id),
                turn_index=int(turn.turn_index),
                speaker=turn.speaker,
                verbatim=verbatim,
                duration_ms=turn.duration_ms,
            )
        )
    if isinstance(learner_profile, LearnerProfile):
        profile = learner_profile
    else:
        profile = LearnerProfile.from_mapping(learner_profile)
    query_text = " ".join(item.verbatim for item in utterances if item.speaker == "learner")
    nodes = await rank_error_nodes(
        session, row.user_id, query_text, limit=similar_limit, router=router
    )
    keys = ext_config.taxonomy_keys()
    taxonomy = keys.get("taxonomy")
    activities = keys.get("activities")
    if not isinstance(taxonomy, Mapping) or not isinstance(activities, Mapping):
        raise InsightsConfigError(
            "content/taxonomy/keys.yaml must define 'taxonomy' and 'activities' maps"
        )
    acoustic: tuple[acoustic_evidence.AcousticUtterance, ...] = ()
    threshold = None if mastered_threshold is None else float(mastered_threshold)
    if version >= 2:
        # Pronunciation is a property of the learner's own speech: never load an
        # acoustic payload from a tutor/other turn into the citable evidence.
        measured = acoustic_evidence.load_acoustic_evidence(
            [turn for turn in turns if turn.speaker == "learner"]
        )
        # A turn without a verbatim transcript is not citable, so its measurement
        # cannot anchor anything (P3 + the quote rule): keep the payload honest.
        citable = {item.utterance_id for item in utterances}
        acoustic = tuple(
            item for item in measured if item.utterance_id in citable
        )
    return EvidenceBundle(
        session_id=str(row.id),
        user_id=row.user_id,
        kind=row.kind,
        persona=row.persona,
        scenario=row.scenario,
        utterances=tuple(utterances),
        learner_profile=profile,
        similar_error_nodes=tuple(nodes),
        taxonomy=dict(taxonomy),
        activity_map=dict(activities),
        fluency_metrics=compute_fluency_metrics(turns),
        limits=insight_limits(),
        version=version,
        acoustic=acoustic,
        mastery_changes=tuple(mastery_changes),
        mastered_threshold=threshold,
    )


__all__ = [
    "DEFAULT_PROFILE",
    "MAX_EMBED_CHARS",
    "SIMILAR_NODES",
    "ErrorNodeEvidence",
    "EvidenceBundle",
    "LearnerProfile",
    "UtteranceEvidence",
    "build_evidence",
    "compute_fluency_metrics",
    "cosine_similarity",
    "normalise_text",
    "rank_error_nodes",
    "session_has_learner_evidence",
    "tokens",
]
