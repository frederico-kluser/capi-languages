"""Evidence collection of the human-tutor dossier (ROADMAP §7 T7.5, §4).

The dossier is generated **from persisted evidence only**.  This module is where
that rule is enforced:

* the *fossilised errors* are ranked from ``ep.error_nodes`` by recurrence × time
  (how often it happened and for how long it has been happening) and a node above
  the configured mastery ceiling is not a weakness any more, so it is left out;
* every quote attached to a pattern comes from a persisted ``ep.session_insights``
  document and is re-checked against the literal ``ep.utterances.transcript_verbatim``
  with the same normalisation the synthesizer validator uses: a quote that is not a
  verbatim substring is **dropped**, never corrected or paraphrased (P4, §4.1);
* the *audio clips* are excerpts of learner utterances that actually have stored
  audio; a clip without audio cannot be exported, so it is not invented;
* *pronunciation* is read from the CAPT columns through
  :mod:`app.ext.insights.acoustic`, which validates the canonical
  ``acoustic_evidence`` contract: no measurement, no finding (P3);
* the *fluency trend* reads ``ep.cefr_snapshots`` (written by the weekly CEFR job)
  plus the measured per-turn columns of the period; with fewer than two snapshots
  the trend is ``insufficient_data`` instead of a made-up slope;
* *pragmatic targets* come from the ``pragmatic_hedging`` nodes and from the
  ``pragmatic_note`` of the period's insights (both linked by session/utterance).

Nothing here calls a provider and nothing here writes: the collector is a pure
read of the learner's memory.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import median
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import (
    CefrSnapshot,
    ErrorNode,
    SessionInsight,
    SpokenCard,
    Utterance,
    VoiceSession,
)
from app.ext.insights import acoustic as acoustic_evidence
from app.ext.insights.evidence import LearnerProfile, compute_fluency_metrics, normalise_text
from app.ext.insights.mastery import mastered_threshold
from app.ext.insights.validate import quote_in
from app.ext.integrations.dossier.config import DossierConfig
from app.ext.integrations.dossier.period import DossierPeriod, as_utc
from app.ext.integrations.dossier.schemas import (
    AudioClipOut,
    EvidenceRefOut,
    FluencyOut,
    FluencyPointOut,
    FluencyWeekOut,
    FossilErrorOut,
    PragmaticTargetOut,
    PronunciationFindingOut,
    PronunciationOut,
)

logger = logging.getLogger(__name__)

#: Resolves a stored ``audio_s3_uri`` into a URL the human tutor can open.
AudioUrlResolver = Callable[[str], Awaitable[str | None]]

#: WPM movement that counts as a trend (documented dossier heuristic, not a product gate).
WPM_TREND_THRESHOLD = 3.0

#: Fillers-per-100-words movement that counts as a trend (same caveat as above).
FILLER_TREND_THRESHOLD = 1.0

#: Prompt/export guard of the pragmatic targets list.
MAX_PRAGMATIC_TARGETS = 3


@dataclass(frozen=True, slots=True)
class VerifiedQuote:
    """A literal sentence of the learner, already checked against the transcript."""

    session_id: str
    utterance_id: str
    quote: str
    session_started_at: str | None
    turn_index: int
    duration_ms: int | None
    audio_s3_uri: str | None

    def as_ref(self, *, error_node_id: str, card_id: str | None = None) -> EvidenceRefOut:
        return EvidenceRefOut(
            session_id=self.session_id,
            utterance_id=self.utterance_id,
            quote=self.quote,
            session_started_at=self.session_started_at,
            turn_index=self.turn_index,
            error_node_id=error_node_id,
            card_id=card_id,
        )


@dataclass(frozen=True, slots=True)
class DossierEvidence:
    """Everything the dossier may claim, already linked to its source rows."""

    period: DossierPeriod
    learner: LearnerProfile
    fossils: tuple[FossilErrorOut, ...]
    clips: tuple[AudioClipOut, ...]
    pronunciation: PronunciationOut
    fluency: FluencyOut
    pragmatic_targets: tuple[PragmaticTargetOut, ...]
    themes: tuple[str, ...]
    taxonomy: Mapping[str, Any]
    activities: Mapping[str, Any]
    session_count: int
    learner_turns: int
    words: int


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return as_utc(value).isoformat().replace("+00:00", "Z")


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def persistence_days(first_seen_at: datetime, last_seen_at: datetime, now: datetime) -> int:
    """Days between the first and the last observation (0 for a one-off error)."""
    first = as_utc(first_seen_at)
    last = as_utc(last_seen_at)
    return max(0, (last - first).days)


def persistence_score(recurrence_count: int, days: int) -> float:
    """Rank of a fossilised error: **recurrence × time** (§7 T7.5).

    A pattern seen four times over three weeks outranks one seen six times in a
    single session, which is exactly "persistente" for a human tutor: it is the
    pattern that survived practice, not the one that appeared once.
    """
    return round(max(0, int(recurrence_count)) * (1.0 + max(0, int(days))), 2)


def _clip_audio(
    quotes: Sequence[VerifiedQuote],
    *,
    limit: int,
) -> list[VerifiedQuote]:
    """The first ``limit`` distinct utterances that have stored audio (order kept)."""
    selected: list[VerifiedQuote] = []
    seen: set[str] = set()
    for quote in quotes:
        if limit <= 0 or len(selected) >= limit:
            break
        if not quote.audio_s3_uri or quote.utterance_id in seen:
            continue
        seen.add(quote.utterance_id)
        selected.append(quote)
    return selected


async def _load_audio_url(uri: str) -> str | None:
    """Sign one stored excerpt through T3.4's store; a failure is ``None``."""
    try:
        from app.ext.verbatim.storage import get_audio_store

        return await get_audio_store().signed_url(uri)
    except Exception:  # noqa: BLE001 - a missing URL must not break the dossier
        logger.warning("could not sign the dossier clip %s", uri, exc_info=True)
        return None


