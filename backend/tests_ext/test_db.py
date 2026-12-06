"""Tests for the ``ep`` schema delivery: migration, hybrid search and repositories.

Covers ROADMAP §3.5 (canonical schema) and §7 T2.2:

* the Alembic revision chain (``0064_ep_schema`` → ``0065_ep_provider_credentials``)
  chains the upstream head;
* the migrations' frozen DDL is parsed and compared with
  ``packages/contracts/sql/ep_schema.sql``, statement by statement and structurally;
* each migration is rendered in Alembic **offline** mode and the emitted SQL is compared
  with its frozen statements (this is how the migrations are validated on a machine with
  no PostgreSQL);
* the ORM in ``app.ext.db.models`` is compared column by column with the canonical block
  (the ORM is foundation-owned; the deviations are pinned below and reported to its owner);
* repositories round-trip every table on SQLite;
* ``find_similar_error_nodes`` ranks, filters and fuses on SQLite (Python fallback);
* ``needs_postgres`` tests exercise what SQLite cannot: ``upgrade``/``downgrade`` against a
  disposable PostgreSQL database, the append-only triggers, the pgvector/``ts_rank`` SQL
  and the ``pg_dump`` comparison with the canonical block.  They skip cleanly unless
  ``EP_TEST_POSTGRES_URL`` points at a disposable PostgreSQL 16 + pgvector database whose
  ``users`` table already exists (``alembic upgrade head``).
"""

from __future__ import annotations

import importlib.util
import io
import os
import re
import shutil
import subprocess  # noqa: S404 - pg_dump is invoked on purpose, see needs_postgres tests
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db import repo
from app.ext.db.models import ExtBase
from app.ext.db.search import (
    DEFAULT_CANDIDATES,
    DEFAULT_FTS_WEIGHT,
    DEFAULT_HNSW_ITERATIVE_SCAN,
    DEFAULT_RRF_K,
    DEFAULT_VECTOR_WEIGHT,
    ErrorNodeMatch,
    SearchConfigError,
    SearchWeights,
    find_similar_error_nodes,
    load_search_weights,
)
from app.ext.db.session import create_ext_engine, register_ext_models, session_factory

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
ALEMBIC_DIR = BACKEND_DIR / "alembic"
MIGRATION_PATH = ALEMBIC_DIR / "versions" / "0064_ep_schema.py"
PROVIDER_MIGRATION_PATH = ALEMBIC_DIR / "versions" / "0065_ep_provider_credentials.py"
CANONICAL_PATH = REPO_ROOT / "packages" / "contracts" / "sql" / "ep_schema.sql"
UPSTREAM_HEAD = "0063_weekly_voice_default"
EP_BASE_REVISION = "0064_ep_schema"
EP_HEAD_REVISION = "0065_ep_provider_credentials"
#: Statements of the canonical block frozen by ``0064_ep_schema``; the BYOK table
#: is frozen by ``0065_ep_provider_credentials`` (the canonical block grows, the
#: base revision never does).
BASE_CANONICAL_STATEMENTS = 26
EP_TABLES = (
    "voice_sessions",
    "utterances",
    "error_nodes",
    "spoken_cards",
    "spoken_review_logs",
    "session_insights",
    "activities",
    "daily_plans",
    "cefr_snapshots",
    "fsrs_parameters",
    "words",
    "word_distractors",
    "word_game_sessions",
    "word_game_answers",
    "word_review_logs",
    "provider_usage",
    "provider_credentials",
)
USER_TABLES = (
    "voice_sessions",
    "utterances",
    "error_nodes",
    "spoken_cards",
    "spoken_review_logs",
    "activities",
    "daily_plans",
    "cefr_snapshots",
    "fsrs_parameters",
    "words",
    "word_game_sessions",
    "word_review_logs",
)
APPEND_ONLY_TABLES = ("spoken_review_logs", "word_review_logs", "word_game_answers")
CANONICAL_INDEXES = {
    "error_nodes_embedding_hnsw",
    "error_nodes_fts",
    "spoken_cards_due",
    "review_logs_card",
    "words_due",
    "word_review_logs_word",
    "provider_usage_ts",
}

#: Type-family deviations between the foundation ORM and the canonical SQL.  The ORM
#: models the canonical ``real`` columns as ``Numeric``; it is read-only from T2.2 (the
#: ORM is foundation-owned), so the drift is pinned here and reported to its owner.  A
#: new entry means somebody changed ``models.py`` without a new migration; an entry that
#: has to be *removed* means the foundation aligned the column with the canonical block.
#: Server defaults are not compared: the ORM expresses most of them client-side (33 of
#: them, see ``.work/roadmap/T2.2.md`` §4).
EXPECTED_TYPE_DEVIATIONS = frozenset(
    {
        ("utterances", "wpm"),
        ("utterances", "articulation_rate"),
        ("utterances", "mean_length_run"),
        ("error_nodes", "ewma_mastery"),
        ("spoken_cards", "desired_retention"),
        ("spoken_review_logs", "pron_score"),
        ("spoken_review_logs", "prosody_score"),
        ("spoken_review_logs", "fluency_score"),
        ("cefr_snapshots", "pb_interference_index"),
        ("cefr_snapshots", "filler_rate_per_100w"),
        ("cefr_snapshots", "wpm"),
        ("cefr_snapshots", "mean_length_run"),
        ("word_distractors", "similarity"),
        ("fsrs_parameters", "log_loss"),
    }
)


# ---------------------------------------------------------------------------------
# SQL parsing helpers (shared by the canonical, migration and pg_dump comparisons)
# ---------------------------------------------------------------------------------
_SQL_KEYWORDS = frozenset(
    {
        "and",
        "any",
        "array",
        "between",
        "bigint",
        "boolean",
        "check",
        "date",
        "false",
        "integer",
        "is",
        "jsonb",
        "not",
        "null",
        "numeric",
        "or",
        "real",
        "smallint",
        "text",
        "timestamptz",
        "true",
        "uuid",
        "vector",
        "in",
    }
)

_TYPE_RE = re.compile(
    r"^(?P<type>"
    r"timestamp (?:with|without) time zone"
    r"|double precision"
    r"|character varying(?:\(\d+\))?"
    r"|vector(?:\(\d+\))?"
    r"|numeric(?:\(\d+(?:,\s*\d+)?\))?"
    r"|timestamptz"
    r"|jsonb"
    r"|json"
    r"|text\[\]"
    r"|text"
    r"|uuid"
    r"|integer"
    r"|int"
    r"|smallint"
    r"|bigint"
    r"|boolean"
    r"|bool"
    r"|real"
    r"|date"
    r"|tsvector"
    r")",
    re.IGNORECASE,
)

_TYPE_FAMILIES = {
    "uuid": "uuid",
    "text": "text",
    "character varying": "text",
    "text[]": "text[]",
    "jsonb": "json",
    "json": "json",
    "timestamptz": "timestamp",
    "timestamp with time zone": "timestamp",
    "timestamp without time zone": "timestamp",
    "date": "date",
    "int": "int",
    "integer": "int",
    "smallint": "smallint",
    "bigint": "bigint",
    "boolean": "bool",
    "bool": "bool",
    "real": "float",
    "double precision": "float",
    "numeric": "numeric",
    "tsvector": "tsvector",
    "vector": "vector",
}


def normalise_sql(statement: str) -> str:
    """Case- and whitespace-insensitive form used for statement comparison."""
    return " ".join(statement.split()).lower()


def split_sql(script: str) -> list[str]:
    """Split a DDL script into statements, ignoring comments and quoted text."""
    without_comments: list[str] = []
    index = 0
    in_single = False
    while index < len(script):
        char = script[index]
        if in_single:
            without_comments.append(char)
            if char == "'":
                in_single = False
            index += 1
            continue
        if char == "'":
            in_single = True
        elif script.startswith("--", index):
            newline = script.find("\n", index)
            if newline == -1:
                break
            without_comments.append("\n")
            index = newline + 1
            continue
        without_comments.append(char)
        index += 1
    body = "".join(without_comments)

    statements: list[str] = []
    current: list[str] = []
    depth = 0
    in_single = False
    dollar_tag = ""
    index = 0
    while index < len(body):
        char = body[index]
        if dollar_tag:
            if body.startswith(dollar_tag, index):
                current.append(dollar_tag)
                index += len(dollar_tag)
                dollar_tag = ""
                continue
            current.append(char)
            index += 1
            continue
        if in_single:
            current.append(char)
            if char == "'":
                in_single = False
            index += 1
            continue
        if char == "'":
            in_single = True
            current.append(char)
            index += 1
            continue
        if char == "$":
            close = body.find("$", index + 1)
            if close != -1:
                tag = body[index : close + 1]
                if tag.count("$") == 2 and "\n" not in tag:
                    dollar_tag = tag
                    current.append(tag)
                    index = close + 1
                    continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == ";" and depth == 0:
            statements.append("".join(current).strip())
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return [statement for statement in statements if statement]


def split_top_level(body: str) -> list[str]:
    """Split a parenthesised body on the commas that are not nested."""
    items: list[str] = []
    current: list[str] = []
    depth = 0
    in_single = False
    for char in body:
        if in_single:
            current.append(char)
            if char == "'":
                in_single = False
            continue
        if char == "'":
            in_single = True
            current.append(char)
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            items.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        items.append(tail)
    return items


def _balanced(source: str, start: int) -> tuple[str, int]:
    """Return the content of the parenthesis at ``start`` and the closing index."""
    depth = 0
    in_single = False
    for index in range(start, len(source)):
        char = source[index]
        if in_single:
            if char == "'":
                in_single = False
            continue
        if char == "'":
            in_single = True
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return source[start + 1 : index].strip(), index
    raise AssertionError(f"unbalanced parentheses in SQL fragment: {source[start:start + 120]!r}")


