"""Hybrid error-node search: pgvector cosine + full-text rank fusion (ROADMAP §3.5).

T2.2's acceptance criterion asks for ``find_similar_error_nodes(user_id, text, k=10)``:
the top-*k* nodes of one learner, filtered by user (and optionally by taxonomy), ranked by
a **weighted reciprocal-rank fusion** of two arms:

* the vector arm ranks nodes by cosine distance (``embedding <=> query``), served by the
  HNSW index ``error_nodes_embedding_hnsw`` and executed with
  ``hnsw.iterative_scan = relaxed_order`` so a user-filtered scan does not stop at the
  first graph neighbourhood (pgvector ≥ 0.8);
* the full-text arm ranks nodes by ``ts_rank_cd(fts, plainto_tsquery('english', query))``,
  served by the GIN index ``error_nodes_fts`` over the generated ``tsvector`` column.

Both are rank-based on purpose: ``ts_rank`` has no fixed upper bound, so fusing raw
scores would let one arm dominate by accident.  Reciprocal-rank fusion is scale-free and
the weights only express how much each arm matters (``ep.search`` in the canonical
config, see :func:`load_search_weights`).

Scoring::

    score = w_vec / (rrf_k + rank_vec) + w_fts / (rrf_k + rank_fts)

A node missing from one arm contributes nothing for that arm.  Ties break on
``last_seen_at`` (most recent first) and then on ``id``, so results are deterministic.

SQLite has neither pgvector nor ``tsvector`` (the extension suite runs offline, see
``backend/tests_ext/conftest.py``), so :func:`find_similar_error_nodes` falls back to the
same fusion computed in Python: cosine similarity for the vector arm and query-token
coverage for the text arm.  The fusion formula is identical; only the arm scorers differ,
and the fallback scans the learner's rows instead of using an index.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC
from typing import Any, Final

from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config
from app.ext.db.models import ErrorNode

logger = logging.getLogger(__name__)

#: Default ``ep.search`` weights.  ``config/flags.yaml`` is the canonical source, but the
#: block does not exist yet (it is proposed in ``.work/roadmap/T2.2.md``); until the
#: orchestrator regenerates it these documented defaults apply and every value can be
#: overridden with an ``EP_SEARCH_*`` environment variable.
DEFAULT_VECTOR_WEIGHT: Final[float] = 0.7
DEFAULT_FTS_WEIGHT: Final[float] = 0.3
DEFAULT_RRF_K: Final[int] = 60
DEFAULT_CANDIDATES: Final[int] = 50
DEFAULT_HNSW_ITERATIVE_SCAN: Final[str] = "relaxed_order"

HNSW_ITERATIVE_SCAN_MODES: Final[frozenset[str]] = frozenset(
    {"off", "relaxed_order", "strict_order"}
)

#: Environment override of each field (mirrors the ``active_profile`` precedence rule of
#: ``app.ext.core.config``: the canonical YAML is the source, the env var is an override).
ENV_KEYS: Final[dict[str, str]] = {
    "vector_weight": "EP_SEARCH_VECTOR_WEIGHT",
    "fts_weight": "EP_SEARCH_FTS_WEIGHT",
    "rrf_k": "EP_SEARCH_RRF_K",
    "candidates": "EP_SEARCH_CANDIDATES",
    "hnsw_iterative_scan": "EP_SEARCH_HNSW_ITERATIVE_SCAN",
}

#: Query-token pattern for the SQLite fallback (letters, digits and inner apostrophes).
_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[^\W_]+(?:'[^\W_]+)?")

Embedder = Callable[[str], Awaitable[Sequence[float]]]


class SearchConfigError(ValueError):
    """Raised when a search weight is missing, malformed or out of range."""


@dataclass(frozen=True, slots=True)
class SearchWeights:
    """The four tunables of the hybrid search plus the iterative-scan mode."""

    vector_weight: float = DEFAULT_VECTOR_WEIGHT
    fts_weight: float = DEFAULT_FTS_WEIGHT
    rrf_k: int = DEFAULT_RRF_K
    candidates: int = DEFAULT_CANDIDATES
    hnsw_iterative_scan: str = DEFAULT_HNSW_ITERATIVE_SCAN


class SearchSettings(BaseSettings):
    """Optional ``EP_SEARCH_*`` environment contract for the tunables.

    Mirrors :class:`app.ext.core.settings.ExtSettings`: environment variables win over
    ``.env``, and every field is optional so the documented defaults apply out of the
    box.  The canonical home of these values is the ``ep.search`` block of
    ``config/flags.yaml``; this class exists so an operator can override one value
    without editing a generated file.  ``app.ext.core.settings`` is foundation-owned, so
    the extension's search tunables live in their own settings object.
    """

    model_config = SettingsConfigDict(
        env_prefix="EP_SEARCH_",
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    vector_weight: float = DEFAULT_VECTOR_WEIGHT
    fts_weight: float = DEFAULT_FTS_WEIGHT
    rrf_k: int = DEFAULT_RRF_K
    candidates: int = DEFAULT_CANDIDATES
    hnsw_iterative_scan: str = DEFAULT_HNSW_ITERATIVE_SCAN


@dataclass(frozen=True, slots=True)
class ErrorNodeMatch:
    """One search hit: the node, its fused score and the rank each arm gave it."""

    node: ErrorNode
    score: float
    vector_rank: int | None = None
    fts_rank: int | None = None


def _canonical_weights() -> dict[str, Any]:
    """Return the optional ``ep.search`` block of ``flags.yaml``, empty when absent."""
    try:
        flags = config.flags()
    except (config.ConfigError, ValueError):  # pragma: no cover - deployment guard
        logger.warning("canonical flags.yaml is unavailable; using search defaults")
        return {}
    block = flags.get("ep")
    if not isinstance(block, Mapping):
        return {}
    search = block.get("search")
    return dict(search) if isinstance(search, Mapping) else {}


def load_search_weights(
    *,
    flags_data: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> SearchWeights:
    """Resolve the fusion weights from the canonical config, then the environment.

    Precedence, mirroring :func:`app.ext.core.config.active_profile`:

    1. built-in defaults (:class:`SearchWeights`);
    2. the canonical ``ep.search`` block of ``config/flags.yaml`` when it exists;
    3. ``EP_SEARCH_*`` environment variables.

    ``flags_data`` and ``environ`` exist so tests can inject both layers without touching
    the repository; production callers use the defaults.
    """
    values: dict[str, Any] = {
        "vector_weight": DEFAULT_VECTOR_WEIGHT,
        "fts_weight": DEFAULT_FTS_WEIGHT,
        "rrf_k": DEFAULT_RRF_K,
        "candidates": DEFAULT_CANDIDATES,
        "hnsw_iterative_scan": DEFAULT_HNSW_ITERATIVE_SCAN,
    }
    canonical = _canonical_weights() if flags_data is None else _search_block(flags_data)
    for name, raw in canonical.items():
        if name not in ENV_KEYS:
            raise SearchConfigError(f"unknown ep.search key {name!r}")
        values[name] = raw
    if environ is None:
        # Process environment first, then the project's ``.env`` (SearchSettings).
        try:
            configured = SearchSettings()
        except ValidationError as error:
            raise SearchConfigError(f"invalid EP_SEARCH_* value: {error}") from error
        for name in configured.model_fields_set:
            values[name] = getattr(configured, name)
    else:
        for name, env_name in ENV_KEYS.items():
            raw = environ.get(env_name)
            if raw is None or raw == "":
                continue
            values[name] = raw
    return _validated(values)


def _search_block(flags_data: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical ``search:`` block from ``config/flags.yaml``.

    The block is root-level (ADR-021).  Older notes called it ``ep.search``, so
    the nested shape is still accepted for backwards compatibility.
    """
    search = flags_data.get("search")
    if isinstance(search, Mapping):
        return dict(search)
    legacy = flags_data.get("ep")
    if isinstance(legacy, Mapping):
        nested = legacy.get("search")
        if isinstance(nested, Mapping):
            return dict(nested)
    return {}