def _pronunciation(
    rows: Sequence[Utterance],
    *,
    session_of: Mapping[str, str],
    limit: int,
) -> PronunciationOut:
    """Measured CAPT evidence of the period, only what the platform measured (P3)."""
    measured = acoustic_evidence.load_acoustic_evidence(list(rows))
    if not measured:
        return PronunciationOut(measured=False)
    findings: list[PronunciationFindingOut] = []
    overall_values: dict[str, dict[str, list[float]]] = {}
    for entry in measured:
        for key, value in entry.overall.items():
            number = _float(value)
            if number is not None:
                overall_values.setdefault(entry.engine, {}).setdefault(key, []).append(number)
        for deviation in entry.deviations:
            findings.append(
                PronunciationFindingOut(
                    taxonomy=deviation.taxonomy,
                    word=deviation.word,
                    expected_ipa=deviation.expected_ipa,
                    heard_ipa=deviation.heard_ipa,
                    score=round(float(deviation.score), 2),
                    engine=entry.engine,
                    utterance_id=entry.utterance_id,
                    session_id=session_of.get(entry.utterance_id),
                )
            )
    findings.sort(
        key=lambda item: (item.score, item.taxonomy, item.word, item.utterance_id, item.engine)
    )
    overall = {
        engine: {key: round(median(values), 2) for key, values in sorted(keys.items())}
        for engine, keys in sorted(overall_values.items())
    }
    return PronunciationOut(
        measured=True,
        engines=sorted({entry.engine for entry in measured}),
        measured_turns=len({entry.utterance_id for entry in measured}),
        findings=findings[: max(0, int(limit))],
        overall=overall,
    )