def extract_call(source: str, keyword: str) -> str | None:
    """Return the parenthesised argument of ``keyword`` (balanced parentheses)."""
    match = re.search(rf"\b{keyword}\s*\(", source, re.IGNORECASE)
    if match is None:
        return None
    return _balanced(source, match.end() - 1)[0]


def extract_checks(source: str) -> list[str]:
    """Return every ``CHECK (...)`` expression of one column or constraint item."""
    checks: list[str] = []
    position = 0
    while True:
        match = re.search(r"\bCHECK\s*\(", source[position:], re.IGNORECASE)
        if match is None:
            return checks
        start = position + match.end() - 1
        expression, end = _balanced(source, start)
        checks.append(expression)
        position = end + 1


def extract_reference(source: str) -> str | None:
    """Return ``table.column`` of the first inline ``REFERENCES`` target, if any."""
    match = re.search(
        r"\bREFERENCES\s+(?P<table>[\w.]+)\s*\(\s*(?P<column>\w+)\s*\)", source, re.IGNORECASE
    )
    if match is None:
        return None
    return f"{match.group('table')}.{match.group('column')}"


def normalise_type(raw: str) -> str:
    text_value = " ".join(raw.lower().split())
    text_value = re.sub(r"^(?:public|pg_catalog)\.", "", text_value)
    text_value = text_value.replace(" (", "(").replace("( ", "(").replace(" )", ")")
    if text_value.startswith("character varying"):
        return "text"
    if text_value.startswith("numeric"):
        return "numeric"
    if text_value.startswith("vector"):
        return "vector"
    return _TYPE_FAMILIES.get(text_value, text_value)


def normalise_default(raw: str | None) -> str | None:
    if raw is None:
        return None
    value = raw.strip().rstrip(",").strip()
    value = re.sub(r"::[a-z_ ]+(?:\[\])?", "", value).strip()
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        value = value[1:-1]
    try:
        return format(Decimal(value).normalize(), "f")
    except ArithmeticError:
        return value.lower()


def check_signature(expression: str) -> tuple[frozenset[str], frozenset[str]]:
    """Column names and string literals of a CHECK, ignoring dialect formatting."""
    literals = frozenset(re.findall(r"'((?:[^']|'')*)'", expression))
    without_literals = re.sub(r"'(?:[^']|'')*'", "''", expression)
    identifiers = frozenset(
        name
        for name in re.findall(r"\b([a-z_][a-z0-9_]*)\b", without_literals.lower())
        if name not in _SQL_KEYWORDS
    )
    return (identifiers, literals)


def check_signatures(checks: Iterable[str]) -> Counter[tuple[frozenset[str], frozenset[str]]]:
    """Multiset of CHECK signatures (constraint order is not part of the schema)."""
    return Counter(check_signature(check) for check in checks)


@dataclass(frozen=True)
class ColumnSpec:
    """Normalised column: type family, nullability and (server) default."""

    type: str
    not_null: bool
    default: str | None = None


@dataclass(frozen=True)
class TableSpec:
    """Normalised table: columns, keys, uniques, foreign keys and CHECKs."""

    name: str
    columns: Mapping[str, ColumnSpec]
    primary_key: tuple[str, ...]
    uniques: frozenset[tuple[str, ...]]
    foreign_keys: Mapping[str, str]
    checks: tuple[str, ...]


@dataclass(frozen=True)
class IndexSpec:
    """Normalised index: table, access method and indexed elements."""

    name: str
    table: str
    method: str
    columns: str


def _parse_constraint(item: str, table: str) -> tuple[str, Any] | None:
    """Classify one table-constraint item; ``None`` when it is a column definition."""
    body = item.strip()
    constraint_match = re.match(
        r"CONSTRAINT\s+\S+\s+(?P<body>.+)$", body, re.IGNORECASE | re.DOTALL
    )
    if constraint_match:
        body = constraint_match.group("body").strip()
    upper = body.upper()
    if upper.startswith("PRIMARY KEY"):
        columns = extract_call(body, "PRIMARY KEY")
        return ("primary_key", _column_tuple(columns or ""))
    if upper.startswith("UNIQUE"):
        columns = extract_call(body, "UNIQUE")
        return ("unique", _column_tuple(columns or ""))
    if upper.startswith("FOREIGN KEY"):
        local = extract_call(body, "FOREIGN KEY") or ""
        target = re.search(
            r"REFERENCES\s+(?P<table>[\w.]+)\s*\(\s*(?P<column>\w+)\s*\)", body, re.IGNORECASE
        )
        if target is None:  # pragma: no cover - malformed DDL
            raise AssertionError(f"unparsable foreign key: {item!r}")
        target_name = f"{target.group('table')}.{target.group('column')}"
        return ("foreign_key", (_column_tuple(local)[0], target_name))
    if upper.startswith("CHECK"):
        expression = extract_call(body, "CHECK")
        if expression is None:  # pragma: no cover - malformed DDL
            raise AssertionError(f"unparsable check: {item!r}")
        return ("check", expression)
    if upper.startswith(("EXCLUDE", "LIKE")):
        return ("ignored", None)
    return None


def _column_tuple(raw: str) -> tuple[str, ...]:
    return tuple(part.strip().strip('"') for part in raw.split(",") if part.strip())


def parse_tables(statements: Iterable[str]) -> dict[str, TableSpec]:
    """Parse ``CREATE TABLE`` statements into :class:`TableSpec` records."""
    tables: dict[str, TableSpec] = {}
    for statement in statements:
        match = re.match(
            r"\s*CREATE TABLE\s+(?P<name>[\w.]+)\s*\((?P<body>.*)\)\s*$",
            statement,
            re.IGNORECASE | re.DOTALL,
        )
        if match is None:
            continue
        name = match.group("name").split(".")[-1]
        columns: dict[str, ColumnSpec] = {}
        primary_key: tuple[str, ...] = ()
        inline_primary: list[str] = []
        uniques: set[tuple[str, ...]] = set()
        foreign_keys: dict[str, str] = {}
        checks: list[str] = []
        for item in split_top_level(match.group("body")):
            constraint = _parse_constraint(item, name)
            if constraint is not None:
                kind, payload = constraint
                if kind == "primary_key":
                    primary_key = payload
                elif kind == "unique":
                    uniques.add(payload)
                elif kind == "foreign_key":
                    foreign_keys[payload[0]] = payload[1]
                elif kind == "check":
                    checks.append(payload)
                continue
            column_name, column = _parse_column(item, name)
            columns[column_name] = column
            checks.extend(extract_checks(item))
            reference = extract_reference(item)
            if reference is not None:
                foreign_keys[column_name] = reference
            if re.search(r"\bPRIMARY KEY\b", item, re.IGNORECASE):
                inline_primary.append(column_name)
        for pk_column in inline_primary:
            columns[pk_column] = replace(columns[pk_column], not_null=True)
        tables[name] = TableSpec(
            name=name,
            columns=columns,
            primary_key=primary_key or tuple(inline_primary),
            uniques=frozenset(uniques),
            foreign_keys=dict(foreign_keys),
            checks=tuple(checks),
        )
    return tables


def _parse_column(item: str, table: str) -> tuple[str, ColumnSpec]:
    match = re.match(r"\s*(?P<name>\w+)\s+(?P<rest>.+)$", item, re.DOTALL)
    if match is None:  # pragma: no cover - malformed DDL
        raise AssertionError(f"unparsable column of {table}: {item!r}")
    name = match.group("name")
    # ``pg_dump`` qualifies types that live outside ``pg_catalog`` (the pgvector
    # ``vector`` type arrives as ``public.vector(1536)``); the canonical block does not.
    rest = re.sub(r"^(?:public|pg_catalog)\.", "", match.group("rest").strip())
    type_match = _TYPE_RE.match(rest)
    if type_match is None:  # pragma: no cover - unknown type
        raise AssertionError(f"unparsable type of {table}.{name}: {rest!r}")
    column_type = normalise_type(type_match.group("type"))
    remainder = rest[type_match.end() :]
    default_match = re.search(
        r"\bDEFAULT\s+(?P<value>.+?)(?=\s+(?:NOT NULL|NULL|CHECK|GENERATED|REFERENCES|UNIQUE|"
        r"PRIMARY KEY|COLLATE)\b|$)",
        remainder,
        re.IGNORECASE | re.DOTALL,
    )
    return name, ColumnSpec(
        type=column_type,
        not_null=bool(re.search(r"\bNOT NULL\b", remainder, re.IGNORECASE)),
        default=normalise_default(default_match.group("value")) if default_match else None,
    )


def parse_indexes(statements: Iterable[str]) -> dict[str, IndexSpec]:
    """Parse ``CREATE INDEX`` statements into :class:`IndexSpec` records."""
    indexes: dict[str, IndexSpec] = {}
    pattern = re.compile(
        r"\s*CREATE (?:UNIQUE )?INDEX\s+(?P<name>\w+)\s+ON\s+(?P<table>[\w.]+)"
        r"(?:\s+USING\s+(?P<method>\w+))?\s*\((?P<columns>.+)\)\s*$",
        re.IGNORECASE | re.DOTALL,
    )
    for statement in statements:
        match = pattern.match(statement)
        if match is None:
            continue
        indexes[match.group("name")] = IndexSpec(
            name=match.group("name"),
            table=match.group("table").split(".")[-1],
            method=(match.group("method") or "btree").lower(),
            columns=re.sub(
                r"(?:public|pg_catalog)\.",
                "",
                " ".join(match.group("columns").split()).lower(),
            ),
        )
    return indexes


# ---------------------------------------------------------------------------------
# Migration module loading and offline rendering
# ---------------------------------------------------------------------------------
_MIGRATION_CACHE: dict[str, Any] = {}


