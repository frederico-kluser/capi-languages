"""Client of the backend ``/internal`` API (ROADMAP T3.3, T4.2, T5.3, §3.7).

Six calls, all authenticated with ``X-Service-Token``:

* ``GET  /internal/sessions/{id}/context``  → :class:`SessionContext`
* ``POST /internal/sessions/{id}/turns``    → dialogue text + timings
* ``POST /internal/sessions/{id}/end``      → ``session.ended`` (§3.4 step 7)
* ``POST /internal/usage``                  → T2.3 ledger + spans
* ``POST /internal/utterances``             → one learner turn's WAV (T4.2, the
  audio fork): multipart, idempotent on ``(session, turn_index, speaker)``
* ``GET  /internal/sessions/{id}/utterances/{turn_index}`` → the T4.2 verbatim of
  one recorded turn (literal transcript + word timestamps): what the 4/3/2
  protocol reads back to compute its per-round metrics (T5.3)

The HTTP client is injected (``transport=``), so the suite asserts the wire
contract with ``httpx.MockTransport`` and never opens a socket.  Errors are
translated into the typed failures of :mod:`voice_engine.errors`: the worker
must tell "the token is wrong" (never retry) from "the backend is restarting"
(retry) from "the session is over" (stop).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

import httpx

from voice_engine.context import SessionContext
from voice_engine.errors import (
    BackendAuthError,
    BackendError,
    SessionEnded,
    SessionNotFound,
)
from voice_engine.telemetry import TurnSpans, UsageRecord


class VoiceBackend(Protocol):
    """The calls the pipeline needs; fakes implement this in tests."""

    async def get_context(self, session_id: str) -> SessionContext: ...

    async def post_turns(
        self, session_id: str, turns: Sequence[Mapping[str, Any]]
    ) -> Mapping[str, Any]: ...

    async def end_session(self, session_id: str) -> Mapping[str, Any]: ...

    async def post_usage(
        self,
        *,
        session_id: str,
        mode: str,
        records: Sequence[UsageRecord],
        spans: TurnSpans,
        turn_index: int | None = None,
    ) -> Mapping[str, Any]: ...

    async def post_utterance(
        self,
        session_id: str,
        *,
        turn_index: int,
        speaker: str,
        wav: bytes,
        duration_ms: float | None = None,
        content_type: str = "audio/wav",
    ) -> Mapping[str, Any]: ...

    async def get_utterance_verbatim(
        self, session_id: str, turn_index: int, *, speaker: str = "learner"
    ) -> Mapping[str, Any]: ...

    async def aclose(self) -> None: ...


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, Mapping) and "detail" in payload:
        return str(payload["detail"])
    return response.text[:200]


class BackendClient:
    """The real implementation, over HTTPS (or plain HTTP inside the compose net)."""

    def __init__(
        self,
        *,
        base_url: str,
        service_token: str,
        timeout_s: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = (base_url or "").rstrip("/")
        if not self._base_url:
            raise BackendError("EP_BACKEND_INTERNAL_URL is not configured")
        self._token = service_token
        self._timeout_s = timeout_s
        self._transport = transport
        self._client = client
        self._closed = False

    # -- plumbing ------------------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout_s,
                transport=self._transport,
                headers={"X-Service-Token": self._token},
            )
        return self._client

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Mapping[str, Any] | None = None,
        data: Mapping[str, str] | None = None,
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
        params: Mapping[str, str] | None = None,
    ) -> Mapping[str, Any]:
        client = self._http()
        try:
            response = await client.request(
                method, path, json=json, data=data, files=files, params=params
            )
        except httpx.HTTPError as error:
            raise BackendError(f"{method} {path} failed: {error}") from error
        if response.status_code == 401:
            raise BackendAuthError(
                "the backend rejected EP_SERVICE_TOKEN (401); check the shared secret",
                status_code=401,
            )
        if response.status_code == 404:
            raise SessionNotFound(_detail(response), status_code=404)
        if response.status_code == 409:
            raise SessionEnded(_detail(response), status_code=409)
        if response.status_code >= 400:
            raise BackendError(
                f"{method} {path} answered {response.status_code}: {_detail(response)}",
                status_code=response.status_code,
            )
        if not response.content:
            return {}
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise BackendError(f"{method} {path} did not return a JSON object")
        return payload

    # -- API -----------------------------------------------------------------
    async def health(self) -> Mapping[str, Any]:
        """Cheap liveness probe (the worker checks it before joining a room)."""
        return await self._request("GET", "/internal/health")

    async def get_context(self, session_id: str) -> SessionContext:
        payload = await self._request("GET", f"/internal/sessions/{session_id}/context")
        return SessionContext.from_payload(payload)

    async def post_turns(
        self, session_id: str, turns: Sequence[Mapping[str, Any]]
    ) -> Mapping[str, Any]:
        """Persist both sides of a turn (display + timings, never evidence)."""
        return await self._request(
            "POST", f"/internal/sessions/{session_id}/turns", json={"turns": list(turns)}
        )

    async def end_session(self, session_id: str) -> Mapping[str, Any]:
        """End the session; the backend publishes ``session.ended``."""
        return await self._request("POST", f"/internal/sessions/{session_id}/end")

    async def post_usage(
        self,
        *,
        session_id: str,
        mode: str,
        records: Sequence[UsageRecord],
        spans: TurnSpans,
        turn_index: int | None = None,
    ) -> Mapping[str, Any]:
        """Record the paid calls and the spans of one turn (T2.3)."""
        body: dict[str, Any] = {
            "session_id": session_id,
            "mode": mode,
            "records": [record.as_wire() for record in records],
            "spans": spans.as_wire(),
        }
        if turn_index is not None:
            body["turn_index"] = turn_index
        return await self._request("POST", "/internal/usage", json=body)

    async def post_utterance(
        self,
        session_id: str,
        *,
        turn_index: int,
        speaker: str,
        wav: bytes,
        duration_ms: float | None = None,
        content_type: str = "audio/wav",
    ) -> Mapping[str, Any]:
        """Upload one learner turn's WAV (T4.2, ``POST /internal/utterances``).

        ``duration_ms`` is advisory: the backend reads the authoritative duration
        from the WAV header, so the two sides cannot disagree about the row.
        """
        del duration_ms
        return await self._request(
            "POST",
            "/internal/utterances",
            data={
                "session_id": str(session_id),
                "turn_index": str(int(turn_index)),
                "speaker": speaker,
            },
            files={"file": (f"turn-{int(turn_index)}.wav", wav, content_type)},
        )

    async def get_utterance_verbatim(
        self, session_id: str, turn_index: int, *, speaker: str = "learner"
    ) -> Mapping[str, Any]:
        """Read the T4.2 verbatim of one recorded turn back (T5.3 round metrics).

        The route answers **404** while the turn does not exist yet (the fork cut
        is asynchronous) and ``verbatim_pending: true`` while the verbatim worker
        has not transcribed it: both are translated by
        :class:`voice_engine.flows.verbatim.BackendRoundVerbatim` into "pending",
        never into an invented metric.
        """
        return await self._request(
            "GET",
            f"/internal/sessions/{session_id}/utterances/{int(turn_index)}",
            params={"speaker": speaker},
        )

    async def aclose(self) -> None:
        if self._client is not None and not self._closed:
            self._closed = True
            await self._client.aclose()
            self._client = None


__all__ = ["BackendClient", "VoiceBackend"]