def _fluency(
    rows: Sequence[Utterance],
    snapshots: Sequence[CefrSnapshot],
    *,
    session_count: int,
) -> FluencyOut:
    """The week's measured metrics plus the snapshot trend (never a projected slope)."""
    metrics = compute_fluency_metrics(list(rows))
    words = sum(len(str(getattr(row, "transcript_verbatim", "") or "").split()) for row in rows)
    week = FluencyWeekOut(
        sessions=max(0, session_count),
        learner_turns=len(rows),
        words=words,
        wpm=_float(metrics.get("wpm")),
        fillers_per_100w=_float(metrics.get("fillers_per_100w")),
        mean_length_run=_float(metrics.get("mean_length_run")),
        long_pauses=int(metrics.get("long_pauses") or 0),
    )
    points = [
        FluencyPointOut(
            week_start=snapshot.week_start.isoformat(),
            wpm=_float(snapshot.wpm),
            fillers_per_100w=_float(snapshot.filler_rate_per_100w),
            mean_length_run=_float(snapshot.mean_length_run),
            cefr_fluency=snapshot.cefr_fluency,
        )
        for snapshot in snapshots
    ]
    direction, delta = _trend(points)
    return FluencyOut(week=week, points=points, direction=direction, delta=delta)


TrendDirection = Literal["improving", "stable", "worsening", "insufficient_data"]


def _trend(points: Sequence[FluencyPointOut]) -> tuple[TrendDirection, dict[str, float]]:
    """First → last movement of the snapshots; a slope needs two points."""
    if len(points) < 2:
        return "insufficient_data", {}
    first, last = points[0], points[-1]
    delta: dict[str, float] = {}
    if first.wpm is not None and last.wpm is not None:
        delta["wpm"] = round(last.wpm - first.wpm, 2)
    if first.fillers_per_100w is not None and last.fillers_per_100w is not None:
        delta["fillers_per_100w"] = round(last.fillers_per_100w - first.fillers_per_100w, 2)
    if first.mean_length_run is not None and last.mean_length_run is not None:
        delta["mean_length_run"] = round(last.mean_length_run - first.mean_length_run, 2)
    wpm_delta = delta.get("wpm")
    filler_delta = delta.get("fillers_per_100w")
    if wpm_delta is None and filler_delta is None:
        return "insufficient_data", delta
    improving = (wpm_delta is not None and wpm_delta >= WPM_TREND_THRESHOLD) or (
        filler_delta is not None and filler_delta <= -FILLER_TREND_THRESHOLD
    )
    worsening = (wpm_delta is not None and wpm_delta <= -WPM_TREND_THRESHOLD) or (
        filler_delta is not None and filler_delta >= FILLER_TREND_THRESHOLD
    )
    if improving and not worsening:
        return "improving", delta
    if worsening and not improving:
        return "worsening", delta
    return "stable", delta


async def _load_error_nodes(session: AsyncSession, user_id: int) -> list[ErrorNode]:
    statement = select(ErrorNode).where(ErrorNode.user_id == user_id)
    return list((await session.execute(statement)).scalars().all())


def _rank_nodes(
    nodes: Sequence[ErrorNode], *, now: datetime, threshold: float, limit: int
) -> list[tuple[ErrorNode, int, float]]:
    """The ``limit`` weakest, most persistent nodes (recurrence × time)."""
    ranked: list[tuple[ErrorNode, int, float]] = []
    for node in nodes:
        mastery = float(node.ewma_mastery or 0.0)
        if mastery > threshold:
            continue  # mastered: not a weakness any more (T6.3)
        days = persistence_days(node.first_seen_at, node.last_seen_at, now)
        ranked.append((node, days, persistence_score(int(node.recurrence_count), days)))
    ranked.sort(
        key=lambda item: (
            -item[2],
            -as_utc(item[0].last_seen_at).timestamp(),
            str(item[0].id),
        )
    )
    return ranked[: max(0, int(limit))]


async def _load_insights(
    session: AsyncSession, user_id: int
) -> list[tuple[SessionInsight, VoiceSession]]:
    statement = (
        select(SessionInsight, VoiceSession)
        .join(VoiceSession, SessionInsight.session_id == VoiceSession.id)
        .where(VoiceSession.user_id == user_id)
        .order_by(SessionInsight.created_at.desc(), SessionInsight.version.desc())
    )
    return [(row[0], row[1]) for row in (await session.execute(statement)).all()]


