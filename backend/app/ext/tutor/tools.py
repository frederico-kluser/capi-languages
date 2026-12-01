"""The five agentic tools of the tutor (ROADMAP §7 T3.1).

Adapted from ``pretzelai/openlingo`` (MIT) — attribution in
``THIRD_PARTY_NOTICES.txt`` item [3].  OpenLingo exposes the same five tools to
its agent; here they are **typed Python**: every tool has

* a ``@dataclass`` of arguments with a ``from_arguments`` validator that rejects
  unknown keys, wrong types and out-of-range values with a message a model can
  act on;
* a JSON Schema entry in :data:`TOOL_DEFINITIONS` (the provider's ``tools``
  array), kept next to the dataclass so the two cannot drift — the suite asserts
  that a valid sample satisfies both and an invalid one is rejected by both;
* an async handler that persists, in ``ep`` where a column exists:

  - ``createUnit`` → one ``ep.activities`` row (``strand`` derived from
    ``content/taxonomy/keys.yaml``, never hardcoded);
  - ``readMemory`` / ``addMemory`` / ``rewriteAllMemory`` → the extension's
    :class:`app.ext.tutor.memory.MemoryStore` (see that module for why the
    canonical ``ep`` schema has no memory table yet);
  - ``readArticle`` → nothing is persisted: it returns readable text of a page
    from the learner's professional domain, for the current turn only.

``readArticle`` accepts a URL from the learner's professional domain and is
hardened for it: only ``http``/``https``, no credentials in the URL, no IP
literal or ``.local``/``.internal`` host (SSRF guard), an optional host
allow-list, a byte cap, a timeout and a small stdlib HTML-to-text extractor (no
dependency beyond ``httpx``).
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.db.models import Activity
from app.ext.tutor.memory import (
    MEMORY_KINDS,
    MemoryEntry,
    MemoryStore,
    MemoryStoreError,
    memory_store,
    normalise,
)

#: User agent of ``readArticle`` (identifies the product, never the learner).
USER_AGENT = "english-project-tutor/1.0 (+readArticle tool)"

#: Largest article body accepted from the network, in bytes.
MAX_ARTICLE_BYTES = 2_000_000

#: Default number of characters returned to the model by ``readArticle``.
DEFAULT_ARTICLE_CHARS = 12_000

#: Default HTTP timeout of ``readArticle``, in seconds.
DEFAULT_HTTP_TIMEOUT_S = 20.0

#: Hosts that are never a legitimate article source (SSRF guard).
BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".local",
    ".internal",
    ".localhost",
    ".home.arpa",
    ".in-addr.arpa",
)

_BLOCKED_HOSTS = frozenset({"localhost", "metadata.google.internal", "instance-data"})
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_CONTENT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown")


class ToolError(ValueError):
    """A tool call is invalid or cannot be fulfilled (message is model-facing)."""


# --------------------------------------------------------------------------- #
# Argument validation helpers
# --------------------------------------------------------------------------- #
def _as_object(arguments: Any) -> dict[str, Any]:
    if arguments is None:
        return {}
    if not isinstance(arguments, Mapping):
        raise ToolError("tool arguments must be a JSON object")
    return {str(key): value for key, value in arguments.items()}


def _reject_unknown(arguments: Mapping[str, Any], allowed: Sequence[str]) -> None:
    unknown = sorted(set(arguments) - set(allowed))
    if unknown:
        raise ToolError(f"unknown argument(s) {', '.join(unknown)}; allowed: {', '.join(allowed)}")


def _string(
    arguments: Mapping[str, Any],
    key: str,
    *,
    minimum: int = 1,
    maximum: int = 4_000,
    default: str | None = None,
) -> str:
    value = arguments.get(key, default)
    if not isinstance(value, str):
        raise ToolError(f"{key} must be a string")
    text = " ".join(value.split())
    if len(text) < minimum:
        raise ToolError(f"{key} must have at least {minimum} characters")
    if len(text) > maximum:
        raise ToolError(f"{key} is limited to {maximum} characters")
    return text


def _integer(
    arguments: Mapping[str, Any], key: str, *, minimum: int, maximum: int, default: int | None = None
) -> int:
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{key} must be an integer")
    if not minimum <= value <= maximum:
        raise ToolError(f"{key} must be within {minimum}..{maximum}")
    return value


def _enum(arguments: Mapping[str, Any], key: str, allowed: Sequence[str], default: str | None) -> str:
    value = arguments.get(key, default)
    if value not in allowed:
        raise ToolError(f"{key} must be one of {', '.join(allowed)}")
    return str(value)


def _string_list(
    arguments: Mapping[str, Any],
    key: str,
    *,
    default: Sequence[str] | None = None,
    maximum_items: int = 20,
    item_maximum: int = 500,
    minimum_length: int = 0,
) -> tuple[str, ...]:
    if key not in arguments and default is None:
        raise ToolError(f"{key} is required")
    value = arguments.get(key, list(default or ()))
    if not isinstance(value, (list, tuple)):
        raise ToolError(f"{key} must be an array of strings")
    if len(value) > maximum_items:
        raise ToolError(f"{key} accepts at most {maximum_items} items")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ToolError(f"{key}[{index}] must be a string")
        text = " ".join(item.split())
        if len(text) > item_maximum:
            raise ToolError(f"{key}[{index}] is limited to {item_maximum} characters")
        if text:
            items.append(text)
    if minimum_length and len(items) < minimum_length:
        raise ToolError(f"{key} needs at least {minimum_length} item(s)")
    return tuple(items)


# --------------------------------------------------------------------------- #
# Tool 1 — readMemory
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ReadMemoryArgs:
    """``readMemory`` arguments."""

    query: str = ""
    limit: int = 10

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> ReadMemoryArgs:
        raw = _as_object(arguments)
        _reject_unknown(raw, ("query", "limit"))
        return cls(
            query=_string(raw, "query", minimum=0, maximum=200, default=""),
            limit=_integer(raw, "limit", minimum=1, maximum=50, default=10),
        )


async def read_memory(arguments: Mapping[str, Any], context: ToolContext) -> dict[str, Any]:
    args = ReadMemoryArgs.from_arguments(arguments)
    store = context.store()
    entries = await store.load(context.user_id)
    if args.query:
        needle = args.query.casefold()
        entries = [entry for entry in entries if needle in entry.content.casefold()]
    selected = entries[: args.limit]
    return {
        "entries": [entry.to_dict() for entry in selected],
        "returned": len(selected),
        "total": len(entries),
    }


# --------------------------------------------------------------------------- #
# Tool 2 — addMemory
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AddMemoryArgs:
    """``addMemory`` arguments."""

    content: str
    kind: str = "fact"

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> AddMemoryArgs:
        raw = _as_object(arguments)
        _reject_unknown(raw, ("content", "kind"))
        return cls(
            content=_string(raw, "content"),
            kind=_enum(raw, "kind", MEMORY_KINDS, "fact"),
        )


async def add_memory(arguments: Mapping[str, Any], context: ToolContext) -> dict[str, Any]:
    args = AddMemoryArgs.from_arguments(arguments)
    entry = MemoryEntry(content=args.content, kind=args.kind)
    store = context.store()
    entries = await store.load(context.user_id)
    duplicate = any(existing.content.casefold() == entry.content.casefold() for existing in entries)
    if not duplicate:
        entries = normalise([*entries, entry])
        await store.save(context.user_id, entries)
    return {"added": not duplicate, "duplicate": duplicate, "total": len(entries)}


# --------------------------------------------------------------------------- #
# Tool 3 — rewriteAllMemory
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class RewriteAllMemoryArgs:
    """``rewriteAllMemory`` arguments."""

    memories: tuple[str, ...]
    kind: str = "fact"

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> RewriteAllMemoryArgs:
        raw = _as_object(arguments)
        _reject_unknown(raw, ("memories", "kind"))
        return cls(
            memories=_string_list(raw, "memories", maximum_items=200),
            kind=_enum(raw, "kind", MEMORY_KINDS, "fact"),
        )


async def rewrite_all_memory(arguments: Mapping[str, Any], context: ToolContext) -> dict[str, Any]:
    args = RewriteAllMemoryArgs.from_arguments(arguments)
    store = context.store()
    previous = await store.load(context.user_id)
    entries = normalise([MemoryEntry(content=text, kind=args.kind) for text in args.memories])
    await store.save(context.user_id, entries)
    return {"total": len(entries), "replaced": len(previous)}


# --------------------------------------------------------------------------- #
# Tool 4 — createUnit
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class CreateUnitArgs:
    """``createUnit`` arguments.

    ``why_pt`` is Portuguese on purpose: it is the justification the app shows to
    the learner (``ep.activities.why_pt``, UI native language), exactly like the
    planner output of T7.1.  Everything else is English prompt/learning content.
    """

    title: str
    why_pt: str
    activity_type: str = "chunk_drill"
    estimated_minutes: int = 5
    focus_structures: tuple[str, ...] = ()

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> CreateUnitArgs:
        raw = _as_object(arguments)
        _reject_unknown(
            raw, ("title", "why_pt", "activity_type", "estimated_minutes", "focus_structures")
        )
        return cls(
            title=_string(raw, "title", minimum=5, maximum=200),
            why_pt=_string(raw, "why_pt", minimum=20, maximum=600),
            activity_type=_enum(raw, "activity_type", activity_types(), "chunk_drill"),
            estimated_minutes=_integer(raw, "estimated_minutes", minimum=1, maximum=60, default=5),
            focus_structures=_string_list(
                raw, "focus_structures", default=(), maximum_items=5
            ),
        )


def activity_types() -> tuple[str, ...]:
    """``activities.type`` values of ``content/taxonomy/keys.yaml`` (§4.3)."""
    activities = ext_config.taxonomy_keys().get("activities") or {}
    return tuple(str(key) for key in activities)


def strand_for(activity_type: str) -> str:
    """Strand of an activity type, from the canonical taxonomy→activity map."""
    activities = ext_config.taxonomy_keys().get("activities") or {}
    spec = activities.get(activity_type)
    strand = spec.get("strand") if isinstance(spec, dict) else None
    if not isinstance(strand, str) or not strand:
        raise ToolError(
            f"activity_type {activity_type!r} has no strand in content/taxonomy/keys.yaml; "
            f"known: {', '.join(activity_types())}"
        )
    return strand


async def create_unit(arguments: Mapping[str, Any], context: ToolContext) -> dict[str, Any]:
    args = CreateUnitArgs.from_arguments(arguments)
    if context.session is None:
        raise ToolError("createUnit needs a database session")
    strand = strand_for(args.activity_type)
    unit = Activity(
        user_id=int(context.user_id),
        type=args.activity_type,
        strand=strand,
        title=args.title,
        why_pt=args.why_pt,
        payload_json={
            "source": "tutor.createUnit",
            "focus_structures": list(args.focus_structures),
            "session_id": context.session_id,
        },
        estimated_minutes=args.estimated_minutes,
        status="pending",
    )
    context.session.add(unit)
    await context.session.flush()
    return {
        "activity_id": str(unit.id),
        "strand": strand,
        "activity_type": args.activity_type,
        "status": "pending",
    }


# --------------------------------------------------------------------------- #
# Tool 5 — readArticle
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ReadArticleArgs:
    """``readArticle`` arguments."""

    url: str
    max_chars: int = DEFAULT_ARTICLE_CHARS

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> ReadArticleArgs:
        raw = _as_object(arguments)
        _reject_unknown(raw, ("url", "max_chars"))
        return cls(
            url=_string(raw, "url", minimum=10, maximum=2_048),
            max_chars=_integer(
                raw, "max_chars", minimum=500, maximum=40_000, default=DEFAULT_ARTICLE_CHARS
            ),
        )


@dataclass(frozen=True, slots=True)
class Article:
    """Readable text extracted from one page."""

    url: str
    final_url: str
    title: str
    text: str
    truncated: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "final_url": self.final_url,
            "title": self.title,
            "text": self.text,
            "chars": len(self.text),
            "truncated": self.truncated,
        }


_SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "svg", "head", "template", "iframe", "nav", "footer"}
)
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)


class _HtmlTextExtractor(HTMLParser):
    """Minimal, dependency-free HTML → readable text extractor."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0
        self._title_depth = 0
        self._title: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._title_depth += 1
        if tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth = max(self._skip_depth - 1, 0)
            return
        if tag == "title":
            self._title_depth = max(self._title_depth - 1, 0)
        if tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._title_depth:
            self._title.append(data)
            return
        if self._skip_depth:
            return
        self._chunks.append(data)

    @property
    def title(self) -> str:
        return " ".join("".join(self._title).split())

    @property
    def text(self) -> str:
        raw = "".join(self._chunks)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        text = "\n".join(line for line in lines if line)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def html_to_text(markup: str) -> tuple[str, str]:
    """Return ``(title, readable_text)`` for an HTML document."""
    parser = _HtmlTextExtractor()
    parser.feed(markup)
    parser.close()
    return parser.title, parser.text