def _load_migration_module(path: Path, module_name: str) -> Any:
    """Import one Alembic revision file as a module (Alembic would do the same)."""
    if module_name not in _MIGRATION_CACHE:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:  # pragma: no cover - broken checkout
            raise AssertionError(f"cannot import {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MIGRATION_CACHE[module_name] = module
    return _MIGRATION_CACHE[module_name]


def load_migration() -> Any:
    """Import ``0064_ep_schema.py`` (the base ``ep`` schema)."""
    return _load_migration_module(MIGRATION_PATH, "ep_migration_0064")


def load_provider_migration() -> Any:
    """Import ``0065_ep_provider_credentials.py`` (the BYOK table)."""
    return _load_migration_module(PROVIDER_MIGRATION_PATH, "ep_migration_0065")


def frozen_statements() -> list[str]:
    """Every frozen statement of the ``ep`` chain, in application order."""
    return [*load_migration().EP_DDL, *load_provider_migration().EP_DDL]


def render_migration(direction: str, *, provider: bool = False) -> str:
    """Render ``upgrade()``/``downgrade()`` with Alembic offline SQL generation."""
    migration = load_provider_migration() if provider else load_migration()
    buffer = io.StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": buffer, "literal_binds": True},
    )
    with Operations.context(context):
        if direction == "upgrade":
            migration.upgrade()
        else:
            migration.downgrade()
    return buffer.getvalue()


def assert_statements_in_order(rendered: str, statements: Sequence[str]) -> None:
    """Every statement must be rendered verbatim and in the same order."""
    haystack = normalise_sql(rendered)
    position = 0
    for statement in statements:
        needle = normalise_sql(statement) + ";"
        found = haystack.find(needle, position)
        assert found >= 0, f"statement missing (or out of order) in the rendering: {statement[:80]}"
        position = found + len(needle)


def assert_frozen_in_order(canonical: Sequence[str], frozen: Sequence[str]) -> None:
    """Every canonical statement must appear in ``frozen``, in the same relative order."""
    position = 0
    for statement in canonical:
        needle = normalise_sql(statement)
        window = list(frozen[position:])
        assert (
            needle in window
        ), f"canonical statement is not frozen in the migration: {statement[:80]}"
        position += window.index(needle) + 1