async def _load_utterance_map(
    session: AsyncSession, user_id: int, utterance_ids: Sequence[str]
) -> tuple[dict[str, Utterance], dict[str, VoiceSession]]:
    """Fetch the citable learner utterances of a set of insight citations.

    Returns the utterances and the sessions they really belong to: the dossier
    always links a claim to the session/turn of the utterance, even if a persisted
    document cited an id that was later reused or moved.
    """
    identifiers: list[uuid.UUID] = []
    for raw in utterance_ids:
        try:
            identifiers.append(uuid.UUID(str(raw)))
        except (TypeError, ValueError):
            continue
    if not identifiers:
        return {}, {}
    statement = select(Utterance).where(
        Utterance.id.in_(identifiers),
        Utterance.user_id == user_id,
        Utterance.speaker == "learner",
    )
    rows = (await session.execute(statement)).scalars().all()
    by_id = {str(row.id): row for row in rows}
    session_ids = {row.session_id for row in rows}
    sessions: dict[str, VoiceSession] = {}
    if session_ids:
        voice_statement = select(VoiceSession).where(
            VoiceSession.id.in_(session_ids), VoiceSession.user_id == user_id
        )
        for voice in (await session.execute(voice_statement)).scalars().all():
            sessions[str(voice.id)] = voice
    return by_id, sessions


def _verified_quotes(
    insights: Sequence[tuple[SessionInsight, VoiceSession]],
    *,
    node_ids: Mapping[str, int],
    utterances: Mapping[str, Utterance],
    sessions: Mapping[str, VoiceSession],
    quote_max_chars: int,
) -> dict[str, list[VerifiedQuote]]:
    """Quote the persisted documents literally, then re-check every substring."""
    found: dict[str, list[VerifiedQuote]] = {node_id: [] for node_id in node_ids}
    seen: dict[str, set[tuple[str, str]]] = {node_id: set() for node_id in node_ids}
    for insight, _voice in insights:
        document = insight.insights_json if isinstance(insight.insights_json, Mapping) else {}
        patterns = document.get("error_patterns")
        if not isinstance(patterns, list):
            continue
        for pattern in patterns:
            if not isinstance(pattern, Mapping):
                continue
            matched = str(pattern.get("matched_error_node_id") or "")
            if matched not in found:
                continue
            evidence = pattern.get("evidence")
            if not isinstance(evidence, list):
                continue
            for item in evidence:
                if not isinstance(item, Mapping):
                    continue
                utterance_id = str(item.get("utterance_id") or "")
                quote = str(item.get("quote") or "").strip()
                row = utterances.get(utterance_id)
                if row is None or not quote or len(quote) > quote_max_chars:
                    continue
                if not quote_in(quote, str(row.transcript_verbatim or "")):
                    logger.warning(
                        "dossier: dropping quote of utterance %s that is not a verbatim substring",
                        utterance_id,
                    )
                    continue
                fingerprint = (utterance_id, normalise_text(quote))
                if fingerprint in seen[matched]:
                    continue
                seen[matched].add(fingerprint)
                owning_session = str(row.session_id)
                started = sessions.get(owning_session)
                found[matched].append(
                    VerifiedQuote(
                        session_id=owning_session,
                        utterance_id=utterance_id,
                        quote=quote,
                        session_started_at=_iso(started.started_at) if started else None,
                        turn_index=int(row.turn_index),
                        duration_ms=row.duration_ms,
                        audio_s3_uri=row.audio_s3_uri,
                    )
                )
    for quotes in found.values():
        quotes.sort(
            key=lambda item: (item.session_started_at or "", -item.turn_index), reverse=True
        )
    return found