def validate_article_url(url: str, *, allowed_hosts: Sequence[str] = ()) -> str:
    """Validate an article URL, refusing anything that could reach the intranet.

    The SSRF guard is syntactic on purpose: it rejects schemes other than
    ``http``/``https``, credentials in the URL, IP literals and the obvious
    internal suffixes.  DNS-rebinding protection depends on the deployment's
    egress policy, which is out of this module's reach (noted in the T3.1 report).
    """
    candidate = str(url or "").strip()
    parsed = urlsplit(candidate)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ToolError("url must use http or https")
    if not parsed.hostname:
        raise ToolError("url must include a host")
    try:
        port = parsed.port
    except ValueError as error:
        raise ToolError("url has an invalid port") from error
    if port is not None and not 0 < port < 65_536:  # pragma: no cover - urlsplit rejects it
        raise ToolError("url has an invalid port")
    if parsed.username or parsed.password:
        raise ToolError("url must not carry credentials")
    host = parsed.hostname.strip().lower().rstrip(".")
    if host in _BLOCKED_HOSTS or any(host.endswith(suffix) for suffix in BLOCKED_HOST_SUFFIXES):
        raise ToolError("url must point at a public site, not the local network")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ToolError("url must point at a public site, not the local network")
    if allowed_hosts:
        permitted = tuple(host_allowed.strip().lower().lstrip(".") for host_allowed in allowed_hosts)
        if not any(host == allowed or host.endswith(f".{allowed}") for allowed in permitted):
            raise ToolError(
                f"url host {host!r} is outside the learner's professional domains; "
                f"allowed: {', '.join(permitted)}"
            )
    return candidate