def _validated(values: Mapping[str, Any]) -> SearchWeights:
    vector = _as_float(values["vector_weight"], "vector_weight")
    fts = _as_float(values["fts_weight"], "fts_weight")
    if vector < 0 or fts < 0:
        raise SearchConfigError("search weights must be >= 0")
    if vector + fts <= 0:
        raise SearchConfigError("at least one search weight must be > 0")
    rrf_k = _as_int(values["rrf_k"], "rrf_k")
    if rrf_k < 1:
        raise SearchConfigError("rrf_k must be >= 1")
    candidates = _as_int(values["candidates"], "candidates")
    if candidates < 1:
        raise SearchConfigError("candidates must be >= 1")
    mode = str(values["hnsw_iterative_scan"]).strip().lower()
    if mode not in HNSW_ITERATIVE_SCAN_MODES:
        raise SearchConfigError(
            f"hnsw_iterative_scan must be one of {sorted(HNSW_ITERATIVE_SCAN_MODES)}, "
            f"got {mode!r}"
        )
    return SearchWeights(
        vector_weight=vector,
        fts_weight=fts,
        rrf_k=rrf_k,
        candidates=candidates,
        hnsw_iterative_scan=mode,
    )


def _as_float(raw: Any, name: str) -> float:
    if isinstance(raw, bool):
        raise SearchConfigError(f"{name} must be a number, got {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise SearchConfigError(f"{name} must be a number, got {raw!r}") from None
    if not math.isfinite(value):
        raise SearchConfigError(f"{name} must be finite, got {raw!r}")
    return value


def _as_int(raw: Any, name: str) -> int:
    if isinstance(raw, bool):
        raise SearchConfigError(f"{name} must be an integer, got {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise SearchConfigError(f"{name} must be an integer, got {raw!r}") from None
    if not value.is_integer():
        raise SearchConfigError(f"{name} must be an integer, got {raw!r}")
    return int(value)


async def find_similar_error_nodes(
    session: AsyncSession,
    user_id: int,
    text: str,
    k: int = 10,
    *,
    taxonomy: str | None = None,
    embedding: Sequence[float] | None = None,
    embedder: Embedder | None = None,
    weights: SearchWeights | None = None,
) -> list[ErrorNodeMatch]:
    """Return the *k* error nodes of ``user_id`` most similar to ``text``.

    ``text`` is the pattern/description being looked up.  The vector arm needs an
    embedding of it: pass a precomputed ``embedding`` (preferred — the caller embeds
    once) or an ``embedder`` coroutine.  Without either, only the full-text arm runs and
    the search still returns deterministic results.

    ``taxonomy`` restricts the search to one PB→EN key (§4.2).  ``weights`` overrides
    :func:`load_search_weights`, which is also the only place the tunables come from.
    """
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k!r}")
    resolved = weights or load_search_weights()
    query_embedding = list(embedding) if embedding is not None else None
    if query_embedding is None and embedder is not None:
        query_embedding = list(await embedder(text))
    dialect = _dialect_name(session)
    if dialect == "postgresql":
        return await _postgres_search(
            session,
            user_id=user_id,
            query=text,
            k=k,
            taxonomy=taxonomy,
            embedding=query_embedding,
            weights=resolved,
        )
    if dialect == "sqlite":
        return await _python_search(
            session,
            user_id=user_id,
            query=text,
            k=k,
            taxonomy=taxonomy,
            embedding=query_embedding,
            weights=resolved,
        )
    raise SearchConfigError(f"hybrid search does not support dialect {dialect!r}")


def _dialect_name(session: AsyncSession) -> str:
    bind = session.get_bind()
    return str(bind.dialect.name)


# -- PostgreSQL: pgvector + ts_rank_cd rank fusion -------------------------------
_VECTOR_ARM = """
    SELECT id,
           CAST(row_number() OVER (ORDER BY embedding <=> CAST(:query_vector AS vector)) AS int)
               AS arm_rank
      FROM ep.error_nodes
     WHERE user_id = :user_id
       AND embedding IS NOT NULL
       AND (CAST(:taxonomy AS text) IS NULL OR taxonomy = CAST(:taxonomy AS text))
     ORDER BY embedding <=> CAST(:query_vector AS vector)
     LIMIT :candidates
"""

_TEXT_ARM = """
    SELECT id, CAST(row_number() OVER (ORDER BY arm_score DESC, id) AS int) AS arm_rank
      FROM (
            SELECT id,
                   ts_rank_cd(fts, plainto_tsquery('english', CAST(:query_text AS text)))
                       AS arm_score
              FROM ep.error_nodes
             WHERE user_id = :user_id
               AND (CAST(:taxonomy AS text) IS NULL OR taxonomy = CAST(:taxonomy AS text))
               AND fts @@ plainto_tsquery('english', CAST(:query_text AS text))
           ) AS scored
     ORDER BY arm_rank
     LIMIT :candidates
"""

_FUSION_SELECT = """
SELECT node.id AS id,
       COALESCE(
           CAST(:vector_weight AS double precision) / (:rrf_k + vector_arm.arm_rank), 0
       )
       + COALESCE(CAST(:fts_weight AS double precision) / (:rrf_k + text_arm.arm_rank), 0)
           AS score,
       vector_arm.arm_rank AS vector_rank,
       text_arm.arm_rank AS fts_rank
  FROM ep.error_nodes AS node
  LEFT JOIN vector_arm ON vector_arm.id = node.id
  LEFT JOIN text_arm ON text_arm.id = node.id
 WHERE vector_arm.id IS NOT NULL OR text_arm.id IS NOT NULL
 ORDER BY score DESC, node.last_seen_at DESC, node.id
 LIMIT :k
"""

_TEXT_ONLY_SELECT = """
SELECT node.id AS id,
       CAST(:fts_weight AS double precision) / (:rrf_k + text_arm.arm_rank) AS score,
       CAST(NULL AS int) AS vector_rank,
       text_arm.arm_rank AS fts_rank
  FROM ep.error_nodes AS node
  JOIN text_arm ON text_arm.id = node.id
 ORDER BY score DESC, node.last_seen_at DESC, node.id
 LIMIT :k
"""


def _postgres_sql(*, with_vector: bool) -> str:
    if with_vector:
        return (
            "WITH vector_arm AS (" + _VECTOR_ARM + "), text_arm AS (" + _TEXT_ARM + ")\n"
            + _FUSION_SELECT
        )
    return "WITH text_arm AS (" + _TEXT_ARM + ")\n" + _TEXT_ONLY_SELECT


async def _postgres_search(
    session: AsyncSession,
    *,
    user_id: int,
    query: str,
    k: int,
    taxonomy: str | None,
    embedding: Sequence[float] | None,
    weights: SearchWeights,
) -> list[ErrorNodeMatch]:
    with_vector = embedding is not None
    if with_vector:
        # pgvector ≥ 0.8: keep scanning the HNSW graph until the filtered query has
        # enough rows, instead of returning an incomplete top-k (§7 T2.2).
        await session.execute(
            sql_text(f"SET LOCAL hnsw.iterative_scan = {weights.hnsw_iterative_scan}")
        )
    params: dict[str, Any] = {
        "user_id": user_id,
        "query_text": query,
        "taxonomy": taxonomy,
        "candidates": max(weights.candidates, k),
        "vector_weight": weights.vector_weight,
        "fts_weight": weights.fts_weight,
        "rrf_k": weights.rrf_k,
        "k": k,
    }
    if embedding is not None:
        params["query_vector"] = _vector_literal(embedding)
    result = await session.execute(sql_text(_postgres_sql(with_vector=with_vector)), params)
    rows: list[Mapping[str, Any]] = [dict(row) for row in result.mappings()]
    return await _hydrate(session, rows)


async def _hydrate(session: AsyncSession, rows: Sequence[Mapping[str, Any]]) -> list[ErrorNodeMatch]:
    """Load the ORM rows of a scored id list, preserving the fused order."""
    ids = [row["id"] for row in rows]
    if not ids:
        return []
    nodes = {
        node.id: node
        for node in (await session.execute(select(ErrorNode).where(ErrorNode.id.in_(ids))))
        .scalars()
        .all()
    }
    matches: list[ErrorNodeMatch] = []
    for row in rows:
        node = nodes.get(row["id"])
        if node is None:  # pragma: no cover - deleted between the two statements
            continue
        matches.append(
            ErrorNodeMatch(
                node=node,
                score=float(row["score"]),
                vector_rank=_optional_int(row["vector_rank"]),
                fts_rank=_optional_int(row["fts_rank"]),
            )
        )
    return matches


def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


def _vector_literal(embedding: Sequence[float]) -> str:
    """Render an embedding as the text form pgvector accepts (``[0.1,0.2,...]``)."""
    return "[" + ",".join(f"{float(value):.8g}" for value in embedding) + "]"


# -- SQLite: the same fusion computed in Python ----------------------------------
async def _python_search(
    session: AsyncSession,
    *,
    user_id: int,
    query: str,
    k: int,
    taxonomy: str | None,
    embedding: Sequence[float] | None,
    weights: SearchWeights,
) -> list[ErrorNodeMatch]:
    statement = select(ErrorNode).where(ErrorNode.user_id == user_id)
    if taxonomy is not None:
        statement = statement.where(ErrorNode.taxonomy == taxonomy)
    nodes = list((await session.execute(statement)).scalars().all())
    if not nodes:
        return []
    query_tokens = _tokens(query)
    vector_scores: dict[Any, float] = {}
    if embedding is not None:
        for node in nodes:
            vector_scores[node.id] = _cosine(embedding, node.embedding)
    text_scores = {
        node.id: _coverage(query_tokens, _tokens(f"{node.pattern_key} {node.description}"))
        for node in nodes
    }
    vector_ranks = _ranks(vector_scores)
    text_ranks = _ranks(text_scores)
    scored: list[tuple[float, int, str, ErrorNode]] = []
    for node in nodes:
        score = 0.0
        vector_rank = vector_ranks.get(node.id)
        text_rank = text_ranks.get(node.id)
        if vector_rank is not None:
            score += weights.vector_weight / (weights.rrf_k + vector_rank)
        if text_rank is not None:
            score += weights.fts_weight / (weights.rrf_k + text_rank)
        if score <= 0:
            continue
        scored.append((score, _recency_key(node), str(node.id), node))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [
        ErrorNodeMatch(
            node=node,
            score=score,
            vector_rank=vector_ranks.get(node.id),
            fts_rank=text_ranks.get(node.id),
        )
        for score, _recency, _identity, node in scored[:k]
    ]


def _ranks(scores: Mapping[Any, float]) -> dict[Any, int]:
    """Competition-free ranks of the positive scores, best first (ties by key order)."""
    candidates = [(score, str(key), key) for key, score in scores.items() if score > 0]
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return {key: index + 1 for index, (_score, _identity, key) in enumerate(candidates)}


def _recency_key(node: ErrorNode) -> int:
    seen = node.last_seen_at
    if seen is None:
        return 0
    if seen.tzinfo is None:  # SQLite round-trips timestamps without a timezone
        seen = seen.replace(tzinfo=UTC)
    return int(seen.timestamp())


def _tokens(value: str) -> list[str]:
    return _TOKEN_RE.findall(value.casefold())


def _coverage(query_tokens: Sequence[str], document_tokens: Sequence[str]) -> float:
    """Share of the query tokens present in the document (the SQLite ``ts_rank`` proxy)."""
    wanted = set(query_tokens)
    if not wanted:
        return 0.0
    return len(wanted & set(document_tokens)) / len(wanted)


def _cosine(left: Sequence[float], right: Sequence[float] | None) -> float:
    if right is None or len(left) != len(right) or not right:
        return 0.0
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right, strict=False):
        dot += float(a) * float(b)
        left_norm += float(a) * float(a)
        right_norm += float(b) * float(b)
    if left_norm <= 0 or right_norm <= 0:
        return 0.0
    return max(-1.0, min(1.0, dot / (math.sqrt(left_norm) * math.sqrt(right_norm))))


def with_weights(**overrides: Any) -> SearchWeights:
    """Return the defaults with ``overrides`` applied (convenience for callers/tests)."""
    return replace(SearchWeights(), **overrides)


__all__ = [
    "DEFAULT_CANDIDATES",
    "DEFAULT_FTS_WEIGHT",
    "DEFAULT_HNSW_ITERATIVE_SCAN",
    "DEFAULT_RRF_K",
    "DEFAULT_VECTOR_WEIGHT",
    "ENV_KEYS",
    "ErrorNodeMatch",
    "HNSW_ITERATIVE_SCAN_MODES",
    "SearchConfigError",
    "SearchSettings",
    "SearchWeights",
    "find_similar_error_nodes",
    "load_search_weights",
    "with_weights",
]


