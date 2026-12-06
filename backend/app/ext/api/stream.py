"""``/api/ext/sessions/{id}/stream`` — Server-Sent Events (ROADMAP T4.2).

The session screen has three facts that arrive *after* the turn that produced
them, each from a different worker:

* ``verbatim_ready`` — the literal transcript and the fluency metrics (verbatim
  worker, Track 2);
* ``capt_ready`` — the acoustic evidence (CAPT worker, T5.1);
* ``insights_ready`` — the error graph, cards and activities (synthesizer, T3.5).

They are published on the bus of §3.7 and this endpoint fans them out to the
browser as SSE.  Design notes:

* **Per-session filter.**  The bus is process-wide; the endpoint forwards only the
  envelopes whose payload carries this ``session_id``, so a learner never sees a
  turn of another session.
* **Heartbeat.**  A comment line every :data:`HEARTBEAT_S` seconds keeps proxies
  and the browser from closing an idle stream (a session can be quiet for a
  while); it is a comment (``: keep-alive``), never an event.
* **Clean disconnect.**  The queues are unsubscribed in a ``finally`` block and
  the pending waits are cancelled, so a closed tab leaves no listener behind.
* **Enrichment.**  ``verbatim_ready`` is enriched with the stored literal text and
  metrics — the UI must show the transcript *without hygienisation* (T4.2), and
  the bus payload only carries ids by contract.  The loader is injectable and a
  failure degrades to the bare payload: the stream never breaks because a DB read
  failed.
* **Cross-process fan-out.**  ``EventBus.subscribe`` is an in-process listener
  (``app.ext.events.bus``), and the workers run in another container.  With
  ``EP_EVENT_TRANSPORT=redis_streams`` the bridge of ADR-027
  (``app.ext.events.bridge``) consumes the three events with the dedicated
  ``sse_bridge`` group and hands them to the same local listeners through
  ``EventBus.dispatch`` — it never re-publishes.  With the in-memory transport
  the bridge is not installed: the in-process publish is the only path, exactly
  as in the offline suite.

The public route authenticates with the upstream JWT and checks ownership of the
session (another learner's session is a 404, like the rest of ``/api/ext``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.ext.api.deps import CurrentUser, current_user
from app.ext.db.models import Utterance, VoiceSession
from app.ext.db.session import session_scope
from app.ext.events import Envelope, EventBus, get_bus

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:stream"])

#: Bus event → SSE event name, in the order of §3.7's consumers.
CLIENT_EVENTS: dict[str, str] = {
    "utterance.verbatim_ready": "verbatim_ready",
    "utterance.capt_ready": "capt_ready",
    "insights.ready": "insights_ready",
}

#: Seconds between two heartbeat comments.
HEARTBEAT_S = 15.0

#: Signature of the ``verbatim_ready`` enrichment (injectable for the suite).
Loader = Callable[[str], Awaitable[Mapping[str, Any] | None]]


@dataclass(frozen=True, slots=True)
class StreamMessage:
    """One SSE frame: the client event name and its JSON-ready data."""

    event: str
    data: dict[str, Any]
    event_id: str = ""

    def render(self) -> str:
        lines = []
        if self.event_id:
            lines.append(f"id: {self.event_id}")
        lines.append(f"event: {self.event}")
        lines.append(f"data: {_json(self.data)}")
        return "\n".join(lines) + "\n\n"


def _json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


def heartbeat_frame() -> str:
    """A comment line: SSE parsers ignore it, the connection stays open."""
    return ": keep-alive\n\n"


async def verbatim_detail(utterance_id: str) -> Mapping[str, Any] | None:
    """The literal transcript and metrics of one turn (for the session screen).

    ``transcript_verbatim`` is returned **verbatim**: the UI must show ``um/uh``,
    repetitions and false starts (T4.2).  A missing row or a bad id is ``None``.
    """
    try:
        identifier = uuid.UUID(str(utterance_id))
    except (ValueError, AttributeError):
        return None
    async with session_scope() as session:
        # ``populate_existing`` so a session that already saw the row (the same
        # process wrote it, or a test expired it) reads the committed verbatim
        # instead of a stale instance.
        statement = (
            select(Utterance)
            .where(Utterance.id == identifier)
            .execution_options(populate_existing=True)
        )
        row = (await session.execute(statement)).scalar_one_or_none()
        if row is None:
            return None
        return {
            "transcript_verbatim": row.transcript_verbatim,
            "duration_ms": row.duration_ms,
            "filler_count": row.filler_count,
            "wpm": float(row.wpm) if row.wpm is not None else None,
            "articulation_rate": (
                float(row.articulation_rate) if row.articulation_rate is not None else None
            ),
            "mean_length_run": (
                float(row.mean_length_run) if row.mean_length_run is not None else None
            ),
            "long_pause_count": row.long_pause_count,
            "words_json": row.words_json,
        }


def _session_of(envelope: Envelope) -> str:
    return str((envelope.payload or {}).get("session_id", ""))


def to_message(envelope: Envelope, payload: Mapping[str, Any]) -> StreamMessage | None:
    """Translate one bus envelope into the SSE frame of its session (or ``None``)."""
    client_event = CLIENT_EVENTS.get(envelope.event)
    if client_event is None:  # pragma: no cover - the generator subscribes to these only
        return None
    data = {"event": envelope.event, **dict(payload)}
    return StreamMessage(event=client_event, data=data, event_id=envelope.id)


async def event_stream(
    *,
    session_id: uuid.UUID,
    request: Request,
    bus: EventBus,
    heartbeat_s: float = HEARTBEAT_S,
    loader: Loader | None = None,
    max_seconds: float | None = None,
) -> AsyncIterator[str]:
    """Yield the SSE frames of one session until the client goes away.

    ``max_seconds`` bounds the stream for tests and for a deployment that wants
    the browser to reconnect periodically; ``None`` means "until disconnect".
    """
    wanted = str(session_id)
    queues = {name: bus.subscribe(name) for name in CLIENT_EVENTS}
    started = time.monotonic()
    try:
        yield heartbeat_frame()  # flush headers/proxies immediately
        while True:
            if max_seconds is not None and time.monotonic() - started >= max_seconds:
                return
            if await request.is_disconnected():
                logger.debug("SSE client of session %s disconnected", wanted)
                return
            waiters = [asyncio.create_task(queue.get()) for queue in queues.values()]
            done, pending = await asyncio.wait(
                waiters, timeout=heartbeat_s, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if not done:
                yield heartbeat_frame()
                continue
            for name, task in zip(queues, waiters, strict=True):
                if task not in done or task.cancelled():
                    continue
                if task.exception() is not None:  # pragma: no cover - queue.get cannot fail
                    logger.warning("SSE listener failed", exc_info=task.exception())
                    continue
                envelope = task.result()
                if _session_of(envelope) != wanted:
                    logger.debug(
                        "dropping %s of session %s on the stream of %s",
                        name,
                        _session_of(envelope),
                        wanted,
                    )
                    continue
                payload: dict[str, Any] = dict(envelope.payload or {})
                if envelope.event == "utterance.verbatim_ready" and loader is not None:
                    try:
                        detail = await loader(str(payload.get("utterance_id", "")))
                    except Exception:  # noqa: BLE001 - enrichment must not break the stream
                        logger.warning("could not enrich verbatim_ready", exc_info=True)
                        detail = None
                    if detail:
                        payload.update(dict(detail))
                message = to_message(envelope, payload)
                if message is not None:
                    yield message.render()
    finally:
        for name, queue in queues.items():
            bus.unsubscribe(name, queue)
        logger.debug("SSE subscription of session %s closed", wanted)


async def _owned_session(session_id: uuid.UUID, user: CurrentUser) -> VoiceSession:
    """Load a session or answer 404 (unknown id or another learner's session)."""
    async with session_scope() as session:
        row = await session.get(VoiceSession, session_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown voice session {session_id}"
        )
    return row


@router.get("/sessions/{session_id}/stream")
async def session_stream(
    session_id: uuid.UUID,
    request: Request,
    user: CurrentUser = Depends(current_user),
) -> StreamingResponse:
    """SSE with ``verbatim_ready``, ``capt_ready`` and ``insights_ready`` (§3.7).

    One stream per open session screen; it ends when the client disconnects.  The
    session is checked for ownership *before* the stream starts, so a wrong id
    answers 404 instead of an open event source.
    """
    await _owned_session(session_id, user)
    return StreamingResponse(
        event_stream(
            session_id=session_id,
            request=request,
            bus=get_bus(),
            loader=verbatim_detail,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            # Caddy/nginx must not buffer an event stream.
            "X-Accel-Buffering": "no",
        },
    )


__all__ = [
    "CLIENT_EVENTS",
    "HEARTBEAT_S",
    "Loader",
    "StreamMessage",
    "event_stream",
    "heartbeat_frame",
    "session_stream",
    "to_message",
    "verbatim_detail",
]
