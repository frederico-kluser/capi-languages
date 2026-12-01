"""``/api/ext/sessions*`` — start and end a voice session (ROADMAP T3.3, §3.4, §3.7).

Steps 1 and 7 of the voice turn of §3.4 live here:

1. ``POST /api/ext/sessions`` creates the ``ep.voice_sessions`` row, mints the
   LiveKit access token of the room ``ep-<session_id>`` and dispatches the Agent
   Worker (``us-east``, §2.4) to that room;
2. ``POST /api/ext/sessions/{id}/end`` stamps ``ended_at`` and publishes
   ``session.ended`` (key = ``session_id``), which Track 3 consumes.

The token is signed **locally**, with the standard library only, following the
LiveKit ``AccessToken`` JWT spec (``iss`` = API key, ``sub`` = identity,
``video`` = grants).  The SDK is not used on purpose: the backend does not need
``livekit-api`` to sign, and the claims become testable without a network or a
room (T3.3 acceptance).

No paid provider is contacted here.  The only external call is the agent
dispatch to LiveKit Cloud, made with ``httpx`` and an injectable transport so the
suite asserts the wire contract offline (see ``test_sessions_api.py``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.api.deps import CurrentUser, current_user
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import Utterance, VoiceSession
from app.ext.db.session import session_scope
from app.ext.events.bus import get_bus
from app.ext.reinjection import remember_session_plan

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:sessions"])

#: Room name of §3.4 step 1: ``ep-<session_id>``.
ROOM_PREFIX = "ep-"

#: LiveKit Twirp endpoint that sends a worker to a room (explicit dispatch).
DISPATCH_PATH = "/twirp/livekit.AgentDispatchService/CreateDispatch"

#: Default lifetime of the learner's access token, in seconds (1 h).
DEFAULT_TOKEN_TTL_S = 3600

#: Default agent name of the deployed worker (``infra/livekit/agent.yaml``).
DEFAULT_AGENT_NAME = "ep-voice-engine"

#: Grants of a learner joining a room: publish the mic, subscribe, send data.
DEFAULT_VIDEO_GRANTS: dict[str, Any] = {
    "roomJoin": True,
    "canPublish": True,
    "canSubscribe": True,
    "canPublishData": True,
    "canPublishSources": ["microphone"],
    "hidden": False,
}

Kind = Literal["conversation", "roleplay", "four_three_two"]
Engine = Literal["cascade", "realtime"]

#: ``422`` (RFC 9110 "Unprocessable Content"); spelled as a number so the code
#: does not depend on which of the two Starlette names is available.
UNPROCESSABLE_STATUS = 422


class LiveKitConfigurationError(RuntimeError):
    """``LIVEKIT_*`` is incomplete: no room can be offered."""


class LiveKitTokenError(ValueError):
    """A token could not be signed or verified against the LiveKit spec."""


class LiveKitDispatchError(RuntimeError):
    """LiveKit Cloud refused (or could not be reached for) the agent dispatch."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