def _pragmatic_targets(
    fossils: Sequence[FossilErrorOut],
    insights: Sequence[tuple[SessionInsight, VoiceSession]],
    *,
    period: DossierPeriod,
    utterances: Mapping[str, Utterance],
    sessions: Mapping[str, VoiceSession],
) -> tuple[PragmaticTargetOut, ...]:
    """Pragmatic targets from the hedging nodes and the period's ``pragmatic_note``."""
    targets: list[PragmaticTargetOut] = []
    seen: set[str] = set()
    for fossil in fossils:
        if fossil.taxonomy != "pragmatic_hedging" or fossil.pattern_key in seen:
            continue
        target = fossil.example_right or fossil.description
        targets.append(
            PragmaticTargetOut(
                taxonomy=fossil.taxonomy,
                pattern_key=fossil.pattern_key,
                target_pt=target,
                error_node_id=fossil.error_node_id,
                evidence=list(fossil.evidence),
            )
        )
        seen.add(fossil.pattern_key)
    for insight, voice in insights:
        started = as_utc(voice.started_at)
        if not (period.start_at <= started < period.end_at):
            continue
        document = insight.insights_json if isinstance(insight.insights_json, Mapping) else {}
        note = document.get("pragmatic_note")
        if not isinstance(note, Mapping):
            continue
        suggestion = str(note.get("suggestion") or "").strip()
        situation = str(note.get("situation") or "").strip()
        if not suggestion:
            continue
        pattern_key = normalise_text(f"{situation} {suggestion}")[:64] or "pragmatic_note"
        if pattern_key in seen:
            continue
        evidence: list[EvidenceRefOut] = []
        for utterance_id in note.get("evidence") or ():
            row = utterances.get(str(utterance_id))
            if row is None:
                continue
            owning_session = str(row.session_id)
            owner = sessions.get(owning_session)
            evidence.append(
                EvidenceRefOut(
                    session_id=owning_session,
                    utterance_id=str(row.id),
                    quote=str(row.transcript_verbatim or "")[:400],
                    session_started_at=_iso(owner.started_at) if owner else None,
                    turn_index=int(row.turn_index),
                )
            )
        targets.append(
            PragmaticTargetOut(
                taxonomy="pragmatic_hedging",
                pattern_key=pattern_key,
                target_pt=suggestion,
                evidence=evidence,
            )
        )
        seen.add(pattern_key)
        if len(targets) >= MAX_PRAGMATIC_TARGETS:
            break
    return tuple(targets[:MAX_PRAGMATIC_TARGETS])