def extract_readable(
    *, url: str, final_url: str, content_type: str, body: bytes, max_chars: int
) -> Article:
    """Decode a fetched body and cut it to ``max_chars`` (pure, testable)."""
    charset = "utf-8"
    for parameter in content_type.split(";")[1:]:
        name, _, value = parameter.strip().partition("=")
        if name.lower() in {"charset", "encoding"} and value:
            charset = value.strip("\"' ")
    text = body.decode(charset, errors="replace")
    if "html" in content_type or "xml" in content_type:
        title, readable = html_to_text(text)
    else:
        title, readable = "", text.strip()
    truncated = len(readable) > max_chars
    return Article(
        url=url,
        final_url=final_url,
        title=title,
        text=readable[:max_chars],
        truncated=truncated,
    )


async def fetch_article(
    url: str,
    *,
    client: httpx.AsyncClient | None = None,
    allowed_hosts: Sequence[str] = (),
    max_chars: int = DEFAULT_ARTICLE_CHARS,
    timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
) -> Article:
    """GET ``url`` and return its readable text (network isolated by ``client``)."""
    target = validate_article_url(url, allowed_hosts=allowed_hosts)
    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        timeout=timeout_s,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )
    try:
        async with http_client.stream(
            "GET", target, headers={"User-Agent": USER_AGENT}
        ) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type and not any(
                content_type.startswith(allowed) for allowed in _ALLOWED_CONTENT_TYPES
            ):
                raise ToolError(f"url returned unsupported content-type {content_type!r}")
            buffer = bytearray()
            async for chunk in response.aiter_bytes():
                buffer.extend(chunk)
                if len(buffer) >= MAX_ARTICLE_BYTES:
                    break
            final_url = str(response.url)
        return extract_readable(
            url=target,
            final_url=final_url,
            content_type=content_type or "text/html",
            body=bytes(buffer[:MAX_ARTICLE_BYTES]),
            max_chars=max_chars,
        )
    except httpx.HTTPStatusError as error:
        raise ToolError(f"article request failed with HTTP {error.response.status_code}") from error
    except httpx.HTTPError as error:
        raise ToolError(f"article request failed: {type(error).__name__}") from error
    finally:
        if owns_client:
            await http_client.aclose()


