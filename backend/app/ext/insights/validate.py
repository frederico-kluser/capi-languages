"""Evidence validator of the synthesizer (ROADMAP §4.1, §7 T3.5 criterion 3).

The model is allowed to be wrong; it is not allowed to invent evidence. Every
finding of the answer is checked against the **persisted** session and the ones that
do not survive are dropped — never repaired, never replaced by a guess:

* an ``utterance_id`` must exist in the session **and** have a verbatim transcript
  (``transcript_stream`` is never evidence, §3.5);
* a ``quote`` must be a substring of that utterance's verbatim after normalising
  Unicode, case and whitespace;
* error patterns, collocations, strengths and suggested words must cite *learner*
  turns; the pragmatic note may cite a context turn but needs one learner turn;
* a collocation's ``user_said`` must itself appear in a cited verbatim;
* **v1 has no acoustic evidence**, so ``pronunciation_findings`` is always emptied
  and acoustic-taxonomy error patterns are dropped: a text quote can prove syntax,
  never pronunciation (§4.1);
* **v2 keeps a pronunciation finding only when it is a literal copy of a measured
  deviation**: the cited utterance must carry ``acoustic_evidence``, the word and
  the taxonomy must match a measured deviation, the expected/heard IPA pair must be
  the measured pair, the score must be the measured score (small tolerance) and the
  source must name the engine that measured it. This is principle P3 enforced in
  code: the model verbalises the CAPT, it never invents a sound. The same rule
  anchors a v2 acoustic-taxonomy error pattern to a measured deviation, and a
  phonetic card must be trained by a linked ``minimal_pairs``/``shadowing`` activity
  of the pattern it repairs (§4.3);
* ``fluency_metrics`` are replaced by the values derived from ``ep.utterances`` —
  the model has no basis to invent them and the schema requires the key;
* cards and activities are capped by ``flags.yaml['insights']`` (§3.6); an activity
  must use a type the taxonomy maps to the pattern it references;
* references that pointed at a dropped pattern are resolved by index; a finding
  whose reference no longer exists is dropped with it.

The cleaned document is re-validated against the generated model before it is
returned, so post-processing never sees a half-valid object.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.ext.core import config as ext_config
from app.ext.insights import acoustic as acoustic_evidence
from app.ext.insights.contracts import insight_limits, session_insights_model
from app.ext.insights.errors import InsightsValidationError
from app.ext.insights.evidence import EvidenceBundle, normalise_text

logger = logging.getLogger(__name__)

#: Taxonomies that only acoustic evidence can establish (ROADMAP §4.2).
ACOUSTIC_TAXONOMIES = frozenset(
    {"pb_epenthesis", "pb_palatalization", "vowel_collapse", "stress_timing"}
)

#: Taxonomies detectable from the verbatim alone — the v1 scope (§4.2).
TEXT_TAXONOMIES = frozenset(
    {"pro_drop_syntax", "passive_overlap", "collocation_gap", "pragmatic_hedging"}
)

#: Activity types that train an acoustic pattern, and therefore the only ones that
#: can be the linked activity of a phonetic card (ROADMAP §4.3, §7 T6.3).
PHONETIC_ACTIVITY_TYPES = frozenset({"minimal_pairs", "shadowing"})

#: Pronunciation findings kept per session when the flags do not cap the list (the
#: schema has no ``maxItems`` for it; this is a prompt/response guard, not pedagogy).
DEFAULT_MAX_PRONUNCIATION_FINDINGS = 8

#: Tolerance (score points) between a finding's copied score and the measurement.
SCORE_TOLERANCE = 0.5


@dataclass(frozen=True, slots=True)
class DroppedFinding:
    """One finding the validator refused, with the rule that refused it."""

    kind: str
    reason: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "reason": self.reason, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """The cleaned document plus everything that was dropped on the way."""

    insights: Any
    dropped: tuple[DroppedFinding, ...] = ()

    @property
    def dropped_count(self) -> int:
        return len(self.dropped)

    def reasons(self) -> list[str]:
        return sorted({item.reason for item in self.dropped})

    def as_dict(self) -> dict[str, Any]:
        return {
            "dropped": [item.as_dict() for item in self.dropped],
            "insights": self.insights.model_dump(mode="json"),
        }


def quote_in(quote: object, verbatim: str) -> bool:
    """True when ``quote`` is a verbatim substring (Unicode/case/space normalised)."""
    needle = normalise_text("" if quote is None else str(quote))
    return bool(needle) and needle in normalise_text(verbatim)


class _Checker:
    """State of one validation run (the citable universe of the session)."""

    def __init__(self, evidence: EvidenceBundle) -> None:
        self.evidence = evidence
        self.verbatims = evidence.verbatims()
        self.speakers = evidence.speakers()
        self.dropped: list[DroppedFinding] = []

    def drop(self, kind: str, reason: str, detail: str = "") -> None:
        self.dropped.append(DroppedFinding(kind=kind, reason=reason, detail=detail))

    def citable(self, utterance_id: object, *, learner_only: bool) -> bool:
        uid = "" if utterance_id is None else str(utterance_id)
        if uid not in self.verbatims:
            return False
        return not learner_only or self.speakers.get(uid) == "learner"

    def citation_ok(
        self, utterance_id: object, *, learner_only: bool
    ) -> bool:
        uid = "" if utterance_id is None else str(utterance_id)
        if not self.citable(uid, learner_only=learner_only):
            return False
        return bool(self.verbatims.get(uid, "").strip())


def _limit(limits: Mapping[str, Any], name: str) -> int:
    value = limits.get(name)
    if isinstance(value, (list, tuple)):
        return int(value[1])
    if isinstance(value, int):
        return value
    raise InsightsValidationError(f"limits[{name!r}] is missing")


def max_pronunciation_findings() -> int:
    """Ceiling of ``pronunciation_findings`` (``flags.yaml['insights']`` override).

    ``content/schemas/session_insights.json`` has no ``maxItems`` for the list, so
    the cap is a deployment knob with the documented module default; a negative or
    non-integer value is a configuration error, not a silent 0.
    """
    configured = (ext_config.flags().get("insights") or {}).get(
        "max_pronunciation_findings"
    )
    if configured is None:
        return DEFAULT_MAX_PRONUNCIATION_FINDINGS
    if isinstance(configured, bool) or not isinstance(configured, int):
        raise InsightsValidationError(
            "flags.yaml['insights']['max_pronunciation_findings'] must be an integer, "
            f"got {configured!r}"
        )
    if configured < 0:
        raise InsightsValidationError(
            "flags.yaml['insights']['max_pronunciation_findings'] must be >= 0, "
            f"got {configured}"
        )
    return configured


def _score(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _clean_patterns(
    checker: _Checker, data: dict[str, Any], limits: Mapping[str, Any]
) -> dict[int, int]:
    """Validate ``error_patterns``; return old index -> kept index."""
    max_patterns = _limit(limits, "error_patterns")
    kept: list[dict[str, Any]] = []
    old_to_new: dict[int, int] = {}
    acoustic_index = checker.evidence.acoustic_index()
    for old_index, pattern in enumerate(data.get("error_patterns") or []):
        taxonomy = str(pattern.get("taxonomy") or "")
        if taxonomy in ACOUSTIC_TAXONOMIES and checker.evidence.version < 2:
            checker.drop(
                "error_pattern",
                "v1_no_acoustic_evidence",
                f"{taxonomy}/{pattern.get('pattern_key')}",
            )
            continue
        evidence_items: list[dict[str, Any]] = []
        for item in pattern.get("evidence") or []:
            uid = str(item.get("utterance_id") or "")
            if not checker.citation_ok(uid, learner_only=True):
                checker.drop(
                    "error_pattern_evidence",
                    "invalid_utterance",
                    f"{pattern.get('pattern_key')}: {uid}",
                )
                continue
            if not quote_in(item.get("quote"), checker.verbatims[uid]):
                checker.drop(
                    "error_pattern_evidence",
                    "quote_not_in_verbatim",
                    f"{pattern.get('pattern_key')}: {item.get('quote')!r}",
                )
                continue
            evidence_items.append(item)
        if not evidence_items:
            checker.drop(
                "error_pattern",
                "no_valid_evidence",
                f"{taxonomy}/{pattern.get('pattern_key')}",
            )
            continue
        if taxonomy in ACOUSTIC_TAXONOMIES and not _acoustic_pattern_supported(
            checker, pattern, evidence_items, acoustic_index
        ):
            checker.drop(
                "error_pattern",
                "unanchored_acoustic_pattern",
                f"{taxonomy}/{pattern.get('pattern_key')}",
            )
            continue
        if len(kept) >= max_patterns:
            checker.drop(
                "error_pattern",
                "over_limit",
                f"{taxonomy}/{pattern.get('pattern_key')}",
            )
            continue
        pattern["evidence"] = evidence_items
        old_to_new[old_index] = len(kept)
        kept.append(pattern)
    data["error_patterns"] = kept
    return old_to_new


def _acoustic_pattern_supported(
    checker: _Checker,
    pattern: Mapping[str, Any],
    evidence_items: Any,
    index: acoustic_evidence.AcousticIndex,
) -> bool:
    """True when an acoustic pattern cites a measured deviation of its own key.

    The ``pattern_key`` must be one of the canonical ``pattern_keys`` of
    ``content/taxonomy/pb_en.yaml`` and at least one cited utterance must carry a
    measured deviation whose ``rule`` starts with that key. A text quote alone
    cannot establish a phonetic pattern (P3); neither can a key the taxonomy does
    not declare.
    """
    taxonomy = str(pattern.get("taxonomy") or "")
    pattern_key = str(pattern.get("pattern_key") or "")
    try:
        declared = acoustic_evidence.pattern_keys(taxonomy)
    except Exception as error:  # noqa: BLE001 - a broken canonical file is config
        checker.drop("error_pattern", "acoustic_config_error", str(error))
        return False
    if pattern_key not in declared:
        return False
    for item in evidence_items:
        utterance_id = str(item.get("utterance_id") or "")
        for _engine, deviation in index.measured(utterance_id):
            if deviation.taxonomy != taxonomy:
                continue
            if acoustic_evidence.canonical_pattern_key(deviation) == pattern_key:
                return True
    return False


def _clean_evidence_list(
    checker: _Checker, items: Any, *, learner_only: bool, kind: str
) -> list[str]:
    valid: list[str] = []
    for item in items or []:
        uid = str(item or "")
        if not checker.citation_ok(uid, learner_only=learner_only):
            checker.drop(kind, "invalid_utterance", uid)
            continue
        if uid not in valid:
            valid.append(uid)
    return valid


def _clean_strengths(checker: _Checker, data: dict[str, Any], limits: Mapping[str, Any]) -> None:
    kept: list[dict[str, Any]] = []
    for statement in data.get("strengths") or []:
        evidence = _clean_evidence_list(
            checker, statement.get("evidence"), learner_only=True, kind="strength"
        )
        if not evidence:
            checker.drop("strength", "no_valid_evidence", str(statement.get("text"))[:120])
            continue
        if len(kept) >= _limit(limits, "strengths"):
            checker.drop("strength", "over_limit", str(statement.get("text"))[:120])
            continue
        statement["evidence"] = evidence
        kept.append(statement)
    data["strengths"] = kept


def _clean_collocations(
    checker: _Checker, data: dict[str, Any], limits: Mapping[str, Any]
) -> None:
    kept: list[dict[str, Any]] = []
    for collocation in data.get("collocations_missed") or []:
        evidence = _clean_evidence_list(
            checker, collocation.get("evidence"), learner_only=True, kind="collocation"
        )
        if not evidence:
            checker.drop("collocation", "no_valid_evidence", str(collocation.get("user_said")))
            continue
        said = normalise_text(str(collocation.get("user_said") or ""))
        if not said or not any(
            said in normalise_text(checker.verbatims[uid]) for uid in evidence
        ):
            checker.drop(
                "collocation", "user_said_not_in_verbatim", str(collocation.get("user_said"))
            )
            continue
        if len(kept) >= _limit(limits, "collocations_missed"):
            checker.drop("collocation", "over_limit", str(collocation.get("user_said")))
            continue
        collocation["evidence"] = evidence
        kept.append(collocation)
    data["collocations_missed"] = kept


def _clean_pragmatic_note(checker: _Checker, data: dict[str, Any]) -> None:
    note = data.get("pragmatic_note")
    if not note:
        data["pragmatic_note"] = None
        return
    evidence = _clean_evidence_list(
        checker, note.get("evidence"), learner_only=False, kind="pragmatic_note"
    )
    if not evidence or not any(
        checker.speakers.get(uid) == "learner" for uid in evidence
    ):
        checker.drop("pragmatic_note", "no_learner_evidence", str(note.get("issue"))[:120])
        data["pragmatic_note"] = None
        return
    note["evidence"] = evidence


def _clean_suggested_words(
    checker: _Checker, data: dict[str, Any], limits: Mapping[str, Any]
) -> None:
    kept: list[dict[str, Any]] = []
    for word in data.get("suggested_words") or []:
        evidence = _clean_evidence_list(
            checker, word.get("evidence"), learner_only=True, kind="suggested_word"
        )
        if not evidence:
            checker.drop("suggested_word", "no_valid_evidence", str(word.get("term")))
            continue
        if len(kept) >= _limit(limits, "suggested_words"):
            checker.drop("suggested_word", "over_limit", str(word.get("term")))
            continue
        word["evidence"] = evidence
        kept.append(word)
    data["suggested_words"] = kept


def _remap_ref(
    checker: _Checker,
    item: Mapping[str, Any],
    old_to_new: Mapping[int, int],
    *,
    kind: str,
) -> int | None | bool:
    """Resolve ``error_pattern_ref``; ``False`` means "drop the item"."""
    raw = item.get("error_pattern_ref")
    if raw is None:
        return None
    try:
        old_index = int(raw)
    except (TypeError, ValueError):
        checker.drop(kind, "invalid_pattern_ref", str(raw))
        return False
    if old_index not in old_to_new:
        checker.drop(kind, "dangling_pattern_ref", str(raw))
        return False
    return old_to_new[old_index]


def _clean_cards(
    checker: _Checker,
    data: dict[str, Any],
    old_to_new: Mapping[int, int],
    limits: Mapping[str, Any],
) -> None:
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    cap = _limit(limits, "cards")
    for card in data.get("cards") or []:
        reference = _remap_ref(checker, card, old_to_new, kind="card")
        if reference is False:
            continue
        sentence = normalise_text(str(card.get("target_sentence") or ""))
        if not sentence or sentence in seen:
            checker.drop("card", "duplicate_target_sentence", str(card.get("target_sentence")))
            continue
        if len(kept) >= cap:
            checker.drop("card", "over_limit", str(card.get("target_sentence")))
            continue
        card["error_pattern_ref"] = reference
        seen.add(sentence)
        kept.append(card)
    data["cards"] = kept


def _clean_activities(
    checker: _Checker,
    data: dict[str, Any],
    old_to_new: Mapping[int, int],
    limits: Mapping[str, Any],
) -> None:
    kept: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    cap = _limit(limits, "activities")
    patterns = data.get("error_patterns") or []
    for activity in data.get("activities") or []:
        reference = _remap_ref(checker, activity, old_to_new, kind="activity")
        if reference is False:
            continue
        activity_type = str(activity.get("type") or "")
        if activity_type not in checker.evidence.activity_map:
            checker.drop("activity", "unknown_type", activity_type)
            continue
        if reference is not None:
            taxonomy = str((patterns[reference] or {}).get("taxonomy") or "")
            allowed = (checker.evidence.taxonomy.get(taxonomy) or {}).get("activities") or []
            if activity_type not in allowed:
                checker.drop(
                    "activity",
                    "type_not_in_taxonomy_map",
                    f"{taxonomy} -> {activity_type}",
                )
                continue
        identity = (activity_type, normalise_text(str(activity.get("title") or "")))
        if identity in seen:
            checker.drop("activity", "duplicate_activity", str(activity.get("title")))
            continue
        if len(kept) >= cap:
            checker.drop("activity", "over_limit", str(activity.get("title")))
            continue
        activity["error_pattern_ref"] = reference
        seen.add(identity)
        kept.append(activity)
    data["activities"] = kept


def _clean_pronunciation_findings(checker: _Checker, data: dict[str, Any]) -> None:
    """Keep only findings that are a literal copy of a measured deviation (P3)."""
    index = checker.evidence.acoustic_index()
    cap = max_pronunciation_findings()
    kept: list[dict[str, Any]] = []
    for finding in data.get("pronunciation_findings") or []:
        word = str(finding.get("word") or "")
        utterance_id = str(finding.get("utterance_id") or "")
        if not checker.citation_ok(utterance_id, learner_only=True):
            checker.drop(
                "pronunciation_finding",
                "invalid_utterance",
                f"{word}: {utterance_id}",
            )
            continue
        if not index.has_evidence(utterance_id):
            checker.drop(
                "pronunciation_finding", "no_acoustic_evidence", f"{word}: {utterance_id}"
            )
            continue
        taxonomy = str(finding.get("taxonomy") or "")
        source = str(finding.get("source") or "")
        anchors = index.anchor(utterance_id, word, taxonomy)
        if not anchors:
            checker.drop(
                "pronunciation_finding",
                "unanchored",
                f"{word}/{taxonomy}: {utterance_id}",
            )
            continue
        measured_by_source = [
            deviation for engine, deviation in anchors if engine == source
        ]
        if not measured_by_source:
            checker.drop(
                "pronunciation_finding", "unknown_acoustic_source", f"{word}: {source}"
            )
            continue
        measured = [
            deviation
            for deviation in measured_by_source
            if acoustic_evidence.normalise_ipa(deviation.expected_ipa)
            == acoustic_evidence.normalise_ipa(finding.get("expected_ipa"))
            and acoustic_evidence.normalise_ipa(deviation.heard_ipa)
            == acoustic_evidence.normalise_ipa(finding.get("heard_ipa"))
        ]
        if not measured:
            checker.drop(
                "pronunciation_finding",
                "ipa_not_measured",
                f"{word}: {finding.get('expected_ipa')} -> {finding.get('heard_ipa')}",
            )
            continue
        reported = _score(finding.get("score"))
        measured_deviation = min(
            measured, key=lambda item: abs(float(item.score) - float(reported or 0.0))
        )
        if reported is None or abs(reported - float(measured_deviation.score)) > SCORE_TOLERANCE:
            checker.drop(
                "pronunciation_finding",
                "score_not_measured",
                f"{word}: {reported!r} != {measured_deviation.score}",
            )
            continue
        if len(kept) >= cap:
            checker.drop("pronunciation_finding", "over_limit", word)
            continue
        # Persist the measured values, not the model's wording of them: the finding
        # then remains a traceable CAPT record when the insight is re-read.
        finding["word"] = measured_deviation.word
        finding["expected_ipa"] = measured_deviation.expected_ipa
        finding["heard_ipa"] = measured_deviation.heard_ipa
        finding["taxonomy"] = measured_deviation.taxonomy
        finding["score"] = round(float(measured_deviation.score), 2)
        kept.append(finding)
    data["pronunciation_findings"] = kept


def _link_phonetic_cards(checker: _Checker, data: dict[str, Any]) -> None:
    """Drop a phonetic card that no ``minimal_pairs``/``shadowing`` activity trains.

    Criterion 3 of §7 T6.3: a card that repairs an acoustic pattern carries
    ``target_ipa`` (the schema already requires it) and a *linked* activity of a
    phonetic type referencing the same pattern. Only v2 knows which pattern is
    acoustic, so v1 is untouched.
    """
    if checker.evidence.version < 2:
        return
    patterns = data.get("error_patterns") or []
    activities = data.get("activities") or []
    kept: list[dict[str, Any]] = []
    for card in data.get("cards") or []:
        reference = card.get("error_pattern_ref")
        taxonomy = ""
        if reference is not None and 0 <= int(reference) < len(patterns):
            taxonomy = str((patterns[int(reference)] or {}).get("taxonomy") or "")
        if taxonomy not in ACOUSTIC_TAXONOMIES:
            kept.append(card)
            continue
        if not str(card.get("target_ipa") or "").strip():
            checker.drop(
                "card", "phonetic_card_without_target_ipa", str(card.get("target_sentence"))
            )
            continue
        linked = any(
            str(activity.get("type") or "") in PHONETIC_ACTIVITY_TYPES
            and activity.get("error_pattern_ref") == reference
            for activity in activities
        )
        if not linked:
            checker.drop(
                "card",
                "phonetic_card_without_activity",
                str(card.get("target_sentence")),
            )
            continue
        kept.append(card)
    data["cards"] = kept


def _clean_next_focus(data: dict[str, Any], limits: Mapping[str, Any]) -> None:
    cap = _limit(limits, "next_session_focus")
    kept = [str(item).strip() for item in (data.get("next_session_focus") or []) if str(item).strip()]
    data["next_session_focus"] = kept[:cap]


def validate_insights(
    insights: Any,
    evidence: EvidenceBundle,
    *,
    limits: Mapping[str, Any] | None = None,
) -> ValidationReport:
    """Drop every finding that the session does not support (ROADMAP §4.1).

    ``limits`` defaults to :func:`insight_limits` (flags + JSON Schema) and is
    injectable so a test can prove the caps without rewriting generated YAML.
    """
    resolved = dict(limits) if limits is not None else insight_limits()
    data = dict(insights.model_dump(mode="json"))
    checker = _Checker(evidence)
    if evidence.version >= 2:
        _clean_pronunciation_findings(checker, data)
    else:
        for finding in data.get("pronunciation_findings") or []:
            checker.drop(
                "pronunciation_finding", "v1_no_acoustic_evidence", str(finding.get("word"))
            )
        data["pronunciation_findings"] = []
    data["fluency_metrics"] = dict(evidence.fluency_metrics)
    old_to_new = _clean_patterns(checker, data, resolved)
    _clean_strengths(checker, data, resolved)
    _clean_collocations(checker, data, resolved)
    _clean_pragmatic_note(checker, data)
    _clean_suggested_words(checker, data, resolved)
    _clean_cards(checker, data, old_to_new, resolved)
    _clean_activities(checker, data, old_to_new, resolved)
    _link_phonetic_cards(checker, data)
    _clean_next_focus(data, resolved)
    try:
        cleaned = session_insights_model().model_validate(data)
    except Exception as error:  # noqa: BLE001 - a validator bug, never a model error
        raise InsightsValidationError(
            f"the validated insights no longer satisfy session_insights: {error}"
        ) from error
    if checker.dropped:
        logger.info(
            "insights validator dropped %d finding(s): %s",
            len(checker.dropped),
            ", ".join(sorted({item.reason for item in checker.dropped})),
        )
    return ValidationReport(insights=cleaned, dropped=tuple(checker.dropped))


__all__ = [
    "ACOUSTIC_TAXONOMIES",
    "DEFAULT_MAX_PRONUNCIATION_FINDINGS",
    "PHONETIC_ACTIVITY_TYPES",
    "SCORE_TOLERANCE",
    "TEXT_TAXONOMIES",
    "DroppedFinding",
    "ValidationReport",
    "max_pronunciation_findings",
    "quote_in",
    "validate_insights",
]