# --------------------------------------------------------------------------- #
# JWT (HS256, LiveKit AccessToken spec) — stdlib only, so it is testable here
# --------------------------------------------------------------------------- #
def _b64url(raw: bytes) -> str:
    """URL-safe base64 without padding (JWT encoding)."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    """Inverse of :func:`_b64url` (accepts padded and unpadded input)."""
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _json_segment(payload: Mapping[str, Any]) -> str:
    return _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))


def _signature(signing_input: str, secret: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()


def mint_access_token(
    *,
    api_key: str,
    api_secret: str,
    identity: str | None = None,
    room: str | None = None,
    grants: Mapping[str, Any] | None = None,
    name: str | None = None,
    metadata: str | None = None,
    ttl_s: int = DEFAULT_TOKEN_TTL_S,
    now: datetime | None = None,
) -> str:
    """Sign a LiveKit access token (HS256) for ``identity`` in ``room``.

    ``identity=None`` produces a **server** token (the dispatch call of
    :func:`dispatch_agent`); the learner token always carries ``sub``/``jti`` so
    LiveKit can attribute the participant.

    ``grants`` defaults to :data:`DEFAULT_VIDEO_GRANTS` when a room is given;
    ``room`` is always merged into the ``video`` grant, which is what scopes the
    token to ``ep-<session_id>`` and nothing else.
    """
    key = (api_key or "").strip()
    secret = (api_secret or "").strip()
    if not key or not secret:
        raise LiveKitTokenError(
            "LIVEKIT_API_KEY and LIVEKIT_API_SECRET are required to mint an access token"
        )
    issued = now or utcnow()
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=UTC)
    issued_at = int(issued.timestamp())
    ttl = max(int(ttl_s), 1)

    claims: dict[str, Any] = {"exp": issued_at + ttl, "iss": key, "nbf": issued_at}
    video: dict[str, Any] = dict(grants if grants is not None else DEFAULT_VIDEO_GRANTS)
    if room:
        video["room"] = room
    if video:
        claims["video"] = video
    if identity:
        claims["sub"] = identity
        claims["jti"] = identity
        claims["name"] = name or identity
        claims["kind"] = "standard"
    if metadata:
        claims["metadata"] = metadata

    signing_input = f"{_json_segment({'alg': 'HS256', 'typ': 'JWT'})}.{_json_segment(claims)}"
    return f"{signing_input}.{_b64url(_signature(signing_input, secret))}"


def verify_access_token(token: str, api_secret: str) -> dict[str, Any]:
    """Verify the HS256 signature of ``token`` and return its claims.

    Used by the tests (and available to the worker) to prove that the token the
    backend hands to the browser really is a LiveKit token signed with the
    shared secret.  Expiry is reported, not enforced: a caller that needs it
    compares ``exp`` with its own clock.
    """
    parts = str(token or "").split(".")
    if len(parts) != 3 or not all(parts):
        raise LiveKitTokenError("a LiveKit token must have three dot-separated segments")
    try:
        header = json.loads(_b64url_decode(parts[0]))
    except (ValueError, json.JSONDecodeError) as error:
        raise LiveKitTokenError("the token header is not valid JSON") from error
    if str(header.get("alg", "")) != "HS256":
        raise LiveKitTokenError(f"unsupported token algorithm {header.get('alg')!r}")
    expected = _signature(f"{parts[0]}.{parts[1]}", api_secret)
    given = _b64url_decode(parts[2])
    if not hmac.compare_digest(expected, given):
        raise LiveKitTokenError("the token signature does not match LIVEKIT_API_SECRET")
    try:
        claims = json.loads(_b64url_decode(parts[1]))
    except (ValueError, json.JSONDecodeError) as error:  # pragma: no cover - defensive
        raise LiveKitTokenError("the token claims are not valid JSON") from error
    if not isinstance(claims, dict):  # pragma: no cover - defensive
        raise LiveKitTokenError("the token claims must be a JSON object")
    return claims


def room_name(session_id: uuid.UUID | str) -> str:
    """Room of a voice session (``ep-<session_id>``, §3.4 step 1)."""
    return f"{ROOM_PREFIX}{session_id}"


def participant_identity(user_id: int) -> str:
    """LiveKit identity of the learner: stable per user, never the upstream JWT."""
    return f"user-{int(user_id)}"


def livekit_http_url(url: str) -> str:
    """Translate ``wss://host`` (what the browser needs) into its HTTP API base."""
    value = (url or "").strip().rstrip("/")
    if value.startswith("wss://"):
        return "https://" + value[len("wss://") :]
    if value.startswith("ws://"):
        return "http://" + value[len("ws://") :]
    if value.startswith(("https://", "http://")):
        return value
    raise LiveKitDispatchError(
        f"LIVEKIT_URL must start with ws://, wss://, http:// or https:// — got {url!r}"
    )


def livekit_token_ttl_s() -> int:
    """Access-token lifetime (``LIVEKIT_TOKEN_TTL_S``, default 1 h)."""
    raw = os.environ.get("LIVEKIT_TOKEN_TTL_S", "").strip()
    if not raw:
        return DEFAULT_TOKEN_TTL_S
    try:
        return max(int(raw), 60)
    except ValueError:
        logger.warning("LIVEKIT_TOKEN_TTL_S=%r is not an integer; using %s", raw,
                       DEFAULT_TOKEN_TTL_S)
        return DEFAULT_TOKEN_TTL_S