def canonical_statements() -> list[str]:
    return split_sql(CANONICAL_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------------
# Revision chain and canonical parity (no database needed)
# ---------------------------------------------------------------------------------
def test_migration_revision_chains_the_upstream_head() -> None:
    config = Config()
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == [EP_HEAD_REVISION]
    head = script.get_revision(EP_HEAD_REVISION)
    assert head is not None
    assert head.down_revision == EP_BASE_REVISION
    base = script.get_revision(EP_BASE_REVISION)
    assert base is not None
    assert base.down_revision == UPSTREAM_HEAD
    assert script.get_revision(UPSTREAM_HEAD) is not None


def test_migration_freezes_every_canonical_statement() -> None:
    canonical = canonical_statements()
    assert len(canonical) == 27, "the canonical block grew or shrank: add a new revision"
    frozen = [normalise_sql(statement) for statement in frozen_statements()]
    assert_frozen_in_order(canonical, frozen)
    assert frozen.index(normalise_sql(canonical[0])) == 0, "extensions must come first"


def test_frozen_ddl_parses_to_the_canonical_schema() -> None:
    canonical = canonical_statements()
    frozen = frozen_statements()

    canonical_tables = parse_tables(canonical)
    frozen_tables = parse_tables(frozen)
    assert set(canonical_tables) == set(EP_TABLES)
    assert set(frozen_tables) == set(EP_TABLES)
    assert canonical_tables == frozen_tables, "the frozen tables diverged from the canonical block"

    canonical_indexes = parse_indexes(canonical)
    frozen_indexes = parse_indexes(frozen)
    assert set(canonical_indexes) == CANONICAL_INDEXES
    assert (
        canonical_indexes == frozen_indexes
    ), "the frozen indexes diverged from the canonical block"
    assert frozen_indexes["error_nodes_embedding_hnsw"].method == "hnsw"
    assert frozen_indexes["error_nodes_embedding_hnsw"].columns == "embedding vector_cosine_ops"
    assert frozen_indexes["error_nodes_fts"].method == "gin"


def test_frozen_error_nodes_has_the_generated_fts_column() -> None:
    tables = parse_tables(canonical_statements())
    error_nodes = tables["error_nodes"]
    assert {"pattern_key", "description", "embedding", "fts"} <= set(error_nodes.columns)
    assert error_nodes.columns["fts"].type == "tsvector"
    raw = " ".join(canonical_statements())
    assert "GENERATED ALWAYS AS (to_tsvector('english'" in raw
    assert "STORED" in raw


def test_migration_adds_exactly_the_triggers_and_user_foreign_keys() -> None:
    migration = load_migration()
    extras = list(migration.EP_DDL)[BASE_CANONICAL_STATEMENTS:]
    assert len(extras) == 16, "one trigger function + three triggers + twelve foreign keys"

    function = [statement for statement in extras if "CREATE FUNCTION" in statement]
    assert len(function) == 1
    assert "current_setting('ep.append_only_maintenance', true)" in function[0]
    assert "restrict_violation" in function[0]

    triggers = [statement for statement in extras if statement.upper().startswith("CREATE TRIGGER")]
    assert len(triggers) == 3
    for statement in triggers:
        normalised = normalise_sql(statement)
        table = next(name for name in APPEND_ONLY_TABLES if f"on ep.{name} " in normalised)
        assert "before update or delete" in normalised
        assert "execute function ep.ep_reject_mutation()" in normalised
        assert table

    audited = [statement for statement in extras if statement.upper().startswith("ALTER TABLE")]
    assert len(audited) == 12
    tables = set()
    for statement in audited:
        normalised = normalise_sql(statement)
        match = re.match(r"alter table ep\.(\w+) add constraint", normalised)
        assert match is not None
        tables.add(match.group(1))
        assert "foreign key (user_id) references users(id)" in normalised
    assert tables == set(USER_TABLES)
    assert set(migration.EP_DOWNGRADE) == {"DROP SCHEMA IF EXISTS ep CASCADE"}


def test_migration_renders_the_frozen_ddl_in_offline_mode() -> None:
    migration = load_migration()
    upgrade_sql = render_migration("upgrade")
    assert_statements_in_order(upgrade_sql, list(migration.EP_DDL))
    assert upgrade_sql.count("CREATE TABLE ep.") == 16
    assert upgrade_sql.count("CREATE TRIGGER") == 3
    assert upgrade_sql.count("FOREIGN KEY (user_id) REFERENCES users(id)") == 12

    downgrade_sql = render_migration("downgrade")
    assert_statements_in_order(downgrade_sql, list(migration.EP_DOWNGRADE))


def test_provider_migration_freezes_the_canonical_table() -> None:
    """``0065`` freezes exactly the BYOK table of the canonical block."""
    migration = load_provider_migration()
    assert len(migration.EP_DDL) == 1, "one table, one statement"
    canonical = parse_tables(canonical_statements())
    frozen = parse_tables(migration.EP_DDL)
    assert set(frozen) == {"provider_credentials"}
    assert frozen["provider_credentials"] == canonical["provider_credentials"]
    assert canonical["provider_credentials"].primary_key == ("provider",)


def test_provider_migration_renders_the_frozen_ddl_in_offline_mode() -> None:
    migration = load_provider_migration()
    upgrade_sql = render_migration("upgrade", provider=True)
    assert_statements_in_order(upgrade_sql, list(migration.EP_DDL))
    assert "CREATE TABLE ep.provider_credentials" in upgrade_sql

    downgrade_sql = render_migration("downgrade", provider=True)
    assert_statements_in_order(downgrade_sql, list(migration.EP_DOWNGRADE))
    assert "DROP TABLE ep.provider_credentials" in downgrade_sql


# ---------------------------------------------------------------------------------
# ORM <-> canonical comparison (the ORM is foundation-owned; drift is reported)
# ---------------------------------------------------------------------------------
def _orm_family(column_type: sa.types.TypeEngine[Any]) -> str:
    from pgvector.sqlalchemy import Vector

    if isinstance(column_type, Vector):
        return "vector"
    if isinstance(column_type, sa.ARRAY):
        return "text[]"
    if isinstance(column_type, sa.Uuid):
        return "uuid"
    if isinstance(column_type, sa.BigInteger):
        return "bigint"
    if isinstance(column_type, sa.SmallInteger):
        return "smallint"
    if isinstance(column_type, sa.Integer):
        return "int"
    if isinstance(column_type, sa.Boolean):
        return "bool"
    if isinstance(column_type, sa.Numeric):
        return "numeric"
    if isinstance(column_type, sa.DateTime):
        return "timestamp"
    if isinstance(column_type, sa.Date):
        return "date"
    if isinstance(column_type, sa.JSON):
        return "json"
    if isinstance(column_type, sa.String):
        return "text"
    raise AssertionError(f"unmapped ORM type {column_type!r}")


def orm_tables() -> dict[str, TableSpec]:
    register_ext_models()
    tables: dict[str, TableSpec] = {}
    for key, table in ExtBase.metadata.tables.items():
        name = key.split(".", 1)[-1]
        columns = {
            column.name: ColumnSpec(
                type=_orm_family(column.type),
                not_null=not column.nullable,
                default=None,
            )
            for column in table.columns
        }
        uniques: set[tuple[str, ...]] = set()
        checks: list[str] = []
        for constraint in table.constraints:
            if isinstance(constraint, sa.UniqueConstraint):
                uniques.add(tuple(column.name for column in constraint.columns))
            elif isinstance(constraint, sa.CheckConstraint):
                checks.append(str(constraint.sqltext))
        foreign_keys = {
            column.name: next(iter(column.foreign_keys)).target_fullname
            for column in table.columns
            if column.foreign_keys
        }
        tables[name] = TableSpec(
            name=name,
            columns=columns,
            primary_key=tuple(column.name for column in table.primary_key.columns),
            uniques=frozenset(uniques),
            foreign_keys=foreign_keys,
            checks=tuple(checks),
        )
    return tables


def test_orm_matches_the_canonical_columns_except_pinned_type_deviations() -> None:
    canonical = parse_tables(canonical_statements())
    orm = orm_tables()
    assert set(orm) == set(canonical) == set(EP_TABLES)

    deviations: set[tuple[str, str]] = set()
    for table_name, canonical_table in canonical.items():
        orm_table = orm[table_name]
        expected_columns = {
            name: spec for name, spec in canonical_table.columns.items() if name != "fts"
        }
        assert set(orm_table.columns) == set(
            expected_columns
        ), f"{table_name}: ORM columns diverged from the canonical block"
        assert orm_table.primary_key == canonical_table.primary_key
        assert orm_table.uniques == canonical_table.uniques
        assert orm_table.foreign_keys == canonical_table.foreign_keys
        assert check_signatures(orm_table.checks) == check_signatures(
            canonical_table.checks
        ), f"{table_name}: the ORM checks diverged from the canonical block"
        for column_name, canonical_column in expected_columns.items():
            orm_column = orm_table.columns[column_name]
            assert orm_column.not_null == canonical_column.not_null
            if orm_column.type != canonical_column.type:
                deviations.add((table_name, column_name))
    assert deviations == set(EXPECTED_TYPE_DEVIATIONS)


def test_orm_does_not_model_the_postgres_only_objects() -> None:
    """The HNSW index, generated ``fts`` and triggers are migration-only (ADR-007)."""
    canonical = parse_tables(canonical_statements())
    orm = orm_tables()
    assert "fts" in canonical["error_nodes"].columns
    assert "fts" not in orm["error_nodes"].columns
    assert set(parse_indexes(canonical_statements())) == CANONICAL_INDEXES
    orm_index_names = {
        index.name
        for table in ExtBase.metadata.tables.values()
        for index in table.indexes
        if index.name
    }
    assert orm_index_names.isdisjoint(CANONICAL_INDEXES)


# ---------------------------------------------------------------------------------
# Repositories on SQLite (the offline path used by every later task's tests)
# ---------------------------------------------------------------------------------
def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def test_voice_session_and_utterances_round_trip(session: AsyncSession) -> None:
    started = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    voice = await repo.create_voice_session(
        session, user_id=1, kind="conversation", persona="lingu", started_at=started
    )
    assert voice.id is not None
    assert as_utc(voice.started_at) == started

    first = await repo.append_utterance(
        session,
        session_id=voice.id,
        user_id=1,
        turn_index=1,
        speaker="learner",
        transcript_stream="display only",
        transcript_verbatim="I, uh, think so",
        words_json={"words": [{"text": "I"}]},
        wpm=92.5,
    )
    second = await repo.append_utterance(
        session, session_id=voice.id, user_id=1, turn_index=2, speaker="tutor"
    )
    assert first.id is not None and second.id is not None
    turns = await repo.list_utterances(session, voice.id)
    assert [turn.turn_index for turn in turns] == [1, 2]
    assert turns[0].transcript_stream == "display only"
    assert turns[0].words_json == {"words": [{"text": "I"}]}

    closed = await repo.end_voice_session(
        session, voice.id, ended_at=started + timedelta(minutes=12), audit_status="complete"
    )
    assert closed is not None and closed.audit_status == "complete"
    assert as_utc(closed.ended_at) == started + timedelta(minutes=12)

    listed = await repo.list_voice_sessions(session, 1, kind="conversation")
    assert [row.id for row in listed] == [voice.id]
    assert await repo.list_voice_sessions(session, 2) == []
    assert await repo.get_voice_session(session, voice.id, user_id=2) is None
    assert await repo.get_voice_session(session, voice.id, user_id=1) is not None


async def test_upsert_error_node_accumulates_evidence(session: AsyncSession) -> None:
    first = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    node = await repo.upsert_error_node(
        session,
        user_id=7,
        taxonomy="pb_epenthesis",
        pattern_key="stress on 'comfortable'",
        description="epenthetic vowel before /st/",
        example_wrong="I am comfortable",
        example_right="comfortable",
        embedding=[0.1, 0.2, 0.3],
        seen_at=first,
    )
    assert node.recurrence_count == 1
    assert node.first_seen_at is not None
    assert node.embedding == [0.1, 0.2, 0.3]

    again = await repo.upsert_error_node(
        session,
        user_id=7,
        taxonomy="pb_epenthesis",
        pattern_key="stress on 'comfortable'",
        description="epenthetic vowel before /st/, second occurrence",
        seen_at=first + timedelta(days=1),
    )
    assert again.id == node.id
    assert again.recurrence_count == 2
    assert again.description.endswith("second occurrence")
    assert again.embedding == [0.1, 0.2, 0.3], "a thinner insight never erases the embedding"
    assert again.example_wrong == "I am comfortable"
    assert as_utc(again.last_seen_at) == first + timedelta(days=1)

    other_user = await repo.get_error_node(session, 8, "pb_epenthesis", "stress on 'comfortable'")
    assert other_user is None
    assert len(await repo.list_error_nodes(session, 7)) == 1
    assert await repo.list_error_nodes(session, 7, taxonomy="stress_timing") == []


async def test_error_node_mastery_is_bounded(session: AsyncSession) -> None:
    node = await repo.upsert_error_node(
        session, user_id=3, taxonomy="vowel_collapse", pattern_key="ship/sheep", description="vowel"
    )
    updated = await repo.set_error_node_mastery(session, node.id, ewma_mastery=0.42)
    assert updated is not None and float(updated.ewma_mastery) == pytest.approx(0.42)
    with pytest.raises(repo.RepoValidationError):
        await repo.set_error_node_mastery(session, node.id, ewma_mastery=1.5)


async def test_spoken_card_schedule_and_due_listing(session: AsyncSession) -> None:
    now = utcnow()
    due = await repo.create_spoken_card(
        session,
        user_id=1,
        source="insight",
        prompt_cue="Peça um café",
        target_sentence="Could I get a flat white, please?",
        tags=["cafe", "politeness"],
        status="active",
        due_at=now - timedelta(hours=1),
    )
    await repo.create_spoken_card(
        session,
        user_id=1,
        source="insight",
        prompt_cue="Fale sobre o fim de semana",
        target_sentence="I went hiking.",
        status="active",
        due_at=now + timedelta(days=2),
    )
    await repo.create_spoken_card(
        session,
        user_id=1,
        source="manual",
        prompt_cue="Rascunho",
        target_sentence="Draft.",
        status="proposed",
        due_at=now - timedelta(hours=1),
    )
    cards = await repo.list_due_spoken_cards(session, 1, at=now)
    assert [card.id for card in cards] == [due.id]
    assert cards[0].tags == ["cafe", "politeness"]

    rescheduled = await repo.update_spoken_card_schedule(
        session,
        due.id,
        fsrs_state_json={"stability": 3.2, "difficulty": 4.1},
        due_at=now + timedelta(days=3),
        desired_retention=0.85,
    )
    assert rescheduled is not None
    assert as_utc(rescheduled.due_at) == now + timedelta(days=3)
    assert rescheduled.fsrs_state_json == {"stability": 3.2, "difficulty": 4.1}
    assert float(rescheduled.desired_retention) == pytest.approx(0.85)


async def test_review_logs_are_append_only_from_the_repository_point_of_view(
    session: AsyncSession,
) -> None:
    card = await repo.create_spoken_card(
        session, user_id=1, source="manual", prompt_cue="cue", target_sentence="sentence"
    )
    stamp = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
    log = await repo.append_spoken_review_log(
        session,
        card_id=card.id,
        user_id=1,
        rating=3,
        mode="active_drill",
        review_datetime_utc=stamp,
        pron_score=71.5,
    )
    await repo.append_spoken_review_log(
        session,
        card_id=card.id,
        user_id=1,
        rating=4,
        mode="shadowing_take",
        review_datetime_utc=stamp + timedelta(minutes=5),
    )
    assert log.id is not None
    logs = await repo.list_spoken_review_logs(session, card.id)
    assert [row.rating for row in logs] == [3, 4]
    assert as_utc(logs[0].review_datetime_utc) == stamp
    with pytest.raises(repo.RepoValidationError):
        await repo.append_spoken_review_log(
            session, card_id=card.id, user_id=1, rating=5, mode="active_drill"
        )


async def test_session_insight_is_versioned_and_idempotent(session: AsyncSession) -> None:
    voice = await repo.create_voice_session(session, user_id=1, kind="conversation")
    first = await repo.save_session_insight(
        session,
        session_id=voice.id,
        version=1,
        model="diagnostic_frontier",
        insights_json={"cards": []},
    )
    replaced = await repo.save_session_insight(
        session,
        session_id=voice.id,
        version=1,
        model="diagnostic_frontier",
        insights_json={"cards": [{"prompt_cue": "x"}], "patterns": []},
    )
    assert first.id == replaced.id
    assert replaced.insights_json["patterns"] == []
    await repo.save_session_insight(
        session,
        session_id=voice.id,
        version=2,
        model="diagnostic_frontier",
        insights_json={"multimodal": True},
    )
    latest = await repo.get_session_insight(session, voice.id)
    assert latest is not None and latest.version == 2
    version_one = await repo.get_session_insight(session, voice.id, version=1)
    assert version_one is not None and version_one.insights_json["patterns"] == []


async def test_activities_round_trip_and_complete(session: AsyncSession) -> None:
    due = date(2026, 12, 2)
    activity = await repo.add_activity(
        session,
        user_id=1,
        type="minimal_pairs",
        strand="study",
        title="Ship × sheep",
        why_pt="Vogal longa versus curta.",
        payload_json={"pairs": [["ship", "sheep"]]},
        estimated_minutes=7,
        due_on=due,
    )
    assert activity.id is not None
    pending = await repo.list_activities(session, 1, status="pending", due_on=due)
    assert [row.id for row in pending] == [activity.id]
    done = await repo.complete_activity(session, activity.id, result_json={"score": 0.75})
    assert done is not None and done.status == "done"
    assert done.result_json == {"score": 0.75}
    assert await repo.list_activities(session, 1, status="pending") == []


async def test_daily_plan_upsert_keeps_adherence(session: AsyncSession) -> None:
    day = date(2026, 12, 2)
    plan = {"items": [{"activity_id": "a"}], "minutes": {"input": 15}}
    created = await repo.upsert_daily_plan(session, user_id=1, day=day, plan_json=plan)
    assert created.plan_json == plan
    updated = await repo.upsert_daily_plan(
        session,
        user_id=1,
        day=day,
        plan_json={"items": [], "minutes": {}},
        adherence_json={"input": 12},
    )
    assert updated.plan_json["items"] == []
    assert updated.adherence_json == {"input": 12}
    again = await repo.upsert_daily_plan(session, user_id=1, day=day, plan_json={"items": []})
    assert again.adherence_json == {"input": 12}, "a re-plan never erases the adherence"
    assert await repo.set_daily_plan_adherence(session, 1, day, {"input": 15}) is not None
    other_day = await repo.get_daily_plan(session, 1, date(2026, 12, 3))
    assert other_day is None


async def test_cefr_snapshot_upsert_per_week(session: AsyncSession) -> None:
    week = date(2026, 12, 1)
    snapshot = await repo.upsert_cefr_snapshot(
        session, user_id=1, week_start=week, source="rubric", cefr_pron="B2", wpm=110.5
    )
    assert snapshot.id is not None
    refreshed = await repo.upsert_cefr_snapshot(
        session, user_id=1, week_start=week, source="speechace", cefr_fluency="B2"
    )
    assert refreshed.id == snapshot.id
    assert refreshed.source == "speechace"
    assert refreshed.cefr_pron == "B2", "a later source never erases an earlier dimension"
    assert float(refreshed.wpm) == pytest.approx(110.5)
    await repo.upsert_cefr_snapshot(
        session, user_id=1, week_start=date(2026, 12, 8), source="rubric", cefr_pron="C1"
    )
    weeks = await repo.list_cefr_snapshots(session, 1)
    assert [row.week_start for row in weeks] == [date(2026, 12, 8), week]


async def test_fsrs_parameters_keep_one_active_set(session: AsyncSession) -> None:
    older = await repo.save_fsrs_parameters(
        session, user_id=1, params=[1.0] * 21, n_reviews=600, log_loss=0.42
    )
    newer = await repo.save_fsrs_parameters(
        session, user_id=1, params=[2.0] * 21, n_reviews=900, preset="spoken"
    )
    active = await repo.get_active_fsrs_parameters(session, 1)
    assert active is not None and active.id == newer.id
    assert older.is_active is False
    assert await repo.get_active_fsrs_parameters(session, 1, preset="words") is None
    # The canonical column shape is the 21-weight JSON array of ROADMAP §3.5.
    assert active.params == [2.0] * 21
    assert older.params == [1.0] * 21


async def test_word_bank_and_word_game_flow(session: AsyncSession) -> None:
    now = utcnow()
    word = await repo.create_word(
        session,
        user_id=1,
        term="thorough",
        term_norm="thorough",
        translation_main="minucioso",
        translations_accepted=["completo"],
        homophones=["Thora"],
        audio_json=[{"voice": "af_heart", "accent": "en-GB", "speed": 1.0, "url": "s3://x"}],
        status="ready",
        due_at=now - timedelta(minutes=5),
    )
    assert await repo.get_word_by_norm(session, 1, "thorough") is not None
    assert await repo.get_word_by_norm(session, 2, "thorough") is None
    assert word.translations_accepted == ["completo"]
    assert word.audio_json == [
        {"voice": "af_heart", "accent": "en-GB", "speed": 1.0, "url": "s3://x"}
    ]

    distractors = await repo.add_word_distractors(
        session,
        word.id,
        [
            repo.DistractorInput("listen", "though", "phonetic_neighbor", 0.82, True),
            repo.DistractorInput("translate", "minuciosamente", "distractor_translation"),
        ],
    )
    assert len(distractors) == 2
    assert distractors[0].validated is True

    updated = await repo.update_word(session, word.id, ipa="/ˈθʌrə/", status="ready")
    assert updated is not None and updated.ipa == "/ˈθʌrə/"
    with pytest.raises(repo.RepoValidationError):
        await repo.update_word(session, word.id, taxonomy="nope")

    due = await repo.list_due_words(session, 1, at=now)
    assert [row.id for row in due] == [word.id]

    game = await repo.create_word_game_session(session, user_id=1, mode="time_attack_60")
    answer = await repo.append_word_game_answer(
        session,
        session_id=game.id,
        word_id=word.id,
        step="listen",
        options_json={"options": ["thorough", "though"], "correct_index": 0, "seed": 7},
        chosen="thorough",
        is_correct=True,
        rt_ms=820,
        replays=1,
    )
    assert answer.id is not None
    log = await repo.append_word_review_log(
        session,
        word_id=word.id,
        user_id=1,
        rating=4,
        mode="game_due",
        session_id=game.id,
    )
    assert log.review_datetime_utc is not None
    finished = await repo.finish_word_game_session(
        session,
        game.id,
        words_seen=10,
        words_correct=8,
        best_streak=5,
        median_rt_ms=910,
    )
    assert finished is not None and finished.words_seen == 10
    assert finished.ended_at is not None
    with pytest.raises(repo.RepoValidationError):
        await repo.append_word_review_log(
            session, word_id=word.id, user_id=1, rating=0, mode="game_due"
        )


async def test_provider_usage_read_helpers(session: AsyncSession) -> None:
    from app.ext.db.models import ProviderUsage

    now = utcnow()
    session.add_all(
        [
            ProviderUsage(
                ts=now - timedelta(hours=2),
                provider="openrouter",
                model="google/gemini-3.1-flash-lite",
                profile="voice_fast",
                unit="tokens_in",
                qty=Decimal("1500"),
                cost_usd=Decimal("0.0002"),
            ),
            ProviderUsage(
                ts=now - timedelta(hours=1),
                provider="openrouter",
                model="google/gemini-3.1-flash-lite",
                profile="voice_fast",
                unit="tokens_out",
                qty=Decimal("300"),
                cost_usd=Decimal("0.0001"),
            ),
            ProviderUsage(
                ts=now - timedelta(days=10),
                provider="deepgram",
                model="flux-general-en",
                profile="stt_stream",
                unit="audio_seconds",
                qty=Decimal("42"),
                cost_usd=Decimal("0.01"),
            ),
        ]
    )
    await session.flush()
    rows = await repo.provider_usage_rows(
        session, since=now - timedelta(hours=3), until=now, provider="openrouter"
    )
    assert [row.unit for row in rows] == ["tokens_in", "tokens_out"]
    totals = await repo.provider_usage_totals(session, since=now - timedelta(hours=3), until=now)
    assert totals["tokens_in"] == pytest.approx(1500.0)
    assert totals["cost_usd"] == pytest.approx(0.0003)


async def test_repository_limits_are_validated(session: AsyncSession) -> None:
    with pytest.raises(repo.RepoValidationError):
        await repo.list_voice_sessions(session, 1, limit=0)
    with pytest.raises(repo.RepoValidationError):
        await repo.list_voice_sessions(session, 1, limit=True)  # type: ignore[arg-type]
    assert await repo.list_voice_sessions(session, 1, limit=500) == []


# ---------------------------------------------------------------------------------
# Hybrid search on SQLite (Python fallback, same fusion formula)
# ---------------------------------------------------------------------------------
def unit_embedding(dimensions: int, index: int) -> list[float]:
    vector = [0.0] * dimensions
    vector[index] = 1.0
    return vector


async def seed_nodes(session: AsyncSession, user_id: int) -> dict[str, Any]:
    nodes = {}
    nodes["ship"] = await repo.upsert_error_node(
        session,
        user_id=user_id,
        taxonomy="vowel_collapse",
        pattern_key="ship vs sheep",
        description="short versus long vowel in minimal pairs",
        embedding=[1.0, 0.0, 0.0],
        seen_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    )
    nodes["stress"] = await repo.upsert_error_node(
        session,
        user_id=user_id,
        taxonomy="stress_timing",
        pattern_key="stress timing on phrases",
        description="syllable-timed rhythm instead of stress-timed",
        embedding=[0.0, 1.0, 0.0],
        seen_at=datetime(2026, 12, 1, 11, 0, tzinfo=UTC),
    )
    nodes["epenthesis"] = await repo.upsert_error_node(
        session,
        user_id=user_id,
        taxonomy="pb_epenthesis",
        pattern_key="extra vowel before s",
        description="epenthetic i in school and street",
        embedding=[0.0, 0.0, 1.0],
        seen_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )
    return nodes


async def test_search_ranks_by_fused_vector_and_text(session: AsyncSession) -> None:
    nodes = await seed_nodes(session, user_id=1)
    matches = await find_similar_error_nodes(
        session, 1, "stress timing", k=3, embedding=[0.0, 1.0, 0.0]
    )
    assert [match.node.id for match in matches][0] == nodes["stress"].id
    assert matches[0].vector_rank == 1
    assert matches[0].fts_rank == 1
    assert isinstance(matches[0], ErrorNodeMatch)
    assert matches[0].score > 0
    assert all(match.score >= 0 for match in matches)


async def test_search_respects_k(session: AsyncSession) -> None:
    await seed_nodes(session, user_id=1)
    top_one = await find_similar_error_nodes(session, 1, "vowel", k=1, embedding=[1.0, 0.0, 0.0])
    assert len(top_one) == 1
    assert top_one[0].vector_rank == 1
    with pytest.raises(ValueError):
        await find_similar_error_nodes(session, 1, "vowel", k=0)


async def test_search_is_scoped_by_user_and_taxonomy(session: AsyncSession) -> None:
    mine = await seed_nodes(session, user_id=1)
    await seed_nodes(session, user_id=2)
    scoped = await find_similar_error_nodes(
        session, 1, "stress timing", k=10, embedding=[0.0, 1.0, 0.0]
    )
    assert {match.node.id for match in scoped} <= {node.id for node in mine.values()}
    assert scoped[0].node.user_id == 1

    by_taxonomy = await find_similar_error_nodes(
        session,
        1,
        "epenthetic",
        k=10,
        taxonomy="pb_epenthesis",
    )
    assert [match.node.taxonomy for match in by_taxonomy] == ["pb_epenthesis"]

    unknown = await find_similar_error_nodes(
        session, 1, "stress timing", k=10, taxonomy="not_a_key"
    )
    assert unknown == []


async def test_search_without_embedding_uses_the_text_arm_only(session: AsyncSession) -> None:
    await seed_nodes(session, user_id=1)
    matches = await find_similar_error_nodes(session, 1, "rhythm", k=5)
    assert len(matches) == 1
    assert matches[0].node.pattern_key == "stress timing on phrases"
    assert matches[0].vector_rank is None
    assert matches[0].fts_rank == 1
    empty = await find_similar_error_nodes(session, 1, "   ", k=5)
    assert empty == []


async def test_search_accepts_an_async_embedder(session: AsyncSession) -> None:
    nodes = await seed_nodes(session, user_id=1)
    calls: list[str] = []

    async def embedder(query: str) -> Sequence[float]:
        calls.append(query)
        return [0.0, 0.0, 1.0]

    matches = await find_similar_error_nodes(session, 1, "epenthetic vowel", k=1, embedder=embedder)
    assert calls == ["epenthetic vowel"]
    assert matches[0].node.id == nodes["epenthesis"].id


async def test_search_weights_shift_the_fusion(session: AsyncSession) -> None:
    await seed_nodes(session, user_id=1)
    vector_only = await find_similar_error_nodes(
        session,
        1,
        "rhythm",
        k=1,
        embedding=[1.0, 0.0, 0.0],
        weights=SearchWeights(vector_weight=1.0, fts_weight=0.0),
    )
    assert vector_only[0].node.pattern_key == "ship vs sheep"
    text_only = await find_similar_error_nodes(
        session,
        1,
        "rhythm",
        k=1,
        embedding=[1.0, 0.0, 0.0],
        weights=SearchWeights(vector_weight=0.0, fts_weight=1.0),
    )
    assert text_only[0].node.pattern_key == "stress timing on phrases"


def test_search_weights_defaults_and_environment_overrides() -> None:
    defaults = load_search_weights(flags_data={}, environ={})
    assert defaults.vector_weight == pytest.approx(DEFAULT_VECTOR_WEIGHT)
    assert defaults.fts_weight == pytest.approx(DEFAULT_FTS_WEIGHT)
    assert defaults.rrf_k == DEFAULT_RRF_K
    assert defaults.candidates == DEFAULT_CANDIDATES
    assert defaults.hnsw_iterative_scan == DEFAULT_HNSW_ITERATIVE_SCAN

    overridden = load_search_weights(
        flags_data={},
        environ={
            "EP_SEARCH_VECTOR_WEIGHT": "0.9",
            "EP_SEARCH_FTS_WEIGHT": "0.1",
            "EP_SEARCH_RRF_K": "20",
            "EP_SEARCH_CANDIDATES": "80",
            "EP_SEARCH_HNSW_ITERATIVE_SCAN": "strict_order",
        },
    )
    assert overridden.vector_weight == pytest.approx(0.9)
    assert overridden.fts_weight == pytest.approx(0.1)
    assert overridden.rrf_k == 20
    assert overridden.candidates == 80
    assert overridden.hnsw_iterative_scan == "strict_order"


def test_search_weights_prefer_the_canonical_block_over_env() -> None:
    canonical = {"ep": {"search": {"vector_weight": 0.4, "fts_weight": 0.6, "rrf_k": 30}}}
    weights = load_search_weights(flags_data=canonical, environ={})
    assert weights.vector_weight == pytest.approx(0.4)
    assert weights.fts_weight == pytest.approx(0.6)
    assert weights.rrf_k == 30
    env_wins = load_search_weights(
        flags_data=canonical, environ={"EP_SEARCH_VECTOR_WEIGHT": "0.55"}
    )
    assert env_wins.vector_weight == pytest.approx(0.55)
    assert env_wins.fts_weight == pytest.approx(0.6)


@pytest.mark.parametrize(
    ("flags_data", "environ"),
    [
        ({"ep": {"search": {"vector_weight": -1}}}, {}),
        ({"ep": {"search": {"vector_weight": 0, "fts_weight": 0}}}, {}),
        ({"ep": {"search": {"rrf_k": 0}}}, {}),
        ({"ep": {"search": {"candidates": 1.5}}}, {}),
        ({"ep": {"search": {"hnsw_iterative_scan": "fast"}}}, {}),
        ({"ep": {"search": {"unknown_key": 1}}}, {}),
        ({}, {"EP_SEARCH_VECTOR_WEIGHT": "abc"}),
        ({}, {"EP_SEARCH_VECTOR_WEIGHT": "nan"}),
        ({}, {"EP_SEARCH_RRF_K": "0"}),
    ],
)
def test_search_weights_reject_invalid_configuration(
    flags_data: Mapping[str, Any], environ: Mapping[str, str]
) -> None:
    with pytest.raises(SearchConfigError):
        load_search_weights(flags_data=flags_data, environ=environ)


def test_search_weights_read_the_repository_configuration_by_default() -> None:
    """The default call path reads the generated flags.yaml (no ``ep.search`` yet)."""
    weights = load_search_weights()
    assert weights.vector_weight == pytest.approx(DEFAULT_VECTOR_WEIGHT)
    assert weights.fts_weight == pytest.approx(DEFAULT_FTS_WEIGHT)


def test_search_weights_read_the_environment_without_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EP_SEARCH_VECTOR_WEIGHT", "0.66")
    monkeypatch.setenv("EP_SEARCH_HNSW_ITERATIVE_SCAN", "strict_order")
    weights = load_search_weights(flags_data={})
    assert weights.vector_weight == pytest.approx(0.66)
    assert weights.hnsw_iterative_scan == "strict_order"
    assert weights.fts_weight == pytest.approx(DEFAULT_FTS_WEIGHT)


def test_postgres_search_sql_declares_exactly_its_bind_parameters() -> None:
    """The pgvector/ts_rank SQL is compiled here, so a typo cannot wait for a database."""
    from sqlalchemy.dialects import postgresql

    from app.ext.db import search as search_module

    common = {
        "user_id",
        "query_text",
        "taxonomy",
        "candidates",
        "fts_weight",
        "rrf_k",
        "k",
    }
    with_vector = sa.text(search_module._postgres_sql(with_vector=True))
    assert set(with_vector._bindparams) == common | {"vector_weight", "query_vector"}
    compiled = str(with_vector.compile(dialect=postgresql.dialect()))
    assert "<=>" in compiled and "plainto_tsquery" in compiled
    assert "hnsw" not in compiled  # the HNSW scan is selected by the index, not by SQL

    text_only = sa.text(search_module._postgres_sql(with_vector=False))
    assert set(text_only._bindparams) == common
    assert "vector_arm" not in str(text_only.compile(dialect=postgresql.dialect()))


# ---------------------------------------------------------------------------------
# PostgreSQL-only checks (skipped on this machine: no PostgreSQL)
# ---------------------------------------------------------------------------------
@pytest.fixture
def postgres_url() -> str:
    url = os.environ.get("EP_TEST_POSTGRES_URL", "").strip()
    if not url:
        pytest.skip(
            "EP_TEST_POSTGRES_URL is not set: PostgreSQL is not available on this machine "
            "(the needs_postgres tests are exercised by the CI/database gate)"
        )
    if "asyncpg" not in url:
        pytest.skip("EP_TEST_POSTGRES_URL must use the postgresql+asyncpg:// driver")
    return url


def apply_migration(connection: sa.Connection) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        load_migration().upgrade()
        load_provider_migration().upgrade()


def downgrade_migration(connection: sa.Connection) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        load_provider_migration().downgrade()
        load_migration().downgrade()


@pytest_asyncio.fixture
async def pg_engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    """A disposable PostgreSQL database with a freshly applied ``ep`` schema."""
    engine = create_ext_engine(postgres_url)
    async with engine.begin() as connection:
        has_users = await connection.scalar(text("SELECT to_regclass('users') IS NOT NULL"))
        if not has_users:
            pytest.skip(
                "the disposable database has no upstream 'users' table "
                "(run `alembic upgrade head` against EP_TEST_POSTGRES_URL first)"
            )
        await connection.execute(text("DROP SCHEMA IF EXISTS ep CASCADE"))
        await connection.run_sync(apply_migration)
    yield engine
    await engine.dispose()


async def create_user(connection: AsyncConnection) -> int:
    """Insert one upstream user, filling whatever NOT NULL column the table requires.

    ``information_schema`` cannot be filtered by ``current_schema()`` here: the CI
    service logs in as the ``ep`` role and the migration creates a schema named
    ``ep``, so ``search_path`` ("$user", public) resolves ``current_schema()`` to
    ``ep`` and every upstream column would be invisible.  ``pg_attribute`` walks
    ``'users'::regclass`` instead, which uses the same resolution as the INSERT.
    """
    rows = list((await connection.execute(text("""
                    SELECT a.attname,
                           format_type(a.atttypid, a.atttypmod) AS data_type,
                           pg_get_expr(d.adbin, d.adrelid) AS column_default,
                           a.attnotnull
                      FROM pg_attribute a
                      LEFT JOIN pg_attrdef d
                        ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                     WHERE a.attrelid = 'users'::regclass
                       AND a.attnum > 0
                       AND NOT a.attisdropped
                     ORDER BY a.attnum
                    """))).all())
    values: dict[str, Any] = {}

    # ``DateTime`` without time zone uses naive datetimes; asyncpg refuses an aware
    # value for a naive column (and the reverse), so the probe follows the column type.
    def probe_value(data_type: str) -> Any:
        if data_type in {"integer", "bigint", "smallint", "numeric"}:
            return 1
        if data_type == "boolean":
            return False
        if data_type == "timestamp with time zone":
            return utcnow()
        if data_type == "timestamp without time zone":
            return utcnow().replace(tzinfo=None)
        return "test"

    for name, data_type, default, not_null in rows:
        if name == "id" or not not_null or default is not None:
            continue
        values[name] = probe_value(data_type)
    values.update(
        {
            "username": f"t22-{uuid.uuid4().hex[:12]}",
            "display_name": "T2.2 probe",
            "hashed_password": "not-a-real-hash",
            "native_language": "pt",
            "target_language": "en-GB",
            # `users.role` is NOT NULL in the upstream schema (default is enforced by
            # the ORM, not by the database), so a raw INSERT has to state it.
            "role": "student",
        }
    )
    # Some upstream columns are NOT NULL yet carry a `NULL::<type>` default, so they
    # are skipped above while the INSERT still needs a real value for them.
    for name, data_type, default, not_null in rows:
        if not not_null or name in values or default is None:
            continue
        if not re.fullmatch(r"NULL(?:::[\w. \"\\[\\]]+)?", default.strip(), re.IGNORECASE):
            continue
        values[name] = probe_value(data_type)
    if "is_active" in {row[0] for row in rows}:
        values["is_active"] = True
    columns = ", ".join(values)
    placeholders = ", ".join(f":{name}" for name in values)
    user_id = await connection.scalar(
        text(f"INSERT INTO users ({columns}) VALUES ({placeholders}) RETURNING id"), values
    )
    assert user_id is not None
    return int(user_id)


@pytest_asyncio.fixture
async def pg_user(pg_engine: AsyncEngine) -> int:
    async with pg_engine.begin() as connection:
        return await create_user(connection)


@pytest.mark.needs_postgres
async def test_migration_upgrade_and_downgrade(postgres_url: str) -> None:
    engine = create_ext_engine(postgres_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA IF EXISTS ep CASCADE"))
            await connection.run_sync(apply_migration)

            tables = await connection.scalar(
                text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = 'ep' AND table_type = 'BASE TABLE'"
                )
            )
            assert tables == 17
            assert await connection.scalar(
                text("SELECT to_regclass('ep.provider_credentials') IS NOT NULL")
            )

            indexes = set(
                (
                    await connection.execute(
                        text("SELECT indexname FROM pg_indexes WHERE schemaname = 'ep'")
                    )
                ).scalars()
            )
            assert CANONICAL_INDEXES <= indexes
            assert (
                await connection.scalar(
                    text(
                        "SELECT am.amname FROM pg_class c "
                        "JOIN pg_am am ON am.oid = c.relam "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'ep' AND c.relname = 'error_nodes_embedding_hnsw'"
                    )
                )
                == "hnsw"
            )
            triggers = set(
                (
                    await connection.execute(
                        text(
                            "SELECT t.tgname FROM pg_trigger t "
                            "JOIN pg_class c ON c.oid = t.tgrelid "
                            "JOIN pg_namespace n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = 'ep' AND NOT t.tgisinternal"
                        )
                    )
                ).scalars()
            )
            assert triggers == {f"{table}_append_only" for table in APPEND_ONLY_TABLES}
            generated = await connection.scalar(
                text(
                    "SELECT is_generated FROM information_schema.columns "
                    "WHERE table_schema = 'ep' AND table_name = 'error_nodes' AND column_name = 'fts'"
                )
            )
            assert generated == "ALWAYS"
            user_fks = await connection.scalar(
                text(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE contype = 'f' AND connamespace = 'ep'::regnamespace "
                    "AND confrelid = 'users'::regclass"
                )
            )
            assert user_fks == 12

            await connection.run_sync(downgrade_migration)
            assert await connection.scalar(text("SELECT to_regnamespace('ep') IS NULL"))
            assert await connection.scalar(
                text("SELECT to_regproc('ep.ep_reject_mutation') IS NULL")
            )
            assert await connection.scalar(text("SELECT to_regclass('ep.error_nodes') IS NULL"))
            assert await connection.scalar(
                text("SELECT to_regclass('ep.provider_credentials') IS NULL")
            )

            await connection.run_sync(apply_migration)
            assert await connection.scalar(text("SELECT to_regnamespace('ep') IS NOT NULL"))
    finally:
        await engine.dispose()


@pytest.mark.needs_postgres
async def test_append_only_triggers_block_update_and_delete(
    pg_engine: AsyncEngine, pg_user: int
) -> None:
    async with pg_engine.begin() as connection:
        card_id = uuid.uuid4()
        word_id = uuid.uuid4()
        game_id = uuid.uuid4()
        await connection.execute(
            text(
                "INSERT INTO ep.spoken_cards (id, user_id, source, prompt_cue, target_sentence) "
                "VALUES (:id, :user_id, 'manual', 'cue', 'sentence')"
            ),
            {"id": card_id, "user_id": pg_user},
        )
        await connection.execute(
            text(
                "INSERT INTO ep.words (id, user_id, term, term_norm, status) "
                "VALUES (:id, :user_id, 'thorough', 'thorough', 'ready')"
            ),
            {"id": word_id, "user_id": pg_user},
        )
        await connection.execute(
            text(
                "INSERT INTO ep.word_game_sessions (id, user_id, mode) "
                "VALUES (:id, :user_id, 'endless')"
            ),
            {"id": game_id, "user_id": pg_user},
        )
        spoken_log = await connection.scalar(
            text(
                "INSERT INTO ep.spoken_review_logs "
                "(card_id, user_id, rating, mode, review_datetime_utc) "
                "VALUES (:card_id, :user_id, 3, 'active_drill', now()) RETURNING id"
            ),
            {"card_id": card_id, "user_id": pg_user},
        )
        word_log = await connection.scalar(
            text(
                "INSERT INTO ep.word_review_logs "
                "(word_id, user_id, rating, mode, review_datetime_utc) "
                "VALUES (:word_id, :user_id, 3, 'game_due', now()) RETURNING id"
            ),
            {"word_id": word_id, "user_id": pg_user},
        )
        answer = await connection.scalar(
            text(
                "INSERT INTO ep.word_game_answers (session_id, word_id, step) "
                "VALUES (:game_id, :word_id, 'listen') RETURNING id"
            ),
            {"game_id": game_id, "word_id": word_id},
        )

        for statement, params in (
            ("UPDATE ep.spoken_review_logs SET rating = 4 WHERE id = :id", {"id": spoken_log}),
            ("DELETE FROM ep.spoken_review_logs WHERE id = :id", {"id": spoken_log}),
            ("UPDATE ep.word_review_logs SET rating = 4 WHERE id = :id", {"id": word_log}),
            ("DELETE FROM ep.word_review_logs WHERE id = :id", {"id": word_log}),
            ("UPDATE ep.word_game_answers SET chosen = 'x' WHERE id = :id", {"id": answer}),
            ("DELETE FROM ep.word_game_answers WHERE id = :id", {"id": answer}),
        ):
            with pytest.raises(sa.exc.DBAPIError, match="append-only"):
                async with connection.begin_nested():
                    await connection.execute(text(statement), params)

        await connection.execute(text("SET LOCAL ep.append_only_maintenance = 'on'"))
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            async with connection.begin_nested():
                await connection.execute(
                    text("UPDATE ep.spoken_review_logs SET rating = 4 WHERE id = :id"),
                    {"id": spoken_log},
                )
        deleted = await connection.execute(
            text("DELETE FROM ep.word_game_answers WHERE id = :id"), {"id": answer}
        )
        assert deleted.rowcount == 1


@pytest.mark.needs_postgres
async def test_hybrid_search_uses_pgvector_and_iterative_scan(
    pg_engine: AsyncEngine, pg_user: int
) -> None:
    async with pg_engine.begin() as connection:
        other_user_id = await create_user(connection)
    factory = session_factory(pg_engine)
    async with factory() as session:
        ids = {}
        for index, (taxonomy, pattern, description) in enumerate(
            [
                ("stress_timing", "stress timing", "syllable-timed rhythm"),
                ("vowel_collapse", "ship vs sheep", "short versus long vowel"),
                ("pb_epenthesis", "epenthetic vowel", "extra i in school"),
            ]
        ):
            node = await repo.upsert_error_node(
                session,
                user_id=pg_user,
                taxonomy=taxonomy,
                pattern_key=pattern,
                description=description,
                embedding=unit_embedding(1536, index),
            )
            ids[pattern] = node.id
        other = await repo.upsert_error_node(
            session,
            user_id=other_user_id,
            taxonomy="stress_timing",
            pattern_key="stress timing",
            description="another learner's identical node",
            embedding=unit_embedding(1536, 0),
        )
        assert other.id != ids["stress timing"]
        await session.flush()

        matches = await find_similar_error_nodes(
            session,
            pg_user,
            "stress timing",
            k=2,
            embedding=unit_embedding(1536, 0),
        )
        assert len(matches) == 2
        assert matches[0].node.id == ids["stress timing"]
        assert all(match.node.user_id == pg_user for match in matches)
        assert matches[0].vector_rank == 1
        assert matches[0].fts_rank == 1
        setting = await session.scalar(text("SELECT current_setting('hnsw.iterative_scan')"))
        assert setting == "relaxed_order"

        filtered = await find_similar_error_nodes(
            session,
            pg_user,
            "stress timing",
            k=5,
            taxonomy="pb_epenthesis",
            embedding=unit_embedding(1536, 0),
        )
        assert [match.node.taxonomy for match in filtered] == ["pb_epenthesis"]


@pytest.mark.needs_postgres
async def test_pg_dump_matches_the_canonical_block(
    pg_engine: AsyncEngine, postgres_url: str
) -> None:
    binary = shutil.which("pg_dump")
    if binary is None:
        pytest.skip("pg_dump is not installed on this machine")
    url = sa.engine.make_url(postgres_url)
    environment = dict(os.environ)
    if url.password:
        environment["PGPASSWORD"] = url.password
    completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [
            binary,
            "--schema-only",
            "--no-owner",
            "--no-privileges",
            "-n",
            "ep",
            "-h",
            str(url.host or "localhost"),
            "-p",
            str(url.port or 5432),
            "-U",
            str(url.username or "postgres"),
            "-d",
            str(url.database or "postgres"),
        ],
        capture_output=True,
        check=True,
        env=environment,
        text=True,
    )
    dump = completed.stdout
    normalised = normalise_pg_dump(dump)

    canonical = parse_tables(canonical_statements())
    canonical_indexes = parse_indexes(canonical_statements())
    assert set(normalised.tables) == set(EP_TABLES)
    for table_name, expected in canonical.items():
        actual = normalised.tables[table_name]
        assert actual.columns == expected.columns, f"{table_name}: column/type drift in pg_dump"
        assert actual.primary_key == expected.primary_key
        assert actual.uniques == expected.uniques
        assert actual.foreign_keys == expected.foreign_keys
        assert check_signatures(actual.checks) == check_signatures(
            expected.checks
        ), f"{table_name}: CHECK constraints diverged"
    assert (
        normalised.indexes == canonical_indexes
    ), "index drift between pg_dump and the canonical block"
    assert normalised.user_foreign_keys == set(USER_TABLES)
    assert "CREATE FUNCTION" in dump
    assert dump.count("CREATE TRIGGER") == 3


