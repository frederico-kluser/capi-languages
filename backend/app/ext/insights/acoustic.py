"""Acoustic evidence of the insights synthesizer v2 (ROADMAP §4.1, §7 T6.3).

The multimodal synthesizer may only speak about pronunciation when the platform
**measured** it (principle P3, R3 in §1).  The measurement lives in
``ep.utterances.azure_capt_json`` (T5.1), ``speechace_json`` (T5.2, only when the
budget profile enables it) and ``local_capt_json`` (optional CAPT), always as the
canonical ``content/schemas/acoustic_evidence.json`` document produced by
:mod:`app.ext.capt.normalize`.

This module is the read side of that contract:

* :func:`enabled_engines` — *which* engines the active budget profile pays for
  (``capt_cefr`` enables Speechace, ``capt_local`` enables the local CAPT);
* :func:`load_acoustic_evidence` — the persisted JSON validated again against the
  canonical model and cut down to the fields the prompt needs (overall scores and
  the measured ``deviations``).  A payload that does not satisfy the contract is
  logged and left out: no evidence is better than wrong evidence;
* :class:`AcousticDeviation` / :class:`AcousticUtterance` — typed, JSON-friendly
  views.  A deviation carries the four fields a pronunciation finding must be
  anchored to: ``utterance_id`` (via the utterance), ``word``, the expected/heard
  phonemes and the measured ``score``;
* :class:`AcousticIndex` / :meth:`AcousticIndex.anchor` — the anchor lookup the
  validator uses.  A finding that does not match a measured deviation is dropped;
* :func:`canonical_pattern_key` — the ``pattern_keys`` entry of
  ``content/taxonomy/pb_en.yaml`` that a deviation's ``rule`` points at, so the
  acoustic error node uses the canonical key or no node is created at all.

Nothing here invents a measurement, and nothing here calls a provider: the module
only parses what the CAPT track already persisted.
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from app.ext.core import config as ext_config
from app.ext.insights.errors import InsightsConfigError

logger = logging.getLogger(__name__)

#: ``ep.utterances`` column of each acoustic engine (canonical enum of the schema).
ENGINE_COLUMNS: dict[str, str] = {
    "azure": "azure_capt_json",
    "speechace": "speechace_json",
    "local": "local_capt_json",
}

#: Taxonomy keys whose only evidence is acoustic (ROADMAP §4.2).
ACOUSTIC_TAXONOMY_KEYS: tuple[str, ...] = (
    "pb_epenthesis",
    "pb_palatalization",
    "vowel_collapse",
    "stress_timing",
)

#: Overall scores copied from ``acoustic_evidence.overall`` into the prompt.
OVERALL_KEYS: tuple[str, ...] = (
    "accuracy_score",
    "fluency_score",
    "completeness_score",
    "prosody_score",
    "pron_score",
)

#: Editorial content with the canonical ``pattern_keys`` per taxonomy (T0.4).
PB_EN_PATH = "content/taxonomy/pb_en.yaml"

#: Documented ceiling of deviations per utterance sent to the model.
#:
#: ROADMAP §3.6 has no key for it yet, so a deployment can override it with
#: ``flags.yaml['insights']['acoustic_max_deviations']``; the default below is a
#: prompt-size guard, not a product threshold (proposal in ``.work/roadmap/T6.3.md``).
DEFAULT_MAX_DEVIATIONS = 40

#: Longest IPA/word/rule strings of the canonical schema.
MAX_IPA_CHARS = 120
MAX_WORD_CHARS = 64
MAX_RULE_CHARS = 120


def normalise_word(value: object) -> str:
    """Case-folded word without surrounding punctuation (anchor comparison)."""
    folded = unicodedata.normalize("NFKC", "" if value is None else str(value)).casefold()
    return " ".join(folded.strip(" .,!?;:'\"\u2018\u2019\u201c\u201d").split())


def normalise_ipa(value: object) -> str:
    """Whitespace-free IPA string (the measured fields are copied verbatim)."""
    folded = unicodedata.normalize("NFKC", "" if value is None else str(value)).strip()
    return "".join(folded.split())


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value)) if not isinstance(value, (int, float)) else float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return max(0.0, min(100.0, number))


def _text(value: object, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit]


def enabled_engines(profile_flags: Mapping[str, Any] | None = None) -> tuple[str, ...]:
    """Acoustic engines the active budget profile pays for (ROADMAP §2.5, T5.2).

    ``capt_primary`` always enables Azure (T5.1); ``capt_cefr`` enables the
    Speechace CEFR pass (T5.2, plan ``ultra``) and ``capt_local`` the optional
    local CAPT.  The flags come from ``config/flags.yaml`` — never hardcoded.
    """
    try:
        flags = dict(profile_flags) if profile_flags is not None else ext_config.profile_flags()
    except ext_config.ConfigError as error:
        raise InsightsConfigError(str(error)) from error
    engines: list[str] = []
    if flags.get("capt_primary", True):
        engines.append("azure")
    if flags.get("capt_cefr"):
        engines.append("speechace")
    if flags.get("capt_local"):
        engines.append("local")
    return tuple(engines)


@lru_cache(maxsize=8)
def pattern_keys(taxonomy: str) -> tuple[str, ...]:
    """The canonical ``pattern_keys`` of one taxonomy in ``content/taxonomy/pb_en.yaml``."""
    try:
        document = ext_config.read_yaml(PB_EN_PATH)
    except ext_config.ConfigError as error:
        raise InsightsConfigError(str(error)) from error
    taxonomy_node = document.get("taxonomy")
    if not isinstance(taxonomy_node, Mapping):
        raise InsightsConfigError(f"{PB_EN_PATH} has no 'taxonomy' mapping")
    node = taxonomy_node.get(taxonomy)
    keys = node.get("pattern_keys") if isinstance(node, Mapping) else None
    return tuple(str(key) for key in (keys or ()))


def canonical_pattern_key(deviation: AcousticDeviation) -> str:
    """The ``pattern_keys`` entry a measured deviation points at, or ``""``.

    ``taxonomy_map`` writes ``"<pattern_key>: <expected>→<heard>"`` as the rule;
    only a candidate that ``content/taxonomy/pb_en.yaml`` already declares is
    accepted, so the acoustic error node never invents a pattern key (P3, §4.2).
    """
    candidate = str(deviation.rule or "").split(":", 1)[0].strip()
    if not candidate:
        return ""
    return candidate if candidate in pattern_keys(deviation.taxonomy) else ""


@dataclass(frozen=True, slots=True)
class AcousticDeviation:
    """One measured phoneme/prosody deviation (``acoustic_evidence.deviations``)."""

    taxonomy: str
    word: str
    expected_ipa: str
    heard_ipa: str
    score: float
    rule: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "taxonomy": self.taxonomy,
            "word": self.word,
            "expected_ipa": self.expected_ipa,
            "heard_ipa": self.heard_ipa,
            "score": round(float(self.score), 2),
            "rule": self.rule,
        }

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> AcousticDeviation:
        """Parse one deviation of the canonical document (or of a fixture)."""
        return cls(
            taxonomy=_text(payload.get("taxonomy"), 40),
            word=_text(payload.get("word"), MAX_WORD_CHARS),
            expected_ipa=_text(payload.get("expected_ipa"), MAX_IPA_CHARS),
            heard_ipa=_text(payload.get("heard_ipa"), MAX_IPA_CHARS),
            score=_number(payload.get("score")) or 0.0,
            rule=_text(payload.get("rule"), MAX_RULE_CHARS),
        )


@dataclass(frozen=True, slots=True)
class AcousticUtterance:
    """The measured acoustic evidence of one learner turn (one engine)."""

    utterance_id: str
    engine: str
    mode: str
    overall: Mapping[str, Any] = field(default_factory=dict)
    deviations: tuple[AcousticDeviation, ...] = ()
    reference_text: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "utterance_id": self.utterance_id,
            "engine": self.engine,
            "mode": self.mode,
            "reference_text": self.reference_text,
            "overall": dict(self.overall),
            "deviations": [item.as_dict() for item in self.deviations],
        }

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> AcousticUtterance:
        """Parse one compact acoustic-evidence entry (prompt payload shape)."""
        utterance_id = str(payload.get("utterance_id") or "").strip()
        if not utterance_id:
            raise InsightsConfigError("acoustic evidence entry has no utterance_id")
        engine = str(payload.get("engine") or "")
        if engine not in ENGINE_COLUMNS:
            raise InsightsConfigError(f"unknown acoustic engine {engine!r}")
        raw_overall = payload.get("overall")
        overall: dict[str, Any] = {}
        if isinstance(raw_overall, Mapping):
            for key in OVERALL_KEYS:
                value = _number(raw_overall.get(key))
                if value is not None:
                    overall[key] = round(value, 4)
        deviations = tuple(
            AcousticDeviation.from_mapping(item)
            for item in (payload.get("deviations") or ())
            if isinstance(item, Mapping)
        )
        return cls(
            utterance_id=utterance_id,
            engine=engine,
            mode=str(payload.get("mode") or ""),
            overall=overall,
            deviations=deviations,
            reference_text=None if payload.get("reference_text") is None else str(payload["reference_text"]),
        )


@dataclass(frozen=True, slots=True)
class AcousticIndex:
    """The measured deviations of a session, indexed by ``utterance_id``."""

    entries: Mapping[str, tuple[AcousticUtterance, ...]] = field(default_factory=dict)

    @classmethod
    def from_utterances(cls, utterances: Sequence[AcousticUtterance]) -> AcousticIndex:
        grouped: dict[str, list[AcousticUtterance]] = {}
        for item in utterances:
            grouped.setdefault(item.utterance_id, []).append(item)
        return cls(entries={key: tuple(value) for key, value in grouped.items()})

    def for_utterance(self, utterance_id: object) -> tuple[AcousticUtterance, ...]:
        return self.entries.get(str(utterance_id or ""), ())

    def has_evidence(self, utterance_id: object) -> bool:
        return bool(self.for_utterance(utterance_id))

    def measured(self, utterance_id: object) -> tuple[tuple[str, AcousticDeviation], ...]:
        """``(engine, deviation)`` pairs measured for one utterance."""
        pairs: list[tuple[str, AcousticDeviation]] = []
        for item in self.for_utterance(utterance_id):
            pairs.extend((item.engine, deviation) for deviation in item.deviations)
        return tuple(pairs)

    def anchor(
        self, utterance_id: object, word: object, taxonomy: object
    ) -> tuple[tuple[str, AcousticDeviation], ...]:
        """Measured deviations of ``utterance_id`` for ``word``/``taxonomy`` (P3)."""
        needle = normalise_word(word)
        wanted = str(taxonomy or "")
        if not needle or not wanted:
            return ()
        return tuple(
            (engine, deviation)
            for engine, deviation in self.measured(utterance_id)
            if normalise_word(deviation.word) == needle and deviation.taxonomy == wanted
        )


def canonical_payload(engine: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one persisted payload against the canonical model (T5.1, P3)."""
    from app.ext.capt import normalize as capt_normalize  # local: keep imports light

    return capt_normalize.validate_evidence({**dict(payload), "engine": engine})