def agent_name() -> str:
    """Name of the deployed worker; empty string disables explicit dispatch."""
    return os.environ.get("LIVEKIT_AGENT_NAME", DEFAULT_AGENT_NAME).strip()


def livekit_configured(settings: ExtSettings | None = None) -> bool:
    """True when the three ``LIVEKIT_*`` variables are present."""
    cfg = settings or get_settings()
    return bool(cfg.LIVEKIT_URL and cfg.LIVEKIT_API_KEY and cfg.LIVEKIT_API_SECRET)


def require_livekit(settings: ExtSettings | None = None) -> ExtSettings:
    """Return the settings or raise the 503 the client sees without LiveKit."""
    cfg = settings or get_settings()
    if not livekit_configured(cfg):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "LiveKit is not configured: set LIVEKIT_URL, LIVEKIT_API_KEY and "
                "LIVEKIT_API_SECRET (ROADMAP §3.9)"
            ),
        )
    return cfg


# --------------------------------------------------------------------------- #
# Agent dispatch (LiveKit Cloud AgentDispatchService, Twirp over HTTPS)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class DispatchResult:
    """What :func:`dispatch_agent` achieved: dispatched, or deliberately skipped."""

    dispatched: bool
    dispatch_id: str | None = None
    reason: str = ""


def _twirp_detail(response: httpx.Response) -> str:
    """Best-effort ``code``/``msg`` of a Twirp error body."""
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, Mapping):
        code = str(payload.get("code", "")).strip()
        message = str(payload.get("msg", "")).strip()
        if message:
            return f"{code}: {message}" if code else message
    return response.text[:200]


async def dispatch_agent(
    *,
    session_id: uuid.UUID,
    room: str,
    engine: str,
    kind: str,
    agent: str | None = None,
    settings: ExtSettings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> DispatchResult:
    """Send the worker to ``room`` with the session id in the job metadata.

    LiveKit Cloud has no managed agent region in South America (§R1, §2.4): the
    worker runs in ``us-east`` and the client enters through the São Paulo edge,
    so *this* call is the only place that decides where the agent runs.

    With ``agent_name`` empty the dispatch is skipped and the worker relies on
    its own dispatch rule (``infra/livekit/agent.yaml``); the session response
    then reports ``dispatched: false`` with the reason.
    """
    name = agent_name() if agent is None else agent.strip()
    if not name:
        return DispatchResult(
            dispatched=False,
            reason="LIVEKIT_AGENT_NAME is empty: the worker joins through its dispatch rule",
        )
    cfg = settings or get_settings()
    if not livekit_configured(cfg):
        raise LiveKitDispatchError(
            "cannot dispatch an agent without LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET"
        )
    server_token = mint_access_token(
        api_key=cfg.LIVEKIT_API_KEY,
        api_secret=cfg.LIVEKIT_API_SECRET,
        room=room,
        grants={"roomAdmin": True},
        ttl_s=60,
        now=now,
    )
    metadata = json.dumps(
        {"session_id": str(session_id), "engine": engine, "kind": kind},
        separators=(",", ":"),
        sort_keys=True,
    )
    url = f"{livekit_http_url(cfg.LIVEKIT_URL)}{DISPATCH_PATH}"
    body = {"room": room, "agent_name": name, "metadata": metadata}
    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=cfg.EP_HTTP_TIMEOUT_S
        ) as client:
            response = await client.post(
                url,
                json=body,
                headers={"Authorization": f"Bearer {server_token}"},
            )
    except httpx.HTTPError as error:
        raise LiveKitDispatchError(f"could not reach LiveKit at {url}: {error}") from error
    if response.status_code >= 400:
        raise LiveKitDispatchError(
            f"LiveKit refused the dispatch ({response.status_code}): {_twirp_detail(response)}",
            status_code=response.status_code,
        )
    payload = response.json() if response.content else {}
    dispatch_id = str(payload.get("id", "")).strip() if isinstance(payload, Mapping) else ""
    logger.info(
        "dispatched agent %s to room %s (dispatch %s)", name, room, dispatch_id or "?"
    )
    return DispatchResult(dispatched=True, dispatch_id=dispatch_id or None)


