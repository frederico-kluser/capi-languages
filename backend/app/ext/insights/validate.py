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


def _clean_patterns(
    checker: _Checker, data: dict[str, Any], limits: Mapping[str, Any]
) -> dict[int, int]:
    """Validate ``error_patterns``; return old index -> kept index."""
    max_patterns = _limit(limits, "error_patterns")
    kept: list[dict[str, Any]] = []
    old_to_new: dict[int, int] = {}
    for old_index, pattern in enumerate(data.get("error_patterns") or []):
        taxonomy = str(pattern.get("taxonomy") or "")
        if taxonomy in ACOUSTIC_TAXONOMIES:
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
    "TEXT_TAXONOMIES",
    "DroppedFinding",
    "ValidationReport",
    "quote_in",
    "validate_insights",
]
