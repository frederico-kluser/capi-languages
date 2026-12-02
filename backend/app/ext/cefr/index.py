"""PB→EN interference index of one learner/week (ROADMAP §7 T7.2, §4.2).

The index answers *how much of the learner's spoken output is still shaped by
Brazilian-Portuguese interference*.  It is one number in
``ep.cefr_snapshots.pb_interference_index`` and its definition is a contract
(paste-ready ADR in ``.work/roadmap/T7.2.md``):

    R_t = Σ_{n ∈ N_t} recurrence_count(n) · (1 − clamp(ewma_mastery(n)))
    I   = 100 · Σ_{t ∈ taxonomies} weight(t) · R_t / W

where

* ``N_t`` are the ``ep.error_nodes`` of taxonomy ``t`` that were **observed in the
  snapshot week** (``last_seen_at`` inside the week — the caller applies the
  window; this module is pure and only sees the rows it is given);
* ``recurrence_count`` is the canonical cumulative count of §3.5 — how often the
  pattern has been observed — and ``ewma_mastery`` is the canonical 0..1
  "weakness" of the node, so a mastered node stops contributing instead of
  keeping the learner's index high forever;
* ``weight(t)`` is the evidence-reliability class of the taxonomy, derived from
  the canonical ``detect`` field of ``content/taxonomy/keys.yaml``: a measured
  acoustic deviation weighs more than a text pattern inferred from a transcript
  (``acoustic`` 1.0 · ``acoustic_prosody`` 0.9 · ``text`` 0.8 ·
  ``text_context`` 0.6).  ``flags.yaml['cefr']['interference_weights']`` can
  override any entry; the defaults below are the documented fallback;
* ``W`` is the number of **learner words spoken in the week** (the normalizer of
  §4), so the index reads as *weighted recurrences per 100 spoken words* and
  does not grow just because the learner talks more.

A week with no spoken words has no defined index: the result is ``None`` instead
of an invented zero.  The same holds when the week has no error node at all —
zero recurrence is a real, defensible 0.0 there, so it is reported.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.ext.core import config as ext_config
from app.ext.db.models import TAXONOMY_KEYS

#: The eight PB→EN taxonomies of §4.2, from the canonical ORM constants.
TAXONOMIES: tuple[str, ...] = tuple(TAXONOMY_KEYS)

#: Evidence weight by ``detect`` class of ``content/taxonomy/keys.yaml``.
#: Measured evidence outweighs inferred text evidence (principle P3).
DETECT_WEIGHTS: dict[str, float] = {
    "acoustic": 1.0,
    "acoustic_prosody": 0.9,
    "text": 0.8,
    "text_context": 0.6,
}

#: Fallback weight per taxonomy when ``keys.yaml`` cannot be read.
DEFAULT_TAXONOMY_WEIGHTS: dict[str, float] = {
    "pb_epenthesis": 1.0,
    "pb_palatalization": 1.0,
    "vowel_collapse": 1.0,
    "stress_timing": 0.9,
    "pro_drop_syntax": 0.8,
    "passive_overlap": 0.8,
    "collocation_gap": 0.8,
    "pragmatic_hedging": 0.6,
}

#: ``NUMERIC(6, 4)`` ceiling of ``ep.cefr_snapshots.pb_interference_index`` (§3.5).
MAX_INDEX = 99.9999

#: Editorial content with the ``detect`` class of every taxonomy (§4.2).
TAXONOMY_KEYS_PATH = "content/taxonomy/keys.yaml"


class InterferenceError(ValueError):
    """A row or a weight table cannot produce the documented index."""


@dataclass(frozen=True, slots=True)
class ErrorObservation:
    """One ``ep.error_nodes`` row, as the index needs it (pure value object)."""

    taxonomy: str
    recurrence_count: int = 1
    ewma_mastery: float = 0.0

    @classmethod
    def from_row(cls, row: Any) -> ErrorObservation:
        """Read the three canonical fields from an ORM row (or a mapping)."""
        if isinstance(row, Mapping):
            taxonomy = row.get("taxonomy")
            recurrence = row.get("recurrence_count", 1)
            mastery = row.get("ewma_mastery", 0.0)
        else:
            taxonomy = getattr(row, "taxonomy", None)
            recurrence = getattr(row, "recurrence_count", 1)
            mastery = getattr(row, "ewma_mastery", 0.0)
        return cls(
            taxonomy=str(taxonomy or ""),
            recurrence_count=int(recurrence or 0),
            ewma_mastery=float(mastery or 0.0),
        )


@dataclass(frozen=True, slots=True)
class TaxonomyRecurrence:
    """The weighted recurrence one taxonomy contributes to the index."""

    taxonomy: str
    nodes: int
    recurrence: float
    weight: float

    @property
    def weighted(self) -> float:
        """``weight · recurrence`` — the numerator term of the formula."""
        return self.weight * self.recurrence

    def as_dict(self) -> dict[str, Any]:
        return {
            "taxonomy": self.taxonomy,
            "nodes": self.nodes,
            "recurrence": round(self.recurrence, 4),
            "weight": round(self.weight, 4),
            "weighted": round(self.weighted, 4),
        }


@dataclass(frozen=True, slots=True)
class InterferenceIndex:
    """The index of one week plus the per-taxonomy breakdown (testable evidence)."""

    index: float | None
    spoken_words: float
    weighted_recurrence: float
    taxonomies: tuple[TaxonomyRecurrence, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready payload (``pb_interference_index`` + the log detail)."""
        return {
            "pb_interference_index": self.index,
            "spoken_words": self.spoken_words,
            "weighted_recurrence": round(self.weighted_recurrence, 4),
            "taxonomies": [item.as_dict() for item in self.taxonomies],
        }


