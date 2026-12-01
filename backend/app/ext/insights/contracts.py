"""Canonical contracts of the synthesizer (ROADMAP §4.1, §3.8, §7 T3.5).

Three generated artifacts drive this package and none of them is copied into code:

* ``content/schemas/session_insights.json`` — the JSON Schema the provider must
  answer with. It is sent verbatim to :meth:`LLMRouter.structured`;
* ``packages/contracts/models/session_insights.py`` — the Pydantic model generated
  from that schema (T1.1). ``packages/contracts`` has no ``__init__.py`` on purpose
  (the generators write plain files), so the model is loaded by path and cached;
* ``config/flags.yaml['insights']`` — the caps of §3.6 (``max_patterns``,
  ``max_collocations``, ``cards``, ``activities``).

``insight_limits`` merges the two sources: the flags win when they define a cap, and
the schema supplies the ones §3.6 does not enumerate (``strengths``,
``suggested_words``, ``next_session_focus``). Nothing here hardcodes a limit.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.ext.core.config import flags, repo_root
from app.ext.insights.errors import InsightsConfigError

#: Canonical JSON Schema of the synthesizer answer (ROADMAP §4.1).
SCHEMA_PATH = "content/schemas/session_insights.json"

#: Pydantic model generated from :data:`SCHEMA_PATH` by ``scripts/gen_models.py``.
MODEL_PATH = "packages/contracts/models/session_insights.py"

#: Import name used for the generated module (never imported as a real package).
MODEL_MODULE = "app.ext.insights._generated_session_insights"

#: Schema array -> ``flags.yaml['insights']`` key that caps it (§3.6).
FLAG_CAPS: dict[str, str] = {
    "error_patterns": "max_patterns",
    "collocations_missed": "max_collocations",
    "cards": "cards",
    "activities": "activities",
}


def _require_file(relative_path: str) -> Path:
    path = repo_root() / relative_path
    if not path.is_file():
        raise InsightsConfigError(
            f"missing canonical contract {relative_path!r} at {path}; run "
            "`python scripts/roadmap_sync.py --write` and `scripts/gen_models.py --write`"
        )
    return path


@lru_cache(maxsize=1)
def insights_schema() -> dict[str, Any]:
    """The ``session_insights`` JSON Schema, exactly as committed (read-only)."""
    path = _require_file(SCHEMA_PATH)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise InsightsConfigError(f"{SCHEMA_PATH} is not valid JSON: {error}") from error
    if not isinstance(document, dict) or not document.get("properties"):
        raise InsightsConfigError(f"{SCHEMA_PATH} is not a JSON Schema object")
    return document


@lru_cache(maxsize=1)
def session_insights_model() -> Any:
    """The generated Pydantic ``SessionInsights`` model (loaded by path and cached).

    ``packages/contracts/models`` is a directory of generated modules, not an
    importable package, so the file is executed under a private module name. The
    class is only ever used through ``model_validate`` and ``model_dump``, which is
    why the return type is :data:`typing.Any`.
    """
    path = _require_file(MODEL_PATH)
    spec = importlib.util.spec_from_file_location(MODEL_MODULE, path)
    if spec is None or spec.loader is None:  # pragma: no cover - corrupt install
        raise InsightsConfigError(f"cannot load the generated model at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODEL_MODULE] = module
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 - a broken generated file is config
        raise InsightsConfigError(
            f"cannot execute the generated model at {path}: {error}"
        ) from error
    model = getattr(module, "SessionInsights", None)
    if model is None:
        raise InsightsConfigError(f"{MODEL_PATH} does not define SessionInsights")
    return model


def _max_items(schema: dict[str, Any], name: str) -> int:
    prop = (schema.get("properties") or {}).get(name) or {}
    value = prop.get("maxItems")
    if isinstance(value, int):
        return value
    raise InsightsConfigError(f"{SCHEMA_PATH}.properties.{name} has no maxItems")


def insight_limits() -> dict[str, Any]:
    """Array caps of the answer: ``flags.yaml['insights']`` first, schema otherwise."""
    schema = insights_schema()
    configured = dict(flags().get("insights") or {})
    limits: dict[str, Any] = {}
    for name, flag_key in FLAG_CAPS.items():
        fallback = _max_items(schema, name)
        value = configured.get(flag_key, fallback)
        if name in {"cards", "activities"}:
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise InsightsConfigError(
                    f"config/flags.yaml['insights']['{flag_key}'] must be [min, max], "
                    f"got {value!r}"
                )
            limits[name] = [int(value[0]), int(value[1])]
        else:
            limits[name] = int(value)
    for name in ("strengths", "suggested_words", "next_session_focus"):
        limits[name] = _max_items(schema, name)
    limits["severity"] = [1, 3]
    return limits


__all__ = [
    "FLAG_CAPS",
    "MODEL_MODULE",
    "MODEL_PATH",
    "SCHEMA_PATH",
    "insight_limits",
    "insights_schema",
    "session_insights_model",
]