def from_evidence(engine: str, payload: Mapping[str, Any]) -> AcousticUtterance:
    """Typed view of an already validated ``acoustic_evidence`` document."""
    deviations = tuple(
        AcousticDeviation.from_mapping(item)
        for item in (payload.get("deviations") or ())
        if isinstance(item, Mapping)
    )
    overall: dict[str, Any] = {}
    raw_overall = payload.get("overall")
    if isinstance(raw_overall, Mapping):
        for key in OVERALL_KEYS:
            value = _number(raw_overall.get(key))
            if value is not None:
                overall[key] = round(value, 4)
    return AcousticUtterance(
        utterance_id=str(payload.get("utterance_id") or ""),
        engine=engine,
        mode=str(payload.get("mode") or ""),
        overall=overall,
        deviations=deviations,
        reference_text=None if payload.get("reference_text") is None else str(payload["reference_text"]),
    )


def load_acoustic_evidence(
    rows: Sequence[Any],
    *,
    engines: Sequence[str] | None = None,
) -> tuple[AcousticUtterance, ...]:
    """Read the CAPT columns of the session turns, validated against the contract.

    ``rows`` are ``ep.utterances`` rows (or any objects with ``id`` and the three
    JSON columns); ``engines`` defaults to :func:`enabled_engines`.  A payload that
    does not satisfy ``acoustic_evidence.json`` is logged and skipped: the v2
    pipeline must keep working on a session with one corrupt evidence row, and it
    must never turn a corrupt row into a finding.
    """
    selected = tuple(engines) if engines is not None else enabled_engines()
    loaded: list[AcousticUtterance] = []
    for row in rows:
        utterance_id = str(getattr(row, "id", "") or "")
        if not utterance_id:
            continue
        for engine in selected:
            column = ENGINE_COLUMNS.get(engine)
            if column is None:
                continue
            raw = getattr(row, column, None)
            if not isinstance(raw, Mapping):
                continue
            try:
                validated = canonical_payload(engine, raw)
            except Exception as error:  # noqa: BLE001 - corrupt evidence is skipped
                logger.warning(
                    "ignoring invalid %s evidence of utterance %s: %s",
                    engine,
                    utterance_id,
                    error,
                )
                continue
            loaded.append(from_evidence(engine, validated))
    return tuple(loaded)


def prompt_payload(
    utterances: Sequence[AcousticUtterance],
    *,
    max_deviations: int | None = None,
) -> list[dict[str, Any]]:
    """The compact ``acoustic_evidence`` array of the v2 prompt (measured fields only)."""
    keep = DEFAULT_MAX_DEVIATIONS if max_deviations is None else int(max_deviations)
    payload: list[dict[str, Any]] = []
    for item in utterances:
        entry = item.as_dict()
        entry["deviations"] = entry["deviations"][: max(0, keep)]
        payload.append(entry)
    return payload


__all__ = [
    "ACOUSTIC_TAXONOMY_KEYS",
    "DEFAULT_MAX_DEVIATIONS",
    "ENGINE_COLUMNS",
    "MAX_IPA_CHARS",
    "MAX_RULE_CHARS",
    "MAX_WORD_CHARS",
    "OVERALL_KEYS",
    "PB_EN_PATH",
    "AcousticDeviation",
    "AcousticIndex",
    "AcousticUtterance",
    "canonical_pattern_key",
    "canonical_payload",
    "enabled_engines",
    "from_evidence",
    "load_acoustic_evidence",
    "normalise_ipa",
    "normalise_word",
    "pattern_keys",
    "prompt_payload",
]