# --------------------------------------------------------------------------- #
# Session lifecycle (shared with ``/internal/sessions/{id}/end``)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SessionEndState:
    """Result of ending a session, idempotently."""

    ended_at: datetime
    already_ended: bool


async def load_session(session: AsyncSession, session_id: uuid.UUID) -> VoiceSession:
    """Fetch a voice session or answer 404 (unknown id, unrelated to the caller)."""
    row = await session.get(VoiceSession, session_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown voice session {session_id}"
        )
    return row


async def mark_session_ended(
    session: AsyncSession,
    row: VoiceSession,
    *,
    now: datetime | None = None,
) -> SessionEndState:
    """Stamp ``ended_at`` once and publish ``session.ended`` (idempotent).

    The event is published on every call: the bus deduplicates identical
    ``(event, key, payload)`` deliveries inside its window, so a retried end
    never produces a second ``ep:session.ended`` and a lost first attempt is
    still announced by the retry.
    """
    moment = now or utcnow()
    if row.ended_at is not None:
        state = SessionEndState(ended_at=row.ended_at, already_ended=True)
    else:
        row.ended_at = moment
        await session.flush()
        state = SessionEndState(ended_at=moment, already_ended=False)
    await get_bus().publish(
        "session.ended", str(row.id), {"session_id": str(row.id), "kind": row.kind}
    )
    return state


async def count_turns(session: AsyncSession, session_id: uuid.UUID) -> int:
    """How many ``ep.utterances`` rows the session already has (for the UI)."""
    total = await session.scalar(
        select(func.count()).select_from(Utterance).where(Utterance.session_id == session_id)
    )
    return int(total or 0)


# --------------------------------------------------------------------------- #
# Content validation (personas / scenarios live in content/*.yaml, never here)
# --------------------------------------------------------------------------- #
def known_personas() -> frozenset[str]:
    """Persona ids of ``content/personas.yaml`` (§7 T0.4)."""
    data = ext_config.read_yaml("content/personas.yaml")
    return frozenset(
        str(item["id"]) for item in data.get("personas", []) if isinstance(item, dict) and item.get("id")
    )


def known_scenarios() -> frozenset[str]:
    """Scenario ids of ``content/scenarios/pragmatics.yaml`` (§7 T0.4)."""
    data = ext_config.read_yaml("content/scenarios/pragmatics.yaml")
    return frozenset(
        str(item["id"]) for item in data.get("scenarios", []) if isinstance(item, dict) and item.get("id")
    )


def validate_selection(persona: str | None, scenario: str | None) -> None:
    """Reject a persona/scenario that is not part of the pedagogical content."""
    if persona is not None and persona not in known_personas():
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS,
            detail=f"unknown persona {persona!r}; content/personas.yaml defines the list",
        )
    if scenario is not None and scenario not in known_scenarios():
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS,
            detail=f"unknown scenario {scenario!r}; content/scenarios/pragmatics.yaml defines the list",
        )


# --------------------------------------------------------------------------- #
# DTOs
# --------------------------------------------------------------------------- #
class SessionCreateRequest(BaseModel):
    """What the session panel sends when the learner presses "start"."""

    kind: Kind = "conversation"
    engine: Engine = "cascade"
    persona: str | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_]+$")
    scenario: str | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_]+$")


class SessionCreateResponse(BaseModel):
    """Everything the browser needs to join the room (§3.4 step 1)."""

    session_id: uuid.UUID
    kind: Kind
    engine: Engine
    persona: str | None = None
    scenario: str | None = None
    room: str
    identity: str
    livekit_url: str
    #: HS256 access token; never log it and never persist it.
    token: str = Field(repr=False)
    expires_at: datetime
    dispatched: bool
    dispatch_id: str | None = None
    dispatch_note: str | None = None


