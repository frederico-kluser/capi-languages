"""Create ``ep.provider_credentials``: the encrypted BYOK keys (plan §2).

Revision ID: 0065_ep_provider_credentials
Revises: 0064_ep_schema

The table is the 17th of the canonical ``ep`` schema (ROADMAP §3.5).  It stores
one row per provider with the AES-256-GCM envelope of
:mod:`app.ext.providers.crypto`; the master key lives outside the database and
the clear-text key is never written here.

The revision keeps its own frozen copy of the canonical DDL, exactly like
``0064_ep_schema``: a migration must keep applying what it applied the day it
was written.  ``backend/tests_ext/test_db.py`` compares the statement with the
canonical block and fails when they drift apart, which forces a **new** revision
instead of a silent rewrite of history.

Downgrade drops the table (and its primary-key index) and nothing else.
"""

from __future__ import annotations

from alembic import op

revision = "0065_ep_provider_credentials"
down_revision = "0064_ep_schema"
branch_labels = None
depends_on = None

#: Frozen copy of the canonical ``CREATE TABLE ep.provider_credentials`` statement
#: of ROADMAP §3.5 (byte-for-byte after whitespace normalisation).
EP_DDL: tuple[str, ...] = (
    """CREATE TABLE ep.provider_credentials (
  provider      text PRIMARY KEY,
  ciphertext    text NOT NULL,
  last4         text NOT NULL,
  key_version   int  NOT NULL DEFAULT 1,
  validated_at  timestamptz,
  updated_at    timestamptz NOT NULL DEFAULT now(),
  metadata_json jsonb NOT NULL DEFAULT '{}'
)""",
)

#: Objects removed by :func:`downgrade`.
EP_DOWNGRADE: tuple[str, ...] = ("DROP TABLE ep.provider_credentials",)


def upgrade() -> None:
    """Create the BYOK credential table (ROADMAP §3.5)."""
    for statement in EP_DDL:
        op.execute(statement)


def downgrade() -> None:
    """Drop the BYOK credential table."""
    for statement in EP_DOWNGRADE:
        op.execute(statement)
