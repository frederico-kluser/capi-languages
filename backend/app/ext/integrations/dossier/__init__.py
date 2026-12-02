"""Human-tutor dossier (ROADMAP §3.2, §6.3, §7 T7.5).

Public surface of the package:

* :mod:`app.ext.integrations.dossier.service` — period resolution, evidence read,
  deterministic generation and the period-addressed cache;
* :mod:`app.ext.integrations.dossier.schemas` — the typed document, the Markdown and
  the plain-text versions of the export;
* :mod:`app.ext.integrations.dossier.store` — the JSON cache over T3.4's object store.

The package never calls a paid provider and never writes learner data: it only
renders what the platform already measured.
"""

from __future__ import annotations

from app.ext.integrations.dossier.config import DossierConfig, load_config
from app.ext.integrations.dossier.errors import (
    DossierConfigError,
    DossierError,
    DossierEvidenceError,
    DossierNotFoundError,
)
from app.ext.integrations.dossier.period import (
    DossierPeriod,
    PeriodKind,
    resolve_period,
)
from app.ext.integrations.dossier.schemas import (
    SCHEMA_VERSION,
    DossierOut,
    DossierResponse,
)
from app.ext.integrations.dossier.service import (
    GeneratedDossier,
    export,
    generate,
    get_cached,
)
from app.ext.integrations.dossier.store import (
    DossierCacheEntry,
    DossierStore,
    get_dossier_store,
    set_dossier_store,
)

__all__ = [
    "SCHEMA_VERSION",
    "DossierCacheEntry",
    "DossierConfig",
    "DossierConfigError",
    "DossierError",
    "DossierEvidenceError",
    "DossierNotFoundError",
    "DossierOut",
    "DossierPeriod",
    "DossierResponse",
    "DossierStore",
    "GeneratedDossier",
    "PeriodKind",
    "export",
    "generate",
    "get_cached",
    "get_dossier_store",
    "load_config",
    "resolve_period",
    "set_dossier_store",
]