@dataclass(frozen=True)
class DumpSchema:
    """A ``pg_dump --schema-only -n ep`` reduced to the canonical vocabulary."""

    tables: Mapping[str, TableSpec]
    indexes: Mapping[str, IndexSpec]
    user_foreign_keys: frozenset[str]


_DUMP_TABLE_RE = re.compile(
    r"^CREATE TABLE ep\.(?P<name>\w+) \(\n(?P<body>.*?)\n\);$",
    re.MULTILINE | re.DOTALL,
)
_DUMP_ALTER_RE = re.compile(
    r"^ALTER TABLE ONLY ep\.(?P<table>\w+)\s+ADD CONSTRAINT \S+ (?P<body>.+?);\s*$",
    re.MULTILINE | re.DOTALL,
)


def normalise_pg_dump(dump: str) -> DumpSchema:
    """Reduce a ``pg_dump`` output to the vocabulary used by the canonical parser."""
    tables: dict[str, TableSpec] = {}
    user_foreign_keys: set[str] = set()
    for match in _DUMP_TABLE_RE.finditer(dump):
        name = match.group("name")
        columns: dict[str, ColumnSpec] = {}
        primary_key: tuple[str, ...] = ()
        inline_primary: list[str] = []
        uniques: set[tuple[str, ...]] = set()
        foreign_keys: dict[str, str] = {}
        checks: list[str] = []
        for item in split_top_level(match.group("body")):
            stripped = item.strip()
            if stripped.startswith("CONSTRAINT ") or stripped.upper().startswith(
                ("PRIMARY KEY", "UNIQUE", "CHECK")
            ):
                kind, payload = _parse_constraint(stripped, name)
                if kind == "primary_key":
                    primary_key = payload
                elif kind == "unique":
                    uniques.add(payload)
                elif kind == "check":
                    checks.append(payload)
                continue
            column_name, column = _parse_column(stripped, name)
            columns[column_name] = column
            checks.extend(extract_checks(stripped))
            reference = extract_reference(stripped)
            if reference is not None:
                foreign_keys[column_name] = reference
            if re.search(r"\bPRIMARY KEY\b", stripped, re.IGNORECASE):
                inline_primary.append(column_name)
        for pk_column in inline_primary:
            columns[pk_column] = replace(columns[pk_column], not_null=True)
        tables[name] = TableSpec(
            name=name,
            columns=columns,
            primary_key=primary_key or tuple(inline_primary),
            uniques=frozenset(uniques),
            foreign_keys=dict(foreign_keys),
            checks=tuple(checks),
        )
    for match in _DUMP_ALTER_RE.finditer(dump):
        table = match.group("table")
        body = match.group("body").strip()
        kind, payload = _parse_constraint(body, table)
        spec = tables[table]
        if kind == "primary_key":
            tables[table] = TableSpec(
                name=spec.name,
                columns=spec.columns,
                primary_key=payload,
                uniques=spec.uniques,
                foreign_keys=spec.foreign_keys,
                checks=spec.checks,
            )
        elif kind == "unique":
            tables[table] = TableSpec(
                name=spec.name,
                columns=spec.columns,
                primary_key=spec.primary_key,
                uniques=spec.uniques | {payload},
                foreign_keys=spec.foreign_keys,
                checks=spec.checks,
            )
        elif kind == "foreign_key":
            column, target = payload
            target = _qualify_target(target)
            if target is None:
                user_foreign_keys.add(table)
                continue
            foreign_keys = dict(spec.foreign_keys)
            foreign_keys[column] = target
            tables[table] = TableSpec(
                name=spec.name,
                columns=spec.columns,
                primary_key=spec.primary_key,
                uniques=spec.uniques,
                foreign_keys=foreign_keys,
                checks=spec.checks,
            )
    index_statements = [
        statement.rstrip(";")
        for statement in re.findall(
            r"^CREATE (?:UNIQUE )?INDEX\s+.*?;", dump, re.MULTILINE | re.DOTALL
        )
    ]
    indexes = parse_indexes(index_statements)
    return DumpSchema(
        tables=tables,
        indexes=indexes,
        user_foreign_keys=frozenset(user_foreign_keys),
    )