async def read_article(arguments: Mapping[str, Any], context: ToolContext) -> dict[str, Any]:
    args = ReadArticleArgs.from_arguments(arguments)
    article = await fetch_article(
        args.url,
        client=context.http,
        allowed_hosts=context.allowed_hosts,
        max_chars=min(args.max_chars, context.max_article_chars),
        timeout_s=context.http_timeout_s,
    )
    return article.to_dict()


# --------------------------------------------------------------------------- #
# Tool registry
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One tool as the provider sees it plus its Python handler."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[Mapping[str, Any], ToolContext], Awaitable[dict[str, Any]]]
    args_type: type

    def definition(self) -> dict[str, Any]:
        """OpenAI-style function definition (the ``tools`` array item)."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Outcome of one tool call, shaped for the model's ``tool`` message."""

    name: str
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def as_content(self) -> str:
        payload: dict[str, Any] = {"ok": self.ok}
        if self.ok:
            payload["result"] = self.data
        else:
            payload["error"] = self.error or "tool failed"
        return json.dumps(payload, ensure_ascii=False)


@dataclass
class ToolContext:
    """Everything the tools need that is not an argument."""

    user_id: int
    session: AsyncSession | None = None
    session_id: str | None = None
    memory: MemoryStore | None = None
    http: httpx.AsyncClient | None = None
    allowed_hosts: tuple[str, ...] = ()
    max_article_chars: int = DEFAULT_ARTICLE_CHARS
    http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S

    def store(self) -> MemoryStore:
        """The injected store, or the process-wide one."""
        return self.memory if self.memory is not None else memory_store()