def _clamp_mastery(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _validate_weight(taxonomy: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InterferenceError(
            f"weight of taxonomy {taxonomy!r} must be a positive number, got {value!r}"
        )
    number = float(value)
    if not number > 0.0:
        raise InterferenceError(
            f"weight of taxonomy {taxonomy!r} must be positive, got {number}"
        )
    return number


def _detect_weights_from_keys() -> dict[str, float]:
    """The canonical weights implied by ``keys.yaml`` (fallback: the defaults)."""
    try:
        document = ext_config.read_yaml(TAXONOMY_KEYS_PATH)
    except ext_config.ConfigError:  # pragma: no cover - deployment guard
        return dict(DEFAULT_TAXONOMY_WEIGHTS)
    node = document.get("taxonomy")
    if not isinstance(node, Mapping):
        return dict(DEFAULT_TAXONOMY_WEIGHTS)
    weights = dict(DEFAULT_TAXONOMY_WEIGHTS)
    for taxonomy in TAXONOMIES:
        entry = node.get(taxonomy)
        detect = entry.get("detect") if isinstance(entry, Mapping) else None
        if isinstance(detect, str) and detect in DETECT_WEIGHTS:
            weights[taxonomy] = DETECT_WEIGHTS[detect]
    return weights


def taxonomy_weights(flags_data: Mapping[str, Any] | None = None) -> dict[str, float]:
    """Weights of the eight taxonomies (``keys.yaml`` detect class + overrides).

    ``flags.yaml['cefr']['interference_weights']`` is optional: an entry overrides
    the weight of the named taxonomy and every missing taxonomy keeps its
    canonical fallback, so a deployment never has to restate the whole table.
    """
    weights = _detect_weights_from_keys()
    data = flags_data if flags_data is not None else ext_config.flags()
    override = (data.get("cefr") or {}).get("interference_weights")
    if override is None:
        return weights
    if not isinstance(override, Mapping):
        raise InterferenceError(
            "flags.yaml['cefr']['interference_weights'] must be a mapping of "
            f"taxonomy -> weight, got {override!r}"
        )
    for taxonomy, value in override.items():
        if str(taxonomy) not in weights:
            raise InterferenceError(
                f"unknown taxonomy {taxonomy!r} in flags.yaml['cefr']"
                "['interference_weights']; known: {sorted(weights)}"
            )
        weights[str(taxonomy)] = _validate_weight(str(taxonomy), value)
    return weights


def interference_index(
    observations: Iterable[ErrorObservation],
    *,
    spoken_words: float,
    weights: Mapping[str, float] | None = None,
) -> InterferenceIndex:
    """Compute the documented index of one snapshot week (pure).

    ``observations`` are the error nodes **observed in the week**; the caller owns
    the temporal window (``ep.error_nodes.last_seen_at``).  ``spoken_words`` is the
    learner word count of the same week; ``None`` is returned as ``index`` when it
    is zero, because the formula has no denominator then.
    """
    if isinstance(spoken_words, bool) or not isinstance(spoken_words, (int, float)):
        raise InterferenceError(f"spoken_words must be a number, got {spoken_words!r}")
    if spoken_words < 0:
        raise InterferenceError(f"spoken_words cannot be negative, got {spoken_words}")
    table = dict(weights) if weights is not None else taxonomy_weights()
    grouped: dict[str, list[float]] = {taxonomy: [] for taxonomy in TAXONOMIES}
    for observation in observations:
        taxonomy = str(observation.taxonomy)
        if taxonomy not in grouped:
            raise InterferenceError(
                f"unknown PB→EN taxonomy {taxonomy!r}; known: {sorted(TAXONOMIES)}"
            )
        count = max(0, int(observation.recurrence_count))
        weakness = 1.0 - _clamp_mastery(observation.ewma_mastery)
        grouped[taxonomy].append(count * weakness)
    breakdown: list[TaxonomyRecurrence] = []
    total = 0.0
    for taxonomy in TAXONOMIES:
        values = grouped[taxonomy]
        recurrence = 0.0
        for value in values:
            recurrence += value
        weight = _validate_weight(taxonomy, table.get(taxonomy, 0.0))
        entry = TaxonomyRecurrence(
            taxonomy=taxonomy, nodes=len(values), recurrence=recurrence, weight=weight
        )
        breakdown.append(entry)
        total += entry.weighted
    denominator = float(spoken_words)
    if denominator <= 0.0:
        return InterferenceIndex(
            index=None,
            spoken_words=denominator,
            weighted_recurrence=round(total, 4),
            taxonomies=tuple(breakdown),
        )
    raw = 100.0 * total / denominator
    return InterferenceIndex(
        index=min(MAX_INDEX, round(raw, 4)),
        spoken_words=denominator,
        weighted_recurrence=round(total, 4),
        taxonomies=tuple(breakdown),
    )


__all__ = [
    "DEFAULT_TAXONOMY_WEIGHTS",
    "DETECT_WEIGHTS",
    "MAX_INDEX",
    "TAXONOMIES",
    "TAXONOMY_KEYS_PATH",
    "ErrorObservation",
    "InterferenceError",
    "InterferenceIndex",
    "TaxonomyRecurrence",
    "interference_index",
    "taxonomy_weights",
]
