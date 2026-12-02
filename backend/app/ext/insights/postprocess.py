"""Idempotent post-processing of a ``SessionInsights`` document (ROADMAP §4, T3.5).

One call turns the validated document into the product's memory:

``error_nodes``
    Upserted per **taxonomy**, deduplicated by similarity inside it: the pattern the
    model linked (``matched_error_node_id``), then the exact ``pattern_key``, then
    the nearest node whose cosine similarity is at least
    ``flags.yaml['insights']['dedup_similarity']`` (§3.6). The comparison uses the
    pgvector column and its SQL ``<=>`` operator on PostgreSQL, and the same cosine
    in Python on SQLite (and whenever pgvector is unavailable), so both dialects
    agree. A match increments ``recurrence_count``, refreshes ``last_seen_at`` and
    pulls ``ewma_mastery`` down; a new pattern creates a node with the embedding.

``spoken_cards``
    Created with a brand-new FSRS-6 state (``app.ext.srs.cards.new_card``) and the
    canonical ``desired_retention``; the reference audio comes from T3.4
    (:func:`app.ext.tts.service.generate_card_audio`) and a TTS outage never fails
    the insights. Cards are ``proposed`` until the learner accepts them (T4.4).

``activities``
    Created with the strand of ``content/taxonomy/keys.yaml['activities']`` — the
    canonical taxonomy→activity map, never a guess.

``session_insights``
    One row per ``(session_id, version)`` with the document validated against
    ``content/schemas/session_insights.json`` (version 1 = text only, T6.3 adds 2).

``insights.ready`` / ``card.created``
    Published after the commit, best effort (the database is the source of truth).
    The bus deduplicates ``(event, key, payload)``, so re-publishing on a reprocess
    adds no second message.

**Idempotency.** The ``(session_id, version)`` row is the marker: a session is
synthesized once per version, so a reprocess never counts a recurrence twice, and
cards/activities are matched by their natural key inside the session (normalised
``target_sentence``; ``(type, title)``). Reprocessing is therefore an upsert: the
same ids come back and nothing is duplicated.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import Activity, ErrorNode, SessionInsight, SpokenCard
from app.ext.events.bus import get_bus
from app.ext.insights.contracts import insight_limits
from app.ext.insights.errors import (
    InsightsConfigError,
    InsightsEvidenceError,
    InsightsSynthesisError,
)
from app.ext.insights.evidence import EvidenceBundle, cosine_similarity, normalise_text
from app.ext.insights.llm import default_router
from app.ext.insights.mastery import (
    DEFAULT_MASTERY_ALPHA,
    mastery_alpha,
    observe_failure,
)
from app.ext.insights.synthesizer import SynthesisOutcome
from app.ext.srs.cards import new_card, serialise_state
from app.ext.srs.scheduler import load_srs_config

logger = logging.getLogger(__name__)

#: Version of the synthesized document: 1 = text only (T3.5), 2 = multimodal (T6.3).
INSIGHTS_VERSION = 1

#: Second version of the document: verbatim + acoustic evidence (T6.3).
INSIGHTS_VERSION_V2 = 2

#: Event of ``packages/contracts/events.yaml`` whose producer is ``insights`` (§3.7).
INSIGHTS_READY_EVENT = "insights.ready"

#: Event of every new spoken card (producers ``insights``/``mining``/``human``).
CARD_CREATED_EVENT = "card.created"

#: ``ep.spoken_cards.source`` of a card produced by the synthesizer (§3.5).
CARD_SOURCE = "insight"

#: ``ep.spoken_cards.source`` of a card produced from a human conversation (T7.5).
CARD_SOURCE_HUMAN = "human_session"

#: How an audio provider is injected (tests pass a fake, production uses T3.4).
AudioGenerator = Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any]]]


def card_source(evidence: EvidenceBundle) -> str:
    """Source tag of the cards of one synthesis (§3.5: ``insight`` vs ``human_session``).

    A session created from a human conversation (``kind='human_upload'``, T7.5) is
    reported in the graph as ``human_session`` so the dossier and the tutor can tell
    which cards came from the real-world conversation rather than from the app's
    tutor.
    """
    return CARD_SOURCE_HUMAN if evidence.kind == "human_upload" else CARD_SOURCE


async def generate_card_audio(card: Mapping[str, Any]) -> Mapping[str, Any]:
    """Reference audio through T3.4 (lazy import keeps this package independent)."""
    from app.ext.tts.service import generate_card_audio as tts_generate

    return await tts_generate(card)


@dataclass(frozen=True, slots=True)
class ApplyResult:
    """What one post-processing run wrote (and what it reused)."""

    session_id: uuid.UUID
    insight_id: uuid.UUID
    version: int
    model: str
    error_node_ids: tuple[uuid.UUID, ...] = ()
    card_ids: tuple[uuid.UUID, ...] = ()
    activity_ids: tuple[uuid.UUID, ...] = ()
    nodes_created: int = 0
    cards_created: int = 0
    activities_created: int = 0
    reprocessed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": str(self.session_id),
            "insight_id": str(self.insight_id),
            "version": self.version,
            "model": self.model,
            "error_node_ids": [str(value) for value in self.error_node_ids],
            "card_ids": [str(value) for value in self.card_ids],
            "activity_ids": [str(value) for value in self.activity_ids],
            "nodes_created": self.nodes_created,
            "cards_created": self.cards_created,
            "activities_created": self.activities_created,
            "reprocessed": self.reprocessed,
        }


def resolve_version(version: object) -> int:
    """The supported document version (1 = text only, 2 = multimodal)."""
    if isinstance(version, bool) or not isinstance(version, (int, str)):
        raise InsightsSynthesisError(f"insights version {version!r} is not an integer")
    try:
        value = int(version)
    except ValueError as error:
        raise InsightsSynthesisError(f"insights version {version!r} is not an integer") from error
    if value not in (INSIGHTS_VERSION, INSIGHTS_VERSION_V2):
        raise InsightsSynthesisError(
            f"insights version {value} is not supported (1 = v1, 2 = multimodal)"
        )
    return value


def _dialect_name(session: AsyncSession) -> str:
    try:
        bind = session.get_bind()
    except Exception:  # noqa: BLE001 - an unbound session is not PostgreSQL
        return "sqlite"
    return str(getattr(getattr(bind, "dialect", None), "name", "sqlite"))


def _surface(value: Any) -> str:
    """Plain string of a ``StrEnum`` / enum value coming from the generated model."""
    return str(getattr(value, "value", value))


def _pattern_text(pattern: Mapping[str, Any]) -> str:
    return f"{pattern.get('pattern_key')}: {pattern.get('explanation_pt')}"


async def _embed_patterns(
    router: Any | None, patterns: Sequence[Mapping[str, Any]]
) -> list[list[float] | None]:
    """Embed every pattern description in one call; ``None`` when unavailable."""
    if not patterns:
        return []
    texts = [_pattern_text(pattern) for pattern in patterns]
    try:
        vectors = await (router or default_router()).embed(texts)
    except Exception as error:  # noqa: BLE001 - the exact-key match still works
        logger.warning("could not embed the error patterns (%s); skipping similarity", error)
        return [None] * len(patterns)
    if len(vectors) != len(patterns):
        logger.warning(
            "the embeddings profile returned %d vectors for %d patterns",
            len(vectors),
            len(patterns),
        )
        return [None] * len(patterns)
    cleaned: list[list[float] | None] = []
    for vector in vectors:
        try:
            cleaned.append([float(value) for value in vector])
        except (TypeError, ValueError):
            cleaned.append(None)
    return cleaned


def _pgvector_distance(vector: Sequence[float]) -> Any | None:
    """SQL ``cosine_distance`` expression when the column type is pgvector."""
    column = ErrorNode.__table__.c.embedding
    comparator = getattr(column, "cosine_distance", None)
    if comparator is None:  # pragma: no cover - pgvector is installed in CI
        return None
    try:
        return comparator(list(vector))
    except Exception:  # noqa: BLE001 - a non-vector column cannot be compared
        return None


async def nearest_in_taxonomy(
    session: AsyncSession,
    user_id: int,
    taxonomy: str,
    vector: Sequence[float] | None,
    *,
    limit: int = 5,
) -> list[tuple[ErrorNode, float]]:
    """Nearest nodes of the same taxonomy, by cosine similarity (§4.1 dedup)."""
    if not vector:
        return []
    if _dialect_name(session) == "postgresql":
        distance = _pgvector_distance(vector)
        if distance is not None:
            statement = (
                select(ErrorNode, distance.label("distance"))
                .where(
                    ErrorNode.user_id == user_id,
                    ErrorNode.taxonomy == taxonomy,
                    ErrorNode.embedding.is_not(None),
                )
                .order_by(distance)
                .limit(limit)
            )
            rows = (await session.execute(statement)).all()
            return [(row[0], 1.0 - float(row[1])) for row in rows]
    statement = select(ErrorNode).where(
        ErrorNode.user_id == user_id,
        ErrorNode.taxonomy == taxonomy,
        ErrorNode.embedding.is_not(None),
    )
    nodes = list((await session.execute(statement)).scalars().all())
    scored = [
        (node, cosine_similarity(vector, [float(value) for value in (node.embedding or ())]))
        for node in nodes
    ]
    scored.sort(key=lambda item: (-item[1], str(item[0].id)))
    return scored[:limit]


def dedup_similarity() -> float:
    """Cosine threshold above which two patterns of a taxonomy are the same node."""
    configured = (ext_config.flags().get("insights") or {}).get("dedup_similarity")
    if configured is None:
        raise InsightsConfigError(
            "flags.yaml['insights']['dedup_similarity'] is missing; it is canonical in §3.6"
        )
    value = float(configured)
    if not 0.0 < value <= 1.0:
        raise InsightsConfigError(
            f"flags.yaml['insights']['dedup_similarity'] must be in (0, 1], got {value}"
        )
    return value


async def _upsert_node(
    session: AsyncSession,
    *,
    user_id: int,
    pattern: Mapping[str, Any],
    vector: Sequence[float] | None,
    counted: bool,
    instant: Any,
    threshold: float,
) -> tuple[ErrorNode, bool]:
    """Insert or update one error node; returns the row and whether it is new."""
    taxonomy = _surface(pattern.get("taxonomy"))
    pattern_key = str(pattern.get("pattern_key") or "")
    if not pattern_key:
        raise InsightsEvidenceError("an error pattern reached post-processing without key")
    quotes = [
        str(item.get("quote") or "")
        for item in (pattern.get("evidence") or [])
        if str(item.get("quote") or "").strip()
    ]
    node: ErrorNode | None = None
    matched = pattern.get("matched_error_node_id")
    if matched:
        try:
            matched_uuid = uuid.UUID(str(matched))
        except (TypeError, ValueError):
            logger.warning("ignoring matched_error_node_id %r: not a UUID", matched)
            matched_uuid = None
        if matched_uuid is not None:
            candidate = await session.get(ErrorNode, matched_uuid)
            if (
                candidate is not None
                and candidate.user_id == user_id
                and candidate.taxonomy == taxonomy
            ):
                node = candidate
            else:
                logger.warning(
                    "ignoring matched_error_node_id %s: unknown node or another taxonomy",
                    matched_uuid,
                )
    if node is None:
        statement = select(ErrorNode).where(
            ErrorNode.user_id == user_id,
            ErrorNode.taxonomy == taxonomy,
            ErrorNode.pattern_key == pattern_key,
        )
        node = (await session.execute(statement)).scalar_one_or_none()
    if node is None and vector is not None:
        neighbours = await nearest_in_taxonomy(session, user_id, taxonomy, vector, limit=1)
        if neighbours and neighbours[0][1] >= threshold:
            node = neighbours[0][0]
            logger.info(
                "reusing error node %s for %s/%s (cosine %.3f >= %.3f)",
                node.id,
                taxonomy,
                pattern_key,
                neighbours[0][1],
                threshold,
            )
    if node is not None:
        if counted:
            node.recurrence_count = int(node.recurrence_count) + 1
            node.ewma_mastery = observe_failure(
                float(node.ewma_mastery), int(pattern.get("severity") or 1)
            )
            node.last_seen_at = instant
        if node.embedding is None and vector is not None:
            node.embedding = list(vector)
        if not node.example_wrong and quotes:
            node.example_wrong = quotes[0]
        if not node.example_right:
            node.example_right = str(pattern.get("correction") or "") or None
        return node, False
    created = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description=str(pattern.get("explanation_pt") or pattern_key),
        example_wrong=quotes[0] if quotes else None,
        example_right=str(pattern.get("correction") or "") or None,
        recurrence_count=1,
        ewma_mastery=Decimal("0"),
        embedding=list(vector) if vector is not None else None,
        first_seen_at=instant,
        last_seen_at=instant,
    )
    session.add(created)
    await session.flush()
    return created, True


async def _attach_audio(row: SpokenCard, audio: AudioGenerator) -> None:
    """Ask T3.4 for the card audio; a provider failure leaves the URL empty."""
    payload = {
        "id": str(row.id),
        "user_id": row.user_id,
        "target_sentence": row.target_sentence,
        "register_casual": row.register_casual,
        "register_native": row.register_native,
        "register_formal": row.register_formal,
    }
    try:
        result = await audio(payload)
    except Exception:  # noqa: BLE001 - audio is an optional enrichment (§7 T3.4)
        logger.warning("card %s was created without reference audio", row.id, exc_info=True)
        return
    url = (result or {}).get("reference_audio_url")
    if url:
        row.reference_audio_url = str(url)


async def _upsert_cards(
    session: AsyncSession,
    *,
    evidence: EvidenceBundle,
    cards: Sequence[Mapping[str, Any]],
    node_ids: Sequence[uuid.UUID],
    instant: Any,
    audio: AudioGenerator,
) -> tuple[list[uuid.UUID], int]:
    """Upsert the cards of the session; returns their ids and how many were new."""
    session_uuid = uuid.UUID(evidence.session_id)
    source = card_source(evidence)
    statement = select(SpokenCard).where(
        SpokenCard.user_id == evidence.user_id,
        SpokenCard.source == source,
        SpokenCard.source_session_id == session_uuid,
    )
    existing = {
        normalise_text(row.target_sentence): row
        for row in (await session.execute(statement)).scalars().all()
    }
    retention = Decimal(str(load_srs_config().desired_retention))
    ids: list[uuid.UUID] = []
    created = 0
    for card in cards:
        key = normalise_text(str(card.get("target_sentence") or ""))
        reference = card.get("error_pattern_ref")
        node_id = node_ids[int(reference)] if reference is not None else None
        registers = card.get("registers") or {}
        row = existing.get(key)
        if row is None:
            row = SpokenCard(
                id=uuid.uuid4(),
                user_id=evidence.user_id,
                error_node_id=node_id,
                source=source,
                source_session_id=session_uuid,
                prompt_cue=str(card.get("prompt_cue_pt") or ""),
                target_sentence=str(card.get("target_sentence") or ""),
                register_casual=str(registers.get("casual") or ""),
                register_native=str(registers.get("native") or ""),
                register_formal=str(registers.get("formal") or ""),
                target_ipa=str(card.get("target_ipa") or ""),
                pb_trap_tip=str(card.get("pb_trap_tip_pt") or ""),
                tags=[str(tag) for tag in (card.get("tags") or [])],
                status="proposed",
                desired_retention=retention,
            )
            fresh = new_card(row.id, now=instant)
            row.fsrs_state_json = serialise_state(fresh)
            row.due_at = fresh.due
            session.add(row)
            await session.flush()
            await _attach_audio(row, audio)
            existing[key] = row
            created += 1
        else:
            row.error_node_id = node_id
            row.prompt_cue = str(card.get("prompt_cue_pt") or row.prompt_cue)
            row.register_casual = str(registers.get("casual") or "")
            row.register_native = str(registers.get("native") or "")
            row.register_formal = str(registers.get("formal") or "")
            row.target_ipa = str(card.get("target_ipa") or "")
            row.pb_trap_tip = str(card.get("pb_trap_tip_pt") or "")
            row.tags = [str(tag) for tag in (card.get("tags") or [])]
            if not row.reference_audio_url:
                await _attach_audio(row, audio)
        ids.append(row.id)
    return ids, created


def _activity_strand(evidence: EvidenceBundle, activity_type: str) -> str:
    spec = evidence.activity_map.get(activity_type)
    if not isinstance(spec, Mapping) or not spec.get("strand"):
        raise InsightsConfigError(
            f"content/taxonomy/keys.yaml has no strand for activity {activity_type!r}"
        )
    return str(spec["strand"])


async def _upsert_activities(
    session: AsyncSession,
    *,
    evidence: EvidenceBundle,
    activities: Sequence[Mapping[str, Any]],
    node_ids: Sequence[uuid.UUID],
) -> tuple[list[uuid.UUID], int]:
    """Upsert the activities of the session; returns ids and how many were new."""
    session_uuid = uuid.UUID(evidence.session_id)
    statement = select(Activity).where(
        Activity.user_id == evidence.user_id,
        Activity.source_session_id == session_uuid,
    )
    existing = {
        (row.type, normalise_text(row.title)): row
        for row in (await session.execute(statement)).scalars().all()
    }
    ids: list[uuid.UUID] = []
    created = 0
    for activity in activities:
        activity_type = _surface(activity.get("type"))
        title = str(activity.get("title") or "")
        reference = activity.get("error_pattern_ref")
        node_id = node_ids[int(reference)] if reference is not None else None
        key = (activity_type, normalise_text(title))
        row = existing.get(key)
        if row is None:
            row = Activity(
                user_id=evidence.user_id,
                type=activity_type,
                strand=_activity_strand(evidence, activity_type),
                title=title,
                why_pt=str(activity.get("why_pt") or ""),
                payload_json=dict(activity.get("payload") or {}),
                error_node_id=node_id,
                source_session_id=session_uuid,
                estimated_minutes=int(activity.get("estimated_minutes") or 5),
                status="pending",
            )
            session.add(row)
            await session.flush()
            existing[key] = row
            created += 1
        else:
            row.error_node_id = node_id
            row.why_pt = str(activity.get("why_pt") or row.why_pt)
            row.payload_json = dict(activity.get("payload") or {})
            row.estimated_minutes = int(activity.get("estimated_minutes") or 5)
        ids.append(row.id)
    return ids, created


async def _write_insight(
    session: AsyncSession,
    *,
    evidence: EvidenceBundle,
    document: Mapping[str, Any],
    model: str,
    version: int,
) -> tuple[SessionInsight, bool]:
    """Insert or update the ``(session_id, version)`` row; returns it and "inserted"."""
    session_uuid = uuid.UUID(evidence.session_id)
    statement = select(SessionInsight).where(
        SessionInsight.session_id == session_uuid,
        SessionInsight.version == version,
    )
    row = (await session.execute(statement)).scalar_one_or_none()
    if row is None:
        row = SessionInsight(
            session_id=session_uuid,
            version=version,
            model=model or "unknown",
            insights_json=dict(document),
        )
        session.add(row)
        await session.flush()
        return row, True
    row.model = model or row.model
    row.insights_json = dict(document)
    await session.flush()
    return row, False


def _limit(limits: Mapping[str, Any] | None, name: str) -> int:
    resolved = dict(limits) if limits is not None else insight_limits()
    value = resolved[name]
    return int(value[1])


async def apply_insights(
    session: AsyncSession,
    evidence: EvidenceBundle,
    outcome: SynthesisOutcome | Any,
    *,
    router: Any | None = None,
    audio: AudioGenerator | None = None,
    now: Any | None = None,
    limits: Mapping[str, Any] | None = None,
    version: int | None = None,
    commit: bool = True,
    publish: bool = True,
) -> ApplyResult:
    """Upsert the validated document into ``ep`` (ROADMAP §7 T3.5, criterion 2).

    ``commit=False`` leaves the transaction (and the events) to the caller — the
    worker commits first and publishes after, so no consumer ever sees an event for
    a rolled-back session. ``audio`` is the T3.4 injection point; tests pass a fake.

    ``outcome`` is a :class:`SynthesisOutcome` (the worker's validated copy) or the
    generated Pydantic document itself: both expose the contract JSON, and the
    second form keeps the API usable from the eval/reporting paths.

    ``version`` defaults to the version of the evidence bundle: the v2 worker writes
    ``(session_id, 2)`` while the v1 worker keeps writing ``(session_id, 1)`` for the
    same session. Both rows coexist and each is the idempotency marker of its own
    pipeline, so a later v2 synthesis never counts a v1 recurrence twice.
    """
    if not evidence.session_id:
        raise InsightsEvidenceError("the evidence bundle has no session_id")
    document_version = resolve_version(evidence.version if version is None else version)
    if document_version != evidence.version:
        raise InsightsEvidenceError(
            f"the evidence bundle is v{evidence.version} but the document is v{document_version}"
        )
    instant = now if now is not None else utcnow()
    document = contract_document(outcome)
    model_name = contract_model_name(outcome)
    patterns = list(document.get("error_patterns") or [])
    vectors = await _embed_patterns(router, patterns)
    threshold = dedup_similarity()
    prior = (
        await session.execute(
            select(SessionInsight.id).where(
                SessionInsight.session_id == uuid.UUID(evidence.session_id),
                SessionInsight.version == document_version,
            )
        )
    ).scalar_one_or_none()
    counted = prior is None
    node_ids: list[uuid.UUID] = []
    nodes_created = 0
    for index, pattern in enumerate(patterns):
        node, created = await _upsert_node(
            session,
            user_id=evidence.user_id,
            pattern=pattern,
            vector=vectors[index] if index < len(vectors) else None,
            counted=counted,
            instant=instant,
            threshold=threshold,
        )
        node_ids.append(node.id)
        nodes_created += 1 if created else 0
    cards = list(document.get("cards") or [])[: _limit(limits, "cards")]
    activities = list(document.get("activities") or [])[: _limit(limits, "activities")]
    card_ids, cards_created = await _upsert_cards(
        session,
        evidence=evidence,
        cards=cards,
        node_ids=node_ids,
        instant=instant,
        audio=audio or generate_card_audio,
    )
    activity_ids, activities_created = await _upsert_activities(
        session,
        evidence=evidence,
        activities=activities,
        node_ids=node_ids,
    )
    insight, _inserted = await _write_insight(
        session,
        evidence=evidence,
        document=document,
        model=model_name,
        version=document_version,
    )
    result = ApplyResult(
        session_id=uuid.UUID(evidence.session_id),
        insight_id=insight.id,
        version=document_version,
        model=insight.model,
        error_node_ids=tuple(node_ids),
        card_ids=tuple(card_ids),
        activity_ids=tuple(activity_ids),
        nodes_created=nodes_created,
        cards_created=cards_created,
        activities_created=activities_created,
        reprocessed=not counted,
    )
    if commit:
        await session.commit()
        if publish:
            await publish_result(result)
    return result


def contract_document(value: Any) -> dict[str, Any]:
    """The ``session_insights`` JSON of a synthesis outcome or of the model itself."""
    as_json = getattr(value, "as_json", None)
    if callable(as_json):
        return dict(as_json())
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return dict(model_dump(mode="json"))
    if isinstance(value, Mapping):
        return dict(value)
    raise InsightsSynthesisError(
        f"cannot read a session_insights document from {type(value).__name__}"
    )


def contract_model_name(value: Any) -> str:
    """The provider model recorded in ``ep.session_insights.model``."""
    return str(getattr(value, "model", "") or "")


async def publish_result(result: ApplyResult) -> None:
    """Publish ``insights.ready`` and one ``card.created`` per card (§3.7)."""
    await publish_insights_ready(result)
    for card_id in result.card_ids:
        await publish_card_created(card_id)


async def publish_insights_ready(result: ApplyResult) -> str | None:
    """Publish ``insights.ready`` (key ``session_id:version``, §3.7), best effort."""
    return await _publish(
        INSIGHTS_READY_EVENT,
        f"{result.session_id}:{result.version}",
        {"session_id": str(result.session_id), "version": result.version},
    )


async def publish_card_created(card_id: uuid.UUID) -> str | None:
    """Publish ``card.created`` (key ``card_id``, payload ``[card_id]``), best effort."""
    return await _publish(CARD_CREATED_EVENT, str(card_id), {"card_id": str(card_id)})


async def _publish(event: str, key: str, payload: dict[str, Any]) -> str | None:
    try:
        return await get_bus().publish(event, key, payload)
    except Exception as error:  # noqa: BLE001 - the database is already committed
        logger.warning("could not publish %s for %s: %s", event, key, error)
        return None


__all__ = [
    "CARD_CREATED_EVENT",
    "CARD_SOURCE",
    "CARD_SOURCE_HUMAN",
    "DEFAULT_MASTERY_ALPHA",
    "INSIGHTS_READY_EVENT",
    "INSIGHTS_VERSION",
    "INSIGHTS_VERSION_V2",
    "ApplyResult",
    "AudioGenerator",
    "apply_insights",
    "card_source",
    "contract_document",
    "contract_model_name",
    "dedup_similarity",
    "generate_card_audio",
    "mastery_alpha",
    "nearest_in_taxonomy",
    "observe_failure",
    "publish_card_created",
    "publish_insights_ready",
    "publish_result",
    "resolve_version",
]