#: The five tool names of ROADMAP §7 T3.1 (a contract, not tunable configuration).
TOOL_NAMES: tuple[str, ...] = (
    "readMemory",
    "addMemory",
    "rewriteAllMemory",
    "createUnit",
    "readArticle",
)


@lru_cache(maxsize=1)
def tool_specs() -> tuple[ToolSpec, ...]:
    """The five tools of T3.1 (built lazily: the schemas read the taxonomy)."""
    specs = (
        ToolSpec(
            name="readMemory",
            description=(
                "Read the durable memories about this learner (profile, goals, preferences, "
                "recurring error patterns). Use it before you ask for information the learner "
                "already gave you."
            ),
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "query": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Case-insensitive filter; empty returns the oldest entries.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "default": 10,
                        "description": "Maximum number of entries to return.",
                    },
                },
                "required": [],
            },
            handler=read_memory,
            args_type=ReadMemoryArgs,
        ),
        ToolSpec(
            name="addMemory",
            description=(
                "Persist one durable fact about the learner (a goal, a preference, a recurring "
                "error pattern). Never store the transcript of a turn or anything the learner did "
                "not state."
            ),
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "content": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 500,
                        "description": "One self-contained sentence in English.",
                    },
                    "kind": {
                        "type": "string",
                        "enum": list(MEMORY_KINDS),
                        "default": "fact",
                        "description": "Category of the memory.",
                    },
                },
                "required": ["content"],
            },
            handler=add_memory,
            args_type=AddMemoryArgs,
        ),
        ToolSpec(
            name="rewriteAllMemory",
            description=(
                "Replace the whole memory list of this learner with a consolidated version. Use "
                "it to merge duplicates or drop memories that are no longer true; never call it "
                "with an empty list by accident."
            ),
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "memories": {
                        "type": "array",
                        "maxItems": 200,
                        "items": {"type": "string", "minLength": 1, "maxLength": 500},
                        "description": "The complete new list, in English.",
                    },
                    "kind": {
                        "type": "string",
                        "enum": list(MEMORY_KINDS),
                        "default": "fact",
                        "description": "Category applied to every rewritten entry.",
                    },
                },
                "required": ["memories"],
            },
            handler=rewrite_all_memory,
            args_type=RewriteAllMemoryArgs,
        ),
        ToolSpec(
            name="createUnit",
            description=(
                "Create one training unit (an activity) for this learner, targeting a specific "
                "structure or collocation. The unit appears in the learner's plan."
            ),
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {
                        "type": "string",
                        "minLength": 5,
                        "maxLength": 200,
                        "description": "Short English title of the unit.",
                    },
                    "why_pt": {
                        "type": "string",
                        "minLength": 20,
                        "maxLength": 600,
                        "description": "Why this unit exists, in the learner's native language (pt-BR).",
                    },
                    "activity_type": {
                        "type": "string",
                        "enum": list(activity_types()),
                        "default": "chunk_drill",
                        "description": "Activity type; the strand is derived from the taxonomy map.",
                    },
                    "estimated_minutes": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 60,
                        "default": 5,
                    },
                    "focus_structures": {
                        "type": "array",
                        "maxItems": 5,
                        "items": {"type": "string", "minLength": 1, "maxLength": 200},
                        "description": "The structures or chunks the unit drills.",
                    },
                },
                "required": ["title", "why_pt"],
            },
            handler=create_unit,
            args_type=CreateUnitArgs,
        ),
        ToolSpec(
            name="readArticle",
            description=(
                "Fetch a public article from the learner's professional domain and return its "
                "readable text, so the conversation can quote real material instead of inventing "
                "it."
            ),
            parameters={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "url": {
                        "type": "string",
                        "minLength": 10,
                        "maxLength": 2048,
                        "description": "Absolute http(s) URL of the article.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "minimum": 500,
                        "maximum": 40000,
                        "default": DEFAULT_ARTICLE_CHARS,
                    },
                },
                "required": ["url"],
            },
            handler=read_article,
            args_type=ReadArticleArgs,
        ),
    )
    names = tuple(spec.name for spec in specs)
    if names != TOOL_NAMES:
        raise ToolError(f"tool registry drifted from TOOL_NAMES: {names!r} != {TOOL_NAMES!r}")
    return specs