def _qualify_target(target: str) -> str | None:
    """Normalise a dump reference: ``None`` for the external ``users.id`` key."""
    table, _, column = target.rpartition(".")
    table = re.sub(r"^(?:public|pg_catalog)\.", "", table)
    if table == "users":
        return None
    if "." not in table:
        table = f"ep.{table}"
    return f"{table}.{column}"


#: A ``pg_dump --schema-only -n ep`` fragment in the shape PostgreSQL 16 really prints
#: (search_path empty, casts on defaults, ``= ANY (ARRAY[...])`` for ``IN`` lists, FKs in
#: ``ALTER TABLE ONLY``).  It exercises the normaliser offline — the live comparison is
#: the ``needs_postgres`` test above.
SYNTHETIC_DUMP = """\
--
-- PostgreSQL database dump
--

CREATE TABLE ep.voice_sessions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id integer NOT NULL,
    upstream_conversation_id text,
    kind text NOT NULL,
    engine text DEFAULT 'cascade'::text NOT NULL,
    persona text,
    scenario text,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    ended_at timestamp with time zone,
    audit_status text DEFAULT 'pending'::text NOT NULL,
    CONSTRAINT voice_sessions_kind_check CHECK (
        (kind = ANY (ARRAY['conversation'::text, 'roleplay'::text, 'four_three_two'::text,
        'review'::text, 'drill'::text, 'human_upload'::text, 'episode'::text]))
    ),
    CONSTRAINT voice_sessions_engine_check CHECK (
        (engine = ANY (ARRAY['cascade'::text, 'realtime'::text, 'text'::text, 'none'::text]))
    ),
    CONSTRAINT voice_sessions_audit_status_check CHECK (
        (audit_status = ANY (ARRAY['pending'::text, 'partial'::text, 'complete'::text,
        'timeout'::text]))
    )
);

CREATE TABLE ep.spoken_cards (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id integer NOT NULL,
    error_node_id uuid,
    source text NOT NULL,
    prompt_cue text NOT NULL,
    target_sentence text NOT NULL,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    status text DEFAULT 'proposed'::text NOT NULL
);

ALTER TABLE ONLY ep.voice_sessions
    ADD CONSTRAINT voice_sessions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY ep.spoken_cards
    ADD CONSTRAINT spoken_cards_pkey PRIMARY KEY (id);

ALTER TABLE ONLY ep.spoken_cards
    ADD CONSTRAINT spoken_cards_error_node_id_fkey FOREIGN KEY (error_node_id)
        REFERENCES ep.error_nodes(id) ON DELETE SET NULL;

ALTER TABLE ONLY ep.voice_sessions
    ADD CONSTRAINT voice_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id);

CREATE INDEX spoken_cards_due ON ep.spoken_cards USING btree (user_id, status, due_at);

CREATE INDEX error_nodes_embedding_hnsw ON ep.error_nodes USING hnsw
    (embedding vector_cosine_ops);

CREATE INDEX error_nodes_fts ON ep.error_nodes USING gin (fts);
"""


def test_pg_dump_normaliser_reads_a_realistic_fragment() -> None:
    """The dump normaliser is exercised offline; only the live pg_dump run is skipped."""
    schema = normalise_pg_dump(SYNTHETIC_DUMP)
    canonical = parse_tables(canonical_statements())

    assert set(schema.tables) == {"voice_sessions", "spoken_cards"}
    voice = schema.tables["voice_sessions"]
    assert voice.columns == canonical["voice_sessions"].columns
    assert voice.primary_key == ("id",)
    assert check_signatures(voice.checks) == check_signatures(canonical["voice_sessions"].checks)
    assert schema.user_foreign_keys == {"voice_sessions"}

    cards = schema.tables["spoken_cards"]
    assert cards.columns["tags"].type == "text[]"
    assert cards.columns["tags"].default == "{}"
    assert cards.foreign_keys == {"error_node_id": "ep.error_nodes.id"}
    assert cards.primary_key == ("id",)

    assert schema.indexes["spoken_cards_due"].method == "btree"
    assert schema.indexes["spoken_cards_due"].columns == "user_id, status, due_at"
    assert schema.indexes["error_nodes_embedding_hnsw"].method == "hnsw"
    assert schema.indexes["error_nodes_fts"].method == "gin"
