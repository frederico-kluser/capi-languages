"""Dialect-portable column types.

The canonical schema (§3.5) is PostgreSQL 16 + pgvector.  Tests and the local
development fallback run on SQLite, so every PostgreSQL-specific type gets a
SQLite variant.  Behaviour that is *only* meaningful in PostgreSQL (HNSW
indexes, generated ``tsvector`` columns, append-only triggers) is created by the
Alembic migration, never by the ORM (ADR-007).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Integer, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.types import TypeEngine, Uuid

EMBEDDING_DIMENSIONS = 1536

#: ``jsonb`` on PostgreSQL, ``JSON`` elsewhere.
JSONType: TypeEngine[Any] = JSONB().with_variant(JSON(), "sqlite")

#: ``text[]`` on PostgreSQL, ``JSON`` (a list) elsewhere.
TextArray: TypeEngine[Any] = ARRAY(Text()).with_variant(JSON(), "sqlite")

#: Native ``uuid`` on PostgreSQL, ``CHAR(32)`` elsewhere.
UUIDType: TypeEngine[Any] = Uuid(as_uuid=True)

#: ``bigint generated always as identity`` on PostgreSQL, ``INTEGER`` on SQLite.
BigIntPK: TypeEngine[Any] = BigInteger().with_variant(Integer(), "sqlite")

#: ``timestamptz`` — always stored in UTC by application code (ADR-006).
TimestampTZ: TypeEngine[Any] = DateTime(timezone=True)


def _vector_type() -> TypeEngine[Any]:
    """``vector(1536)`` when pgvector is importable, JSON list otherwise."""
    try:  # pragma: no cover - depends on the optional dependency
        from pgvector.sqlalchemy import Vector
    except ImportError:  # pragma: no cover
        return JSON().with_variant(JSON(), "postgresql")
    return Vector(EMBEDDING_DIMENSIONS).with_variant(JSON(), "sqlite")


EmbeddingType: TypeEngine[Any] = _vector_type()

__all__ = [
    "BigIntPK",
    "EMBEDDING_DIMENSIONS",
    "EmbeddingType",
    "JSONType",
    "TextArray",
    "TimestampTZ",
    "UUIDType",
]