def tool_definitions() -> tuple[dict[str, Any], ...]:
    """The ``tools`` array handed to ``llm_router`` (OpenAI function format)."""
    return tuple(spec.definition() for spec in tool_specs())


@lru_cache(maxsize=1)
def _by_name() -> dict[str, ToolSpec]:
    return {spec.name: spec for spec in tool_specs()}


def spec_for(name: str) -> ToolSpec:
    """Return the spec of one tool, or raise :class:`ToolError`."""
    try:
        return _by_name()[name]
    except KeyError as error:
        raise ToolError(f"unknown tool {name!r}; known: {', '.join(TOOL_NAMES)}") from error


async def execute_tool(
    name: str, arguments: Mapping[str, Any] | str | None, context: ToolContext
) -> ToolResult:
    """Validate, run and shape one tool call (never raises for a tool error)."""
    try:
        spec = spec_for(name)
        payload = json.loads(arguments) if isinstance(arguments, str) else (arguments or {})
        data = await spec.handler(_as_object(payload), context)
        return ToolResult(name=spec.name, ok=True, data=data)
    except (ToolError, MemoryStoreError) as error:
        return ToolResult(name=str(name), ok=False, error=str(error))
    except json.JSONDecodeError as error:
        return ToolResult(name=str(name), ok=False, error=f"arguments are not valid JSON: {error}")


async def execute_tool_calls(
    calls: Sequence[Mapping[str, Any]], context: ToolContext
) -> list[ToolResult]:
    """Run a batch of ``{"name": ..., "arguments": ...}`` calls in order."""
    results: list[ToolResult] = []
    for call in calls:
        name = str(call.get("name", ""))
        results.append(await execute_tool(name, call.get("arguments"), context))
    return results


__all__ = [
    "DEFAULT_ARTICLE_CHARS",
    "DEFAULT_HTTP_TIMEOUT_S",
    "MAX_ARTICLE_BYTES",
    "TOOL_NAMES",
    "USER_AGENT",
    "AddMemoryArgs",
    "Article",
    "CreateUnitArgs",
    "ReadArticleArgs",
    "ReadMemoryArgs",
    "RewriteAllMemoryArgs",
    "ToolContext",
    "ToolError",
    "ToolResult",
    "ToolSpec",
    "activity_types",
    "add_memory",
    "create_unit",
    "execute_tool",
    "execute_tool_calls",
    "extract_readable",
    "fetch_article",
    "html_to_text",
    "read_article",
    "read_memory",
    "rewrite_all_memory",
    "spec_for",
    "strand_for",
    "tool_definitions",
    "tool_specs",
    "validate_article_url",
]
