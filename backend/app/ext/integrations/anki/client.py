"""AnkiConnect HTTP client (ROADMAP §7 T7.3, K2 §Fase 5).

AnkiConnect is a JSON-over-HTTP plugin: every call is a ``POST`` to the same
endpoint with ``{"action", "version", "params"}`` and answers
``{"result": ..., "error": null}``.  The same protocol is spoken by the
headless ``anki-connect-server`` (which exposes it under ``/api``), so the
configured ``base_url`` is the **full request URL**, never joined with a path.

Two protocol details are pinned here because the whole bridge depends on them:

* the ``version`` action is the handshake: the bridge needs API v6
  (``createModel``, ``getReviewsOfCards``), so an older add-on fails with an
  actionable "update AnkiConnect" error instead of a confusing unknown action;
* a review record (``getReviewsOfCards``) carries ``id`` as the review instant
  in **epoch milliseconds** and ``ease`` as the button pressed (1 Again …
  4 Easy), which is exactly the FSRS rating written to
  ``ep.spoken_review_logs`` (T3.2).

Retries are limited to transient failures (transport errors and HTTP 5xx) and
sleep through an injected ``sleep`` coroutine, so the suite proves the retry
policy without waiting.  A non-null ``error`` is a *logical* refusal: it is
never retried — resending the same request cannot fix a missing deck.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from app.ext.integrations.anki.config import (
    API_VERSION,
    MIN_API_VERSION,
    AnkiConfig,
)
from app.ext.integrations.anki.errors import (
    AnkiActionError,
    AnkiConnectionError,
    AnkiProtocolError,
)

logger = logging.getLogger(__name__)

#: ``ease`` (button pressed) of an Anki review → FSRS rating 1–4 (T3.2).
MIN_EASE = 1
MAX_EASE = 4

#: Anki revlog ``type`` values that represent a graded recall: learning (0),
#: review (1) and relearning (2).  Filtered/cram (3), manual reschedule (4) and
#: manual review (5) are not recall ratings and must never enter the FSRS log.
IMPORTABLE_REVIEW_TYPES: tuple[int, ...] = (0, 1, 2)

#: Default delay before each retry, in seconds.
DEFAULT_BACKOFF_S: tuple[float, ...] = (0.5, 1.5)

Sleep = Callable[[float], Awaitable[None]]

#: Character that ends a URL-safe request; kept for the actionable messages.
_LOOPBACK_HINT = "http://127.0.0.1:8765"
_HEADLESS_HINT = "http://127.0.0.1:8766/api"


@dataclass(frozen=True, slots=True)
class AnkiReviewRecord:
    """One row of ``getReviewsOfCards`` (the Anki ``revlog`` entry)."""

    review_id: int
    ease: int
    interval: int
    last_interval: int
    factor: int
    time_ms: int
    type: int

    @property
    def instant(self) -> datetime:
        """The review instant, UTC (``review_id`` is epoch milliseconds)."""
        return datetime.fromtimestamp(self.review_id / 1000.0, tz=UTC)

    @property
    def is_importable(self) -> bool:
        """True for a graded recall with a 1–4 rating (see module docstring)."""
        return self.type in IMPORTABLE_REVIEW_TYPES and MIN_EASE <= self.ease <= MAX_EASE


@dataclass(frozen=True, slots=True)
class AnkiNoteInfo:
    """One row of ``notesInfo``: fields flattened, tags and card ids kept."""

    note_id: int
    model_name: str
    tags: tuple[str, ...]
    fields: Mapping[str, str]
    card_ids: tuple[int, ...] = ()


def _int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AnkiProtocolError(f"AnkiConnect returned {field}={value!r}; expected an integer")
    return value


def _string_list(value: object, *, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise AnkiProtocolError(
            f"AnkiConnect returned {field}={value!r}; expected a list of strings"
        )
    return list(value)


def _note_from_raw(raw: object) -> AnkiNoteInfo:
    """Validate one ``notesInfo`` entry (defensive: Anki versions differ)."""
    if not isinstance(raw, Mapping):
        raise AnkiProtocolError(f"AnkiConnect returned a non-object note: {raw!r}")
    note_id = _int(raw.get("noteId"), field="noteId")
    model_name = raw.get("modelName")
    if not isinstance(model_name, str):
        raise AnkiProtocolError(
            f"AnkiConnect returned note {note_id} without a valid modelName"
        )
    tags_raw = raw.get("tags") or []
    tags = tuple(_string_list(tags_raw, field=f"tags of note {note_id}"))
    raw_fields = raw.get("fields")
    if not isinstance(raw_fields, Mapping):
        raise AnkiProtocolError(
            f"AnkiConnect returned note {note_id} without a fields object"
        )
    fields: dict[str, str] = {}
    for name, value in raw_fields.items():
        if not isinstance(name, str):
            continue
        if isinstance(value, Mapping):
            text = value.get("value")
        else:
            text = value
        if isinstance(text, str):
            fields[name] = text
    raw_cards = raw.get("cards")
    card_ids: tuple[int, ...] = ()
    if isinstance(raw_cards, list):
        card_ids = tuple(
            _int(card, field=f"cards of note {note_id}")
            for card in raw_cards
            if not isinstance(card, bool)
        )
    return AnkiNoteInfo(
        note_id=note_id,
        model_name=model_name,
        tags=tags,
        fields=fields,
        card_ids=card_ids,
    )


def _review_from_raw(raw: object) -> AnkiReviewRecord:
    """Validate one ``getReviewsOfCards`` record."""
    if not isinstance(raw, Mapping):
        raise AnkiProtocolError(f"AnkiConnect returned a non-object review: {raw!r}")

    def number(name: str, fallback: int = 0) -> int:
        value = raw.get(name, fallback)
        if isinstance(value, bool) or not isinstance(value, int):
            raise AnkiProtocolError(
                f"AnkiConnect returned review {name}={value!r}; expected an integer"
            )
        return value

    return AnkiReviewRecord(
        review_id=_int(raw.get("id"), field="review id"),
        ease=number("ease"),
        interval=number("ivl"),
        last_interval=number("lastIvl"),
        factor=number("factor"),
        time_ms=number("time"),
        type=number("type"),
    )


class AnkiConnectClient:
    """Minimal async AnkiConnect client used by the bridge service.

    One instance owns one HTTP connection pool; :meth:`aclose` releases it.  The
    service creates a client per request and the worker keeps a process-wide one.
    """

    def __init__(
        self,
        config: AnkiConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
        backoff_s: Sequence[float] = DEFAULT_BACKOFF_S,
    ) -> None:
        self.config = config
        self._transport = transport
        self._sleep = sleep
        self._backoff = tuple(float(delay) for delay in backoff_s) or DEFAULT_BACKOFF_S
        self._http: httpx.AsyncClient | None = None
        self._api_version: int | None = None

    # -- lifecycle ---------------------------------------------------------
    @property
    def endpoint(self) -> str:
        """The configured request URL (named in every error)."""
        return self.config.base_url

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=self.config.timeout_s,
                transport=self._transport,
                follow_redirects=False,
            )
        return self._http

    async def aclose(self) -> None:
        """Release the HTTP connection pool (safe to call twice)."""
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def __aenter__(self) -> AnkiConnectClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # -- transport ---------------------------------------------------------
    def _delay(self, attempt: int) -> float:
        return self._backoff[min(attempt, len(self._backoff) - 1)]

    def _connection_message(self, action: str, error: BaseException) -> str:
        return (
            f"Anki is not reachable at {self.endpoint} (action {action!r} failed: "
            f"{type(error).__name__}: {error}). Start Anki with the AnkiConnect "
            "add-on enabled (Tools → Add-ons → AnkiConnect, API on port 8765); when "
            "the backend runs in Docker use http://host.docker.internal:8765, and for "
            f"the headless server point EP_ANKI_BASE_URL at {_HEADLESS_HINT}. "
            f"The default local endpoint is {_LOOPBACK_HINT}."
        )

    def _protocol_message(self, action: str, detail: str) -> str:
        return (
            f"AnkiConnect at {self.endpoint} did not answer action {action!r} with "
            f"the expected contract: {detail}. Check that the URL points at AnkiConnect "
            "(a browser on it should show 'AnkiConnect v.6') or at the headless "
            f"server's /api endpoint ({_HEADLESS_HINT})."
        )

    async def call(self, action: str, params: Mapping[str, Any] | None = None) -> Any:
        """POST one action and return its ``result`` (retrying transient failures)."""
        payload: dict[str, Any] = {"action": action, "version": API_VERSION}
        if params:
            payload["params"] = dict(params)
        if self.config.api_key:
            payload["key"] = self.config.api_key
        attempts = max(0, self.config.max_retries) + 1
        last_error: BaseException | None = None
        for attempt in range(attempts):
            try:
                response = await self._client().post(self.endpoint, json=payload)
            except httpx.TransportError as error:
                last_error = error
                logger.warning(
                    "AnkiConnect action %s failed at %s (attempt %s/%s): %s",
                    action,
                    self.endpoint,
                    attempt + 1,
                    attempts,
                    error,
                )
                if attempt + 1 < attempts:
                    await self._sleep(self._delay(attempt))
                    continue
                raise AnkiConnectionError(self._connection_message(action, error)) from error
            if response.status_code >= 500 and attempt + 1 < attempts:
                logger.warning(
                    "AnkiConnect action %s answered HTTP %s (attempt %s/%s); retrying",
                    action,
                    response.status_code,
                    attempt + 1,
                    attempts,
                )
                await self._sleep(self._delay(attempt))
                continue
            if response.status_code != 200:
                raise AnkiProtocolError(
                    self._protocol_message(
                        action,
                        f"HTTP {response.status_code}: {response.text[:200]!r}",
                    )
                )
            return self._decode(action, response)
        raise AnkiConnectionError(  # pragma: no cover - the loop always raises
            self._connection_message(action, last_error or RuntimeError("no response"))
        )

    def _decode(self, action: str, response: httpx.Response) -> Any:
        try:
            data = response.json()
        except ValueError as error:
            raise AnkiProtocolError(
                self._protocol_message(action, f"body is not JSON ({error})")
            ) from error
        if not isinstance(data, Mapping):
            raise AnkiProtocolError(
                self._protocol_message(action, f"body is not a JSON object: {data!r}")
            )
        if "result" not in data:
            raise AnkiProtocolError(
                self._protocol_message(action, "the response has no 'result' key")
            )
        failure = data.get("error")
        if failure not in (None, ""):
            raise AnkiActionError(
                f"AnkiConnect rejected {action!r} at {self.endpoint}: {failure}. "
                "Check the deck and note type configured in EP_ANKI_DECK / "
                "EP_ANKI_NOTE_TYPE and run the export again to create them."
            )
        logger.debug("AnkiConnect action %s returned %r", action, data["result"])
        return data["result"]

    # -- handshake ---------------------------------------------------------
    async def version(self, *, refresh: bool = False) -> int:
        """The AnkiConnect API version (cached after the first successful call)."""
        if self._api_version is None or refresh:
            result = await self.call("version")
            if isinstance(result, bool) or not isinstance(result, int):
                raise AnkiProtocolError(
                    self._protocol_message("version", f"expected an integer, got {result!r}")
                )
            self._api_version = result
        return self._api_version

    async def ensure_supported(self) -> int:
        """Require API v6 (``createModel`` / ``getReviewsOfCards``)."""
        version = await self.version()
        if version < MIN_API_VERSION:
            raise AnkiProtocolError(
                f"AnkiConnect at {self.endpoint} reports API v{version}, but the bridge "
                f"needs v{MIN_API_VERSION}: update the add-on (Tools → Add-ons → "
                "AnkiConnect → Check for updates) or use the headless anki-connect-server."
            )
        return version

    # -- decks, models -----------------------------------------------------
    async def deck_names(self) -> list[str]:
        """Every deck name in the collection (``deckNames``)."""
        return _string_list(await self.call("deckNames"), field="deckNames")

    async def create_deck(self, deck: str) -> Any:
        """Create a deck (idempotent in AnkiConnect), returning its id."""
        return await self.call("createDeck", {"deck": deck})

    async def model_names(self) -> list[str]:
        """Every note-type name in the collection (``modelNames``)."""
        return _string_list(await self.call("modelNames"), field="modelNames")

    async def create_model(
        self,
        *,
        model_name: str,
        in_order_fields: Sequence[str],
        css: str,
        card_templates: Sequence[Mapping[str, str]],
    ) -> Any:
        """Create the mirror note type (``createModel``)."""
        return await self.call(
            "createModel",
            {
                "modelName": model_name,
                "inOrderFields": list(in_order_fields),
                "css": css,
                "isCloze": False,
                "cardTemplates": [dict(template) for template in card_templates],
            },
        )

    async def model_field_names(self, model_name: str) -> list[str]:
        """Fields of a note type (``modelFieldNames``), used by the health check."""
        return _string_list(
            await self.call("modelFieldNames", {"modelName": model_name}),
            field="modelFieldNames",
        )

    # -- notes -------------------------------------------------------------
    async def add_note(self, note: Mapping[str, Any]) -> int | None:
        """Create one note (``addNote``); ``None`` means AnkiConnect refused it."""
        result = await self.call("addNote", {"note": dict(note)})
        if result is None:
            return None
        return _int(result, field="addNote result")

    async def find_notes(self, query: str) -> list[int]:
        """Note ids matching an Anki query (``findNotes``)."""
        result = await self.call("findNotes", {"query": query})
        if not isinstance(result, list):
            raise AnkiProtocolError(
                self._protocol_message("findNotes", f"expected a list, got {result!r}")
            )
        return [_int(item, field="findNotes item") for item in result]

    async def notes_info(self, note_ids: Sequence[int]) -> list[AnkiNoteInfo]:
        """Fields, tags and card ids of notes (``notesInfo``)."""
        if not note_ids:
            return []
        result = await self.call("notesInfo", {"notes": list(note_ids)})
        if not isinstance(result, list):
            raise AnkiProtocolError(
                self._protocol_message("notesInfo", f"expected a list, got {result!r}")
            )
        return [_note_from_raw(raw) for raw in result]

    async def get_reviews_of_cards(
        self, card_ids: Sequence[int]
    ) -> dict[str, tuple[AnkiReviewRecord, ...]]:
        """Every review of each Anki card (``getReviewsOfCards``)."""
        if not card_ids:
            return {}
        result = await self.call("getReviewsOfCards", {"cards": list(card_ids)})
        if not isinstance(result, Mapping):
            raise AnkiProtocolError(
                self._protocol_message(
                    "getReviewsOfCards", f"expected an object, got {result!r}"
                )
            )
        parsed: dict[str, tuple[AnkiReviewRecord, ...]] = {}
        for raw_card_id, reviews in result.items():
            if not isinstance(reviews, list):
                raise AnkiProtocolError(
                    self._protocol_message(
                        "getReviewsOfCards",
                        f"reviews of card {raw_card_id!r} are not a list",
                    )
                )
            parsed[str(raw_card_id)] = tuple(_review_from_raw(raw) for raw in reviews)
        return parsed

    # -- media -------------------------------------------------------------
    async def store_media_file(self, filename: str, data: bytes) -> str | None:
        """Write an MP3 into Anki's media folder (``storeMediaFile``)."""
        encoded = base64.b64encode(data).decode("ascii")
        result = await self.call("storeMediaFile", {"filename": filename, "data": encoded})
        if result is None:
            return None
        if not isinstance(result, str):
            raise AnkiProtocolError(
                self._protocol_message(
                    "storeMediaFile", f"expected a filename, got {result!r}"
                )
            )
        return result


__all__ = [
    "DEFAULT_BACKOFF_S",
    "IMPORTABLE_REVIEW_TYPES",
    "MAX_EASE",
    "MIN_EASE",
    "AnkiConnectClient",
    "AnkiNoteInfo",
    "AnkiReviewRecord",
    "Sleep",
]