def _themes(cards: Sequence[SpokenCard], *, learner: LearnerProfile) -> tuple[str, ...]:
    """The learner's own recent themes: the tags of their spoken cards."""
    counts: dict[str, int] = {}
    for card in cards:
        for tag in card.tags or []:
            name = str(tag).strip()
            if name:
                counts[name] = counts.get(name, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    themes = [name for name, _ in ordered[:3]]
    if not themes and learner.professional_domain:
        themes = [learner.professional_domain]
    return tuple(themes)


async def collect_evidence(
    session: AsyncSession,
    user_id: int,
    period: DossierPeriod,
    *,
    config: DossierConfig,
    learner: LearnerProfile | None = None,
    now: datetime | None = None,
    audio_url: AudioUrlResolver | None = None,
) -> DossierEvidence:
    """Read one period of the learner's memory into the dossier evidence.

    The function never writes and never calls a paid provider.  The optional
    ``audio_url`` resolver is the only external effect, and it is injectable so the
    suite can assert the clips without an object store.
    """
    moment = now or utcnow()
    profile = learner or LearnerProfile()
    threshold = mastered_threshold()

    nodes = await _load_error_nodes(session, user_id)
    ranked = _rank_nodes(nodes, now=moment, threshold=threshold, limit=config.top_errors)
    node_ids = {str(node.id): rank for rank, (node, _days, _score) in enumerate(ranked, 1)}

    insights = await _load_insights(session, user_id)
    citation_ids: list[str] = []
    for insight, _voice in insights:
        document = insight.insights_json if isinstance(insight.insights_json, Mapping) else {}
        for pattern in document.get("error_patterns") or ():
            if not isinstance(pattern, Mapping):
                continue
            for item in pattern.get("evidence") or ():
                if isinstance(item, Mapping):
                    citation_ids.append(str(item.get("utterance_id") or ""))
        note = document.get("pragmatic_note")
        if isinstance(note, Mapping):
            citation_ids.extend(str(value) for value in (note.get("evidence") or ()))
    utterances, cited_sessions = await _load_utterance_map(session, user_id, citation_ids)
    verified = _verified_quotes(
        insights,
        node_ids=node_ids,
        utterances=utterances,
        sessions=cited_sessions,
        quote_max_chars=config.quote_max_chars,
    )

    fossils: list[FossilErrorOut] = []
    clip_quotes: list[VerifiedQuote] = []
    for node, days, score in ranked:
        node_id = str(node.id)
        quotes = verified.get(node_id, [])[: config.quotes_per_pattern]
        clip_quotes.extend(quotes)
        fossils.append(
            FossilErrorOut(
                rank=node_ids[node_id],
                error_node_id=node_id,
                taxonomy=str(node.taxonomy),
                pattern_key=str(node.pattern_key),
                description=str(node.description),
                recurrence_count=int(node.recurrence_count),
                ewma_mastery=round(float(node.ewma_mastery or 0.0), 3),
                first_seen_at=_iso(node.first_seen_at),
                last_seen_at=_iso(node.last_seen_at),
                persistence_days=days,
                score=score,
                example_right=node.example_right or None,
                evidence=[quote.as_ref(error_node_id=node_id) for quote in quotes],
            )
        )

    chosen = _clip_audio(clip_quotes, limit=config.clips)
    resolver = audio_url or _load_audio_url
    clips: list[AudioClipOut] = []
    for index, quote in enumerate(chosen, 1):
        url = await resolver(quote.audio_s3_uri or "")
        clips.append(
            AudioClipOut(
                clip_id=index,
                session_id=quote.session_id,
                utterance_id=quote.utterance_id,
                quote=quote.quote,
                duration_ms=quote.duration_ms,
                audio_url=url,
            )
        )

    session_statement = select(VoiceSession).where(
        VoiceSession.user_id == user_id,
        VoiceSession.started_at >= period.start_at,
        VoiceSession.started_at < period.end_at,
    )
    period_sessions = list((await session.execute(session_statement)).scalars().all())
    turn_statement = (
        select(Utterance)
        .join(VoiceSession, Utterance.session_id == VoiceSession.id)
        .where(
            VoiceSession.user_id == user_id,
            VoiceSession.started_at >= period.start_at,
            VoiceSession.started_at < period.end_at,
            Utterance.speaker == "learner",
        )
        .order_by(Utterance.created_at.asc())
    )
    period_turns = list((await session.execute(turn_statement)).scalars().all())
    session_of = {str(row.id): str(row.session_id) for row in period_turns}

    snapshot_statement = (
        select(CefrSnapshot)
        .where(CefrSnapshot.user_id == user_id)
        .order_by(CefrSnapshot.week_start.desc())
        .limit(config.trend_weeks)
    )
    snapshots = list((await session.execute(snapshot_statement)).scalars().all())
    snapshots.reverse()
    fluency = _fluency(period_turns, snapshots, session_count=len(period_sessions))

    cards_statement = (
        select(SpokenCard)
        .where(SpokenCard.user_id == user_id)
        .order_by(SpokenCard.created_at.desc())
        .limit(60)
    )
    cards = list((await session.execute(cards_statement)).scalars().all())
    keys = ext_config.taxonomy_keys()
    raw_taxonomy = keys.get("taxonomy")
    raw_activities = keys.get("activities")
    taxonomy = dict(raw_taxonomy) if isinstance(raw_taxonomy, Mapping) else {}
    activities = dict(raw_activities) if isinstance(raw_activities, Mapping) else {}

    return DossierEvidence(
        period=period,
        learner=profile,
        fossils=tuple(fossils),
        clips=tuple(clips),
        pronunciation=_pronunciation(
            period_turns, session_of=session_of, limit=config.pronunciation_findings
        ),
        fluency=fluency,
        pragmatic_targets=_pragmatic_targets(
            fossils,
            insights,
            period=period,
            utterances=utterances,
            sessions=cited_sessions,
        ),
        themes=_themes(cards, learner=profile),
        taxonomy=taxonomy,
        activities=activities,
        session_count=len(period_sessions),
        learner_turns=len(period_turns),
        words=sum(len(str(row.transcript_verbatim or "").split()) for row in period_turns),
    )


__all__ = [
    "DossierEvidence",
    "VerifiedQuote",
    "collect_evidence",
    "persistence_days",
    "persistence_score",
]
