"""Persistence layer for the ``ep`` schema (ROADMAP §3.5, ADR-007)."""

from app.ext.db.models import ExtBase
from app.ext.db.session import (
    create_ext_engine,
    dispose_engine,
    session_scope,
)

__all__ = ["ExtBase", "create_ext_engine", "dispose_engine", "session_scope"]