class SessionEndResponse(BaseModel):
    """Result of ``POST /sessions/{id}/end``."""

    session_id: uuid.UUID
    ended_at: datetime
    already_ended: bool
    turns: int


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.post(
    "/sessions",
    response_model=SessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_session(
    payload: SessionCreateRequest,
    request: Request,
    user: CurrentUser = Depends(current_user),
) -> SessionCreateResponse:
    """Create ``ep.voice_sessions``, mint the room token and dispatch the worker.

    The order matters: the token is signed and the worker dispatched *before*
    the row is written, so a failure never leaves an open session that nobody
    will ever end.  ``token`` is scoped to the single room ``ep-<session_id>``.
    """
    validate_selection(payload.persona, payload.scenario)
    settings = require_livekit()
    session_id = uuid.uuid4()
    room = room_name(session_id)
    identity = participant_identity(user.id)
    issued = utcnow()
    ttl = livekit_token_ttl_s()
    token = mint_access_token(
        api_key=settings.LIVEKIT_API_KEY,
        api_secret=settings.LIVEKIT_API_SECRET,
        identity=identity,
        room=room,
        ttl_s=ttl,
        now=issued,
    )
    try:
        dispatch = await dispatch_agent(
            session_id=session_id,
            room=room,
            engine=payload.engine,
            kind=payload.kind,
            settings=settings,
            now=issued,
            # The suite injects an httpx.MockTransport through the app state, so
            # the dispatch contract is asserted without a socket (T3.3).
            transport=getattr(request.app.state, "livekit_transport", None),
        )
    except LiveKitDispatchError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error)
        ) from error

    async with session_scope() as db:
        db.add(
            VoiceSession(
                id=session_id,
                user_id=user.id,
                kind=payload.kind,
                engine=payload.engine,
                persona=payload.persona,
                scenario=payload.scenario,
                started_at=issued,
            )
        )
        await db.flush()
        # T4.5: the hidden targets of the session are chosen before it starts and
        # remembered for the turn detector.  Inert while `reinjection` is off.
        await remember_session_plan(db, session_id=session_id, user_id=user.id, now=issued)
    logger.info(
        "voice session %s created (kind=%s engine=%s room=%s dispatched=%s)",
        session_id,
        payload.kind,
        payload.engine,
        room,
        dispatch.dispatched,
    )
    return SessionCreateResponse(
        session_id=session_id,
        kind=payload.kind,
        engine=payload.engine,
        persona=payload.persona,
        scenario=payload.scenario,
        room=room,
        identity=identity,
        livekit_url=settings.LIVEKIT_URL,
        token=token,
        expires_at=issued + timedelta(seconds=ttl),
        dispatched=dispatch.dispatched,
        dispatch_id=dispatch.dispatch_id,
        dispatch_note=dispatch.reason or None,
    )


@router.post("/sessions/{session_id}/end", response_model=SessionEndResponse)
async def end_session(
    session_id: uuid.UUID,
    user: CurrentUser = Depends(current_user),
) -> SessionEndResponse:
    """End the session and emit ``session.ended`` (§3.4 step 7)."""
    async with session_scope() as db:
        row = await load_session(db, session_id)
        if row.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown voice session {session_id}",
            )
        state = await mark_session_ended(db, row)
        turns = await count_turns(db, session_id)
    return SessionEndResponse(
        session_id=session_id,
        ended_at=state.ended_at,
        already_ended=state.already_ended,
        turns=turns,
    )


__all__ = [
    "DEFAULT_AGENT_NAME",
    "DEFAULT_TOKEN_TTL_S",
    "DEFAULT_VIDEO_GRANTS",
    "DISPATCH_PATH",
    "ROOM_PREFIX",
    "DispatchResult",
    "LiveKitConfigurationError",
    "LiveKitDispatchError",
    "LiveKitTokenError",
    "SessionEndState",
    "agent_name",
    "count_turns",
    "create_session",
    "dispatch_agent",
    "end_session",
    "known_personas",
    "known_scenarios",
    "livekit_configured",
    "livekit_http_url",
    "livekit_token_ttl_s",
    "load_session",
    "mark_session_ended",
    "mint_access_token",
    "participant_identity",
    "require_livekit",
    "room_name",
    "router",
    "validate_selection",
    "verify_access_token",
]
