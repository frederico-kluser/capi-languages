"""CAPT → FSRS rubric of the oral review (ROADMAP §7 T6.2, K2 §3.2).

``content/rubrics/review_rubric.yaml`` (§3.6, generated from the ROADMAP) is the
single source of this module: the precedence, every threshold, every boundary and
both tables are read from it, never written in Python.  The rubric answers one
question — which FSRS rating (``again`` 1 … ``easy`` 4) one spoken review earns —
by combining three kinds of facts:

* **semantic** — the ``review_result`` of Apêndice A.4 (T4.3): the target
  structure and the meaning of the answer.  The model never judges pronunciation
  (P3), so its ``suggested_rating_without_capt`` is informational only;
* **acoustic** — the ``acoustic_evidence`` of T5.1 (``content/schemas/
  acoustic_evidence.json``): ``accuracy_score``, ``prosody_score``, the PB
  interference recorded in ``deviations`` and the prosodic anomalies flagged in
  ``prosody``;
* **measured in code** — the fillers of the verbatim (the same lexicon of T4.2 that
  the session audit uses) and the speech onset the client timed.

Two tables
==========

The canonical CAPT table is the top level of the YAML (its keys *are* the rating
keys, evaluated in ``precedence`` order; no match falls back to ``default``).  It
applies only when CAPT measured both ``accuracy`` and ``prosody``: the plan locale
is ``en-GB`` and Azure proseody exists only in ``en-US`` (ADR-019), so a take can
have accuracy without prosody.  In that case — and whenever CAPT failed — the
``fallback_without_capt`` table of T4.3 is applied by delegating to
:func:`app.ext.grading.semantic.evaluate_fallback`, unchanged: the v1 behaviour is
preserved bit for bit and the reason is recorded in ``ReviewGrading``
(``capt_failure`` + ``rubric.fallback_reason``).  A missing prosody **never**
becomes a score of 0 or 100: guessing would move the FSRS schedule on evidence
that was not measured.

Derived facts
=============

``long_midclause_pause`` and ``anomalous_pauses`` are the two table facts T5.1
does not deliver ready-made, so they are derived here and documented:

* ``long_midclause_pause`` — an interior gap between two CAPT words (the words of
  the recognised take, with ``offset_ms``/``duration_ms``) strictly longer than
  the T4.2 definition of a long pause (``app.ext.verbatim.metrics.LONG_PAUSE_MS``,
  "pausas > 1 s").  The evidence carries no clause punctuation, so "mid-clause" is
  approximated by "interior of the utterance";
* ``anomalous_pauses`` — the ``prosody.unexpected_break`` flag of the evidence (a
  break the provider heard where the sentence does not expect one).  ``None`` when
  the prosody pass is absent, and an unmeasured fact never satisfies a rule (it
  cannot grant ``easy``).

``critical_pb_interference`` — any ``deviations`` entry.  T5.1 only emits a
deviation for a phoneme/word below the provider's documented mispronunciation
threshold (``MISPRONUNCIATION_THRESHOLD``) or for a prosody error, so the presence
of one is already "measured critical interference" (P3).

Seam
====

The API layer calls :func:`evaluate_review` right where the review is graded
(``app.ext.api.reviews``) with the ``acoustic_evidence`` of the take.  The CAPT
assessment itself is an injected seam of the route (``set_capt_assessor``):
:func:`sync_takes_assessor` wraps T5.1's :func:`app.ext.capt.sync_takes.evaluate_take`
so the orchestrator wires production in one line, and a missing/failing assessor
degrades to the fallback table with the recorded reason instead of failing the
review.  The review log is written *only* by :func:`app.ext.srs.queue.review`
(T3.2), through the API layer; the scores of this module are its columns.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, Final

from app.ext.core import config as ext_config
from app.ext.grading import semantic

logger = logging.getLogger("app.ext.grading.rubric")

#: Canonical rubric (§3.6), the same file the T4.3 fallback reads.
RUBRIC_PATH: Final = semantic.RUBRIC_PATH

#: Audit label of the full table.  The canonical YAML has no wrapper key for it
#: (its top-level keys are the rating keys), so the recorded name is born here.
CAPT_TABLE: Final = "capt"

#: The T4.3 fallback table of the canonical rubric.
FALLBACK_TABLE: Final = semantic.FALLBACK_TABLE

#: Rating keys, Portuguese labels and the FSRS scale are inherited from the v1
#: grader, so the two tables can never disagree on ``again`` = 1 … ``easy`` = 4.
RATING_BY_KEY: Final[Mapping[str, int]] = semantic.RATING_BY_KEY
KEY_LABEL_PT: Final[Mapping[str, str]] = semantic.KEY_LABEL_PT

#: Rubric blocks consumed by the review flow: the Take Studio trigger of T6.1 and
#: the FSRS hints of Good/Easy (§3.6).
STUDIO_BLOCK: Final = "on_again_or_hard"
FSRS_BLOCK_BY_RATING: Final[Mapping[int, str]] = {3: "fsrs_on_good", 4: "fsrs_on_easy"}

#: FSRS ratings that open the Take Studio (Again or Hard, criterion T6.1).
AGAIN_OR_HARD: Final[frozenset[int]] = frozenset({1, 2})

#: The two tables write at most this many characters in the Portuguese reason.
MAX_REASON_CHARS: Final = 400

#: A recorded CAPT failure is bounded (a provider error can echo a URL).
MAX_CAPT_ERROR_CHARS: Final = 500

#: ``heard_ipa`` of the review log is a one-sentence IPA summary, bounded.
MAX_HEARD_IPA_CHARS: Final = 400

#: Operator suffixes of the condition names of the canonical table.  The unit is
#: written *after* the operator (``speech_onset_gt_s``, ``accuracy_between``).
_OPERATORS: Final = ("_between", "_gte", "_lte", "_gt", "_lt", "_eq")

#: Why the fallback table applied, in Portuguese (the ``detail`` keeps the tech
#: message).  ``capt_missing_prosody`` is the ADR-019 en-GB case.
CAPT_FALLBACK_PT: Final[Mapping[str, str]] = {
    "capt_missing_prosody": "prosódia indisponível no CAPT",
    "capt_invalid_evidence": "evidência acústica inválida",
    "capt_configuration_error": "CAPT não configurado",
    "capt_auth_error": "credencial do CAPT recusada",
    "capt_rate_limit_error": "limite de requisições do CAPT",
    "capt_timeout_error": "timeout do CAPT",
    "capt_audio_error": "áudio não avaliável pelo CAPT",
    "capt_no_speech": "fala não detectada pelo CAPT",
    "capt_budget_error": "orçamento de CAPT esgotado",
    "capt_normalization_error": "resposta do CAPT fora do contrato",
    "capt_provider_error": "falha do Azure",
    "capt_error": "falha do CAPT",
}

#: Exception class name → failure code.  The MRO is walked, so the subclasses of
#: T5.1's typed errors map onto their own code before ``CaptProviderError`` does.
CAPT_ERROR_CODES: Final[Mapping[str, str]] = {
    "CaptConfigurationError": "capt_configuration_error",
    "CaptAuthError": "capt_auth_error",
    "CaptRateLimitError": "capt_rate_limit_error",
    "CaptTimeoutError": "capt_timeout_error",
    "CaptAudioError": "capt_audio_error",
    "CaptNoSpeechError": "capt_no_speech",
    "CaptBudgetError": "capt_budget_error",
    "CaptNormalizationError": "capt_normalization_error",
    "CaptProviderError": "capt_provider_error",
}


class RubricError(RuntimeError):
    """Base class of every rubric failure."""


class RubricConfigError(RubricError):
    """``review_rubric.yaml`` lost a table, a block, a threshold or a key."""


class RubricInputError(RubricError):
    """The review handed to the rubric is unusable (not a config problem)."""


class RubricEvidenceError(RubricError):
    """The ``acoustic_evidence`` does not satisfy the canonical contract."""


# --------------------------------------------------------------------------- #
# Facts of the two tables
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ReviewFacts:
    """Everything the two tables may look at, measured (``None`` = not measured).

    The fallback table only speaks the first four (``target_structure_present``,
    ``meaning_ok``, ``fillers``, ``speech_onset_s``); the CAPT table adds the
    acoustic facts.  A fact the take did not measure stays ``None`` and can never
    satisfy a rule — an unknown is not a pass.
    """

    target_structure_present: bool
    meaning_ok: bool
    fillers: int
    speech_onset_s: float
    accuracy: float | None = None
    prosody: float | None = None
    long_midclause_pause: bool | None = None
    anomalous_pauses: bool | None = None
    critical_pb_interference: bool | None = None
    spontaneous_live_correct: bool = False

    @property
    def capt_ready(self) -> bool:
        """True when both acoustic axes of the full table were measured."""
        return self.accuracy is not None and self.prosody is not None

    def as_dict(self) -> dict[str, Any]:
        """The mapping the generic rule evaluator reads."""
        return {
            "target_structure_present": self.target_structure_present,
            "meaning_ok": self.meaning_ok,
            "fillers": self.fillers,
            "speech_onset_s": self.speech_onset_s,
            "accuracy": self.accuracy,
            "prosody": self.prosody,
            "long_midclause_pause": self.long_midclause_pause,
            "anomalous_pauses": self.anomalous_pauses,
            "critical_pb_interference": self.critical_pb_interference,
            "spontaneous_live_correct": self.spontaneous_live_correct,
        }

    def answer_facts(self) -> semantic.AnswerFacts:
        """The T4.3 facts of the ``fallback_without_capt`` table."""
        return semantic.AnswerFacts(
            target_structure_present=self.target_structure_present,
            meaning_ok=self.meaning_ok,
            fillers=self.fillers,
            speech_onset_s=self.speech_onset_s,
        )


@dataclass(frozen=True, slots=True)
class CaptEvidence:
    """The acoustic facts of one take, parsed from ``acoustic_evidence``."""

    accuracy: float
    prosody: float | None
    pron_score: float | None
    fluency_score: float | None
    heard_ipa: str | None
    long_midclause_pause: bool | None
    anomalous_pauses: bool | None
    critical_pb_interference: bool


@dataclass(frozen=True, slots=True)
class ReviewScores:
    """The ``ep.spoken_review_logs`` metric columns of one graded review (§3.5)."""

    pron: float | None = None
    prosody: float | None = None
    fluency: float | None = None
    heard_ipa: str | None = None

    @classmethod
    def from_capt(cls, capt: CaptEvidence) -> ReviewScores:
        """The logged metrics of a measured take (``None`` where Azure did not score)."""
        return cls(
            pron=capt.pron_score,
            prosody=capt.prosody,
            fluency=capt.fluency_score,
            heard_ipa=capt.heard_ipa,
        )

    def as_dict(self) -> dict[str, Any]:
        """The metric names of §3.5, as recorded in ``semantic_json``."""
        return {
            "pron_score": self.pron,
            "prosody_score": self.prosody,
            "fluency_score": self.fluency,
            "heard_ipa": self.heard_ipa,
        }


@dataclass(frozen=True, slots=True)
class CaptFailure:
    """Why CAPT could not rate this take; the fallback table applies instead."""

    code: str
    detail: str = ""

    @property
    def reason_pt(self) -> str:
        """Short Portuguese label of the failure (the detail stays technical)."""
        return CAPT_FALLBACK_PT.get(self.code, CAPT_FALLBACK_PT["capt_error"])

    def as_dict(self) -> dict[str, str]:
        """The recorded shape (``semantic_json['capt_error']``)."""
        return {"code": self.code, "detail": self.detail}


#: An assessor turns (audio bytes, content type, reference text) into the
#: canonical ``acoustic_evidence`` of T5.1.  The API route injects it.
EvidenceAssessor = Callable[[bytes, str, str], Awaitable[Mapping[str, Any]]]


# --------------------------------------------------------------------------- #
# The canonical rubric
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=1)
def load_rubric() -> dict[str, Any]:
    """``content/rubrics/review_rubric.yaml`` with every piece T6.2 consumes.

    The validation is loud on purpose: a generated file that lost a rule, a
    boundary or a block must fail the first review instead of silently rating
    through a hole in the table.
    """
    data = dict(ext_config.review_rubric())
    precedence = data.get("precedence")
    if (
        not isinstance(precedence, Sequence)
        or isinstance(precedence, (str, bytes))
        or not precedence
    ):
        raise RubricConfigError(f"{RUBRIC_PATH} has no precedence list")
    for key in precedence:
        if not isinstance(data.get(key), Mapping):
            raise RubricConfigError(f"{RUBRIC_PATH} has no {key!r} CAPT rule")
    if data.get("default") not in RATING_BY_KEY:
        raise RubricConfigError(
            f"{RUBRIC_PATH}: default must be one of {sorted(RATING_BY_KEY)}, "
            f"got {data.get('default')!r}"
        )
    table = data.get(FALLBACK_TABLE)
    if not isinstance(table, Mapping):
        raise RubricConfigError(f"{RUBRIC_PATH} has no {FALLBACK_TABLE} table")
    for key in precedence:
        if not isinstance(table.get(key), Mapping):
            raise RubricConfigError(f"{RUBRIC_PATH}:{FALLBACK_TABLE}.{key} is missing")
    if not isinstance(data.get(STUDIO_BLOCK), Mapping):
        raise RubricConfigError(f"{RUBRIC_PATH} has no {STUDIO_BLOCK} block")
    for block_key in FSRS_BLOCK_BY_RATING.values():
        if block_key in data and not isinstance(data[block_key], Mapping):
            raise RubricConfigError(f"{RUBRIC_PATH}:{block_key} must be a mapping")
    _validate_facts(data, precedence)
    return data


def _validate_facts(data: Mapping[str, Any], precedence: Sequence[str]) -> None:
    """Every condition of both tables must speak a known fact (typos are loud)."""
    known_capt = set(ReviewFacts.__dataclass_fields__)
    names = _table_fact_names([data[key] for key in precedence])
    unknown = names - known_capt
    if unknown:
        raise RubricConfigError(
            f"{RUBRIC_PATH}: CAPT table uses unknown facts {sorted(unknown)}"
        )
    known_fallback = set(semantic.AnswerFacts.__dataclass_fields__)
    fallback = data[FALLBACK_TABLE]
    unknown = (
        _table_fact_names([fallback[key] for key in precedence if key in fallback])
        - known_fallback
    )
    if unknown:
        raise RubricConfigError(
            f"{RUBRIC_PATH}:{FALLBACK_TABLE} uses unknown facts {sorted(unknown)}"
        )


def _table_fact_names(node: Any) -> set[str]:
    """Fact names of every condition reachable in one rule tree."""
    names: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                if key in {"any_of", "all_of"}:
                    walk(child)
                else:
                    names.add(_split_condition(str(key))[0])
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for item in value:
                walk(item)

    walk(node)
    return names


def _rubric_data(rubric: Mapping[str, Any] | None) -> dict[str, Any]:
    """The injected rubric of a test, or the canonical cached one."""
    return dict(rubric) if rubric is not None else load_rubric()


def _precedence(data: Mapping[str, Any]) -> tuple[str, ...]:
    precedence = data.get("precedence")
    if (
        not isinstance(precedence, Sequence)
        or isinstance(precedence, (str, bytes))
        or not precedence
    ):
        raise RubricConfigError(f"{RUBRIC_PATH} has no precedence list")
    return tuple(str(key) for key in precedence)


def _default_key(data: Mapping[str, Any]) -> str:
    default = str(data.get("default") or "")
    if default not in RATING_BY_KEY:
        raise RubricConfigError(
            f"{RUBRIC_PATH}: default must be one of {sorted(RATING_BY_KEY)}, got {default!r}"
        )
    return default


# --------------------------------------------------------------------------- #
# Generic evaluator: the YAML condition syntax, over ReviewFacts
# --------------------------------------------------------------------------- #
def _split_condition(name: str) -> tuple[str, str | None]:
    """``speech_onset_gt_s`` -> ``("speech_onset_s", "_gt")``; ``fillers`` -> no op.

    The canonical table writes the unit *after* the operator (``_gt_s``,
    ``_between_s``) and omits the unit for unitless facts (``fillers_gte``), so the
    operator is looked for both at the end and before a trailing ``_s``.
    """
    for suffix in _OPERATORS:
        if name.endswith(suffix):
            return name[: -len(suffix)], suffix
        if name.endswith(f"{suffix}_s"):
            return f"{name[: -len(suffix) - 2]}_s", suffix
    return name, None


def _number(value: Any, *, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RubricConfigError(f"{RUBRIC_PATH}:{where} must be a number, got {value!r}")
    return float(value)


def _condition(
    name: str, expected: Any, facts: Mapping[str, Any], unmeasured: set[str]
) -> bool:
    """Evaluate one ``<fact><operator>: <value>`` condition of the table.

    A fact that was not measured (``None``) never satisfies the condition; it is
    remembered in ``unmeasured`` so the decision can record what could not be
    looked at.
    """
    fact, operator = _split_condition(name)
    if fact not in facts:
        raise RubricConfigError(f"{RUBRIC_PATH} uses unknown fact {fact!r}")
    value = facts[fact]
    if value is None:
        unmeasured.add(fact)
        return False
    if operator is None:
        return bool(value == expected)
    if operator == "_between":
        if not isinstance(expected, Sequence) or isinstance(expected, (str, bytes)):
            raise RubricConfigError(
                f"{RUBRIC_PATH}:{name} expects a [low, high] pair, got {expected!r}"
            )
        if len(expected) != 2:
            raise RubricConfigError(
                f"{RUBRIC_PATH}:{name} expects two bounds, got {len(expected)}"
            )
        low, high = (_number(bound, where=name) for bound in expected)
        return low <= float(value) <= high
    bound = _number(expected, where=name)
    if operator == "_gte":
        return float(value) >= bound
    if operator == "_lte":
        return float(value) <= bound
    if operator == "_gt":
        return float(value) > bound
    if operator == "_lt":
        return float(value) < bound
    return float(value) == bound


def _evaluate(
    node: Any, facts: Mapping[str, Any], unmeasured: set[str]
) -> tuple[bool, tuple[tuple[str, Any], ...]]:
    """Evaluate one rule node: whether it holds and the conditions that made it."""
    if isinstance(node, Mapping):
        if "any_of" in node:
            return _evaluate_any(node["any_of"], facts, unmeasured)
        if "all_of" in node:
            return _evaluate_all(node["all_of"], facts, unmeasured)
        return _evaluate_all(node, facts, unmeasured)
    if isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        return _evaluate_all(node, facts, unmeasured)
    raise RubricConfigError(f"{RUBRIC_PATH} rule node must be a mapping, got {node!r}")


def _evaluate_any(
    node: Any, facts: Mapping[str, Any], unmeasured: set[str]
) -> tuple[bool, tuple[tuple[str, Any], ...]]:
    if isinstance(node, Mapping):
        if "any_of" in node or "all_of" in node:
            return _evaluate(node, facts, unmeasured)
        matched: list[tuple[str, Any]] = []
        for name, expected in node.items():
            if _condition(str(name), expected, facts, unmeasured):
                matched.append((str(name), expected))
        return bool(matched), tuple(matched)
    if not isinstance(node, Sequence) or isinstance(node, (str, bytes)):
        raise RubricConfigError(f"{RUBRIC_PATH}: any_of must be a mapping or a list")
    matched = []
    for item in node:
        holds, conditions = _evaluate(item, facts, unmeasured)
        if holds:
            matched.extend(conditions)
    return bool(matched), tuple(matched)


def _evaluate_all(
    node: Any, facts: Mapping[str, Any], unmeasured: set[str]
) -> tuple[bool, tuple[tuple[str, Any], ...]]:
    if isinstance(node, Mapping):
        if "any_of" in node or "all_of" in node:
            return _evaluate(node, facts, unmeasured)
        conditions = tuple((str(name), expected) for name, expected in node.items())
        for name, expected in conditions:
            if not _condition(name, expected, facts, unmeasured):
                return False, ()
        return True, conditions
    if not isinstance(node, Sequence) or isinstance(node, (str, bytes)):
        raise RubricConfigError(f"{RUBRIC_PATH}: all_of must be a mapping or a list")
    matched: list[tuple[str, Any]] = []
    for item in node:
        holds, conditions = _evaluate(item, facts, unmeasured)
        if not holds:
            return False, ()
        matched.extend(conditions)
    return True, tuple(matched)


# --------------------------------------------------------------------------- #
# The decision and its Portuguese justification
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class RubricDecision:
    """The rating the rubric picked, which table decided it and why."""

    table: str
    key: str
    rating: int
    reason_pt: str
    facts: dict[str, Any]
    conditions: tuple[tuple[str, Any], ...] = ()
    unmeasured: tuple[str, ...] = ()
    fallback_reason: str | None = None

    @property
    def is_default(self) -> bool:
        """True when no rule matched and ``default`` of the table applied."""
        return self.key == "default"


@dataclass(frozen=True, slots=True)
class ReviewGrading:
    """One graded review: the ``review_result``, the rubric decision and the metrics.

    ``evidence``/``capt_failure`` record the CAPT attempt (their absence means the
    T4.3 path of the route: no assessor installed), and ``scores`` carries the
    columns the review log writes.
    """

    result: dict[str, Any]
    decision: RubricDecision
    scores: ReviewScores = field(default_factory=ReviewScores)
    evidence: dict[str, Any] | None = None
    capt_failure: CaptFailure | None = None
    studio: dict[str, Any] = field(default_factory=dict)
    fsrs: dict[str, Any] = field(default_factory=dict)

    @property
    def rating(self) -> int:
        """The FSRS rating of the decision (1–4)."""
        return self.decision.rating

    @property
    def matched(self) -> str:
        """The rubric key that decided (``again`` … ``good`` or ``default``)."""
        return self.decision.key

    @property
    def table(self) -> str:
        """``capt`` or ``fallback_without_capt``."""
        return self.decision.table

    @property
    def open_studio(self) -> bool:
        """True when the rubric asks the Take Studio to open (T6.1)."""
        return bool(self.studio.get("open_studio"))

    def as_semantic_json(self) -> dict[str, Any]:
        """The shape stored in ``ep.spoken_review_logs.semantic_json`` (§3.5).

        The keys of the T4.3 payload are kept (``review_result``, ``rubric``,
        ``reason_pt``); the CAPT attempt adds ``acoustic_evidence`` / ``capt_error``,
        the logged metrics and the studio/FSRS policies of the rubric.
        """
        rubric_block: dict[str, Any] = {
            "table": self.decision.table,
            "matched": self.decision.key,
            "rating": self.decision.rating,
            "conditions": [[name, expected] for name, expected in self.decision.conditions],
            "facts": dict(self.decision.facts),
        }
        if self.decision.fallback_reason is not None:
            rubric_block["fallback_reason"] = self.decision.fallback_reason
        if self.decision.unmeasured:
            rubric_block["unmeasured"] = list(self.decision.unmeasured)
        payload: dict[str, Any] = {
            "review_result": dict(self.result),
            "rubric": rubric_block,
            "reason_pt": self.decision.reason_pt,
            "scores": self.scores.as_dict(),
            "studio": dict(self.studio),
            "fsrs": dict(self.fsrs),
        }
        if self.evidence is not None:
            payload["acoustic_evidence"] = dict(self.evidence)
        if self.capt_failure is not None:
            payload["capt_error"] = self.capt_failure.as_dict()
        return payload


def _seconds(value: float) -> str:
    """Portuguese decimal comma, one decimal: ``1,2``."""
    return f"{float(value):.1f}".replace(".", ",")


def _score_text(value: Any) -> str:
    """A 0–100 score in Portuguese: ``84`` or ``84,3``."""
    text = f"{float(value):.1f}"
    if text.endswith(".0"):
        text = text[:-2]
    return text.replace(".", ",")


def _condition_reason(name: str, expected: Any, facts: Mapping[str, Any]) -> str:
    """Short factual Portuguese phrase for one condition that made the rule match."""
    fact, operator = _split_condition(name)
    value = facts.get(fact)
    if value is None:  # pragma: no cover - a matched condition was measured
        return "fator não medido"
    if fact == "target_structure_present":
        return "estrutura-alvo presente" if value else "estrutura-alvo ausente"
    if fact in {"accuracy", "prosody"}:
        label = "acurácia" if fact == "accuracy" else "prosódia"
        text = f"{label} {_score_text(value)}"
        if operator == "_lt":
            return f"{text} (<{_score_text(expected)})"
        if operator == "_lte":
            return f"{text} (≤{_score_text(expected)})"
        if operator == "_gt":
            return f"{text} (>{_score_text(expected)})"
        if operator == "_gte":
            return f"{text} (≥{_score_text(expected)})"
        if operator == "_between" and isinstance(expected, Sequence):
            low, high = expected
            return f"{text} ({_score_text(low)}–{_score_text(high)})"
        return text
    if fact == "fillers":
        if value == 0:
            return "sem hesitações"
        return "1 hesitação" if value == 1 else f"{value} hesitações"
    if fact == "speech_onset_s":
        onset = float(value)
        text = f"início da fala em {_seconds(onset)} s"
        if operator == "_between" and isinstance(expected, Sequence):
            low, high = expected
            return f"{text} (entre {_seconds(float(low))} e {_seconds(float(high))} s)"
        if operator == "_gt":
            return f"{text} (>{_seconds(float(expected))} s)"
        if operator == "_gte":
            return f"{text} (≥{_seconds(float(expected))} s)"
        if operator == "_lt":
            return f"{text} (<{_seconds(float(expected))} s)"
        if operator == "_lte":
            return f"{text} (≤{_seconds(float(expected))} s)"
        return text
    if fact == "long_midclause_pause":
        return "pausa longa no meio da cláusula"
    if fact == "anomalous_pauses":
        return "sem pausas anômalas" if value is False else "pausas anômalas"
    if fact == "critical_pb_interference":
        return (
            "sem interferência PB crítica" if value is False else "interferência PB crítica medida"
        )
    if fact == "spontaneous_live_correct":
        return "uso espontâneo correto em role-play"
    raise RubricConfigError(f"{RUBRIC_PATH} uses unknown fact {fact!r}")


def _reason(facts: Mapping[str, Any], conditions: Sequence[tuple[str, Any]]) -> str:
    """Join the Portuguese phrases of the matched conditions into one sentence."""
    phrases: list[str] = []
    for name, expected in conditions:
        phrase = _condition_reason(name, expected, facts)
        if phrase not in phrases:
            phrases.append(phrase)
    if not phrases:  # pragma: no cover - a matched rule always carries conditions
        return "Resposta avaliada pela rubrica CAPT."
    text = "; ".join(phrases)
    return f"{text[0].upper()}{text[1:]}."


def _fallback_note(code: str) -> str:
    """Portuguese note appended to the T4.3 reason when the fallback was forced."""
    label = CAPT_FALLBACK_PT.get(code, CAPT_FALLBACK_PT["capt_error"])
    return f"Avaliação sem CAPT: {label}."


def _with_deviations(decision: RubricDecision, result: Mapping[str, Any]) -> RubricDecision:
    """Quote up to two typed deviations, exactly as the T4.3 grader does.

    The v1 reason of ``app.ext.grading.semantic`` appends ``tipo: 'dito' → 'esperado'``;
    keeping the same suffix here means the learner sees the same factual difference
    whether the full CAPT table or the fallback table decided the rating.
    """
    note = semantic.deviation_note(result)
    if note is None:
        return decision
    reason = _bounded(f"{decision.reason_pt.rstrip('.')} · {note}.", MAX_REASON_CHARS)
    return replace(decision, reason_pt=reason)


def _bounded(value: str, limit: int) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


# --------------------------------------------------------------------------- #
# Table evaluation
# --------------------------------------------------------------------------- #
def evaluate_capt(
    facts: ReviewFacts, *, rubric: Mapping[str, Any] | None = None
) -> RubricDecision:
    """Apply the full CAPT table in ``precedence`` order, else ``default``.

    ``facts`` must carry both acoustic axes (:attr:`ReviewFacts.capt_ready`);
    :func:`evaluate_review` is the entry point that chooses this table or the
    fallback one, so a missing axis can never be read as a score.
    """
    if not facts.capt_ready:
        raise RubricInputError(
            "the full CAPT table needs measured accuracy and prosody; "
            "use evaluate_review() to fall back without CAPT"
        )
    data = _rubric_data(rubric)
    values = facts.as_dict()
    unmeasured: set[str] = set()
    for key in _precedence(data):
        rule = data.get(key)
        if not isinstance(rule, Mapping):
            raise RubricConfigError(f"{RUBRIC_PATH} has no {key!r} CAPT rule")
        holds, conditions = _evaluate(rule, values, unmeasured)
        if holds:
            return RubricDecision(
                table=CAPT_TABLE,
                key=key,
                rating=semantic.rating_for_key(key),
                reason_pt=_reason(values, conditions),
                facts=values,
                conditions=conditions,
                unmeasured=tuple(sorted(unmeasured)),
            )
    default = _default_key(data)
    return RubricDecision(
        table=CAPT_TABLE,
        key="default",
        rating=semantic.rating_for_key(default),
        reason_pt=(
            "Nenhuma regra da rubrica CAPT fechou; "
            f"nota padrão: {KEY_LABEL_PT.get(default, default)}."
        ),
        facts=values,
        unmeasured=tuple(sorted(unmeasured)),
    )


def fallback_decision(
    facts: ReviewFacts,
    *,
    fallback_reason: str | None = None,
    rubric: Mapping[str, Any] | None = None,
    result: Mapping[str, Any] | None = None,
) -> RubricDecision:
    """Apply ``fallback_without_capt`` through the T4.3 evaluator, with the reason.

    The table itself is evaluated by :func:`app.ext.grading.semantic.evaluate_fallback`
    so the v1 reason and behaviour are preserved exactly; this function only wraps
    its decision with the table label, the typed deviations of the answer and the
    recorded reason (in that order, so the sentence still reads as a fact list).
    """
    data = _rubric_data(rubric)
    table = data.get(FALLBACK_TABLE)
    if not isinstance(table, Mapping):
        raise RubricConfigError(f"{RUBRIC_PATH} has no {FALLBACK_TABLE} table")
    base = semantic.evaluate_fallback(facts.answer_facts(), rubric=data)
    reason = base.reason_pt
    note = semantic.deviation_note(result) if result is not None else None
    if note is not None:
        reason = f"{reason.rstrip('.')} · {note}."
    if fallback_reason is not None:
        reason = f"{reason.rstrip('.')}. {_fallback_note(fallback_reason)}"
    return RubricDecision(
        table=FALLBACK_TABLE,
        key=base.key,
        rating=base.rating,
        reason_pt=_bounded(reason, MAX_REASON_CHARS),
        facts=facts.as_dict(),
        conditions=base.conditions,
        fallback_reason=fallback_reason,
    )


# --------------------------------------------------------------------------- #
# Reading the acoustic evidence (T5.1)
# --------------------------------------------------------------------------- #
def long_pause_threshold_ms() -> float:
    """The T4.2 definition of a long pause, in milliseconds.

    Imported from :mod:`app.ext.verbatim.metrics` so the rubric and the
    ``ep.utterances.long_pause_count`` of the session audit can never disagree on
    what a long pause is.  It is a *measurement* definition of T4.2, not a rubric
    threshold: the YAML only says ``long_midclause_pause: true``.
    """
    from app.ext.verbatim.metrics import LONG_PAUSE_MS

    return float(LONG_PAUSE_MS)


def _score_of(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RubricEvidenceError(
            f"acoustic_evidence.{field_name} must be a number or null, got {value!r}"
        )
    number = float(value)
    if not 0.0 <= number <= 100.0:
        raise RubricEvidenceError(
            f"acoustic_evidence.{field_name} must be within 0..100, got {number}"
        )
    return number


def _optional_ms(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RubricEvidenceError(
            f"acoustic_evidence.words[].{field_name} must be a number or null, got {value!r}"
        )
    number = float(value)
    if number < 0:
        raise RubricEvidenceError(
            f"acoustic_evidence.words[].{field_name} must be >= 0, got {number}"
        )
    return number


def _word_sequence(words: Any) -> list[Mapping[str, Any]]:
    if not isinstance(words, Sequence) or isinstance(words, (str, bytes)):
        raise RubricEvidenceError("acoustic_evidence.words must be a list")
    entries: list[Mapping[str, Any]] = []
    for word in words:
        if not isinstance(word, Mapping):
            raise RubricEvidenceError(
                f"acoustic_evidence.words[] must be objects, got {type(word).__name__}"
            )
        entries.append(word)
    return entries


def _long_midclause_pause(words: Sequence[Mapping[str, Any]]) -> bool | None:
    """Interior word gap > T4.2 long pause; ``None`` when timings are missing."""
    timed: list[tuple[float, float]] = []
    for word in words:
        offset = _optional_ms(word.get("offset_ms"), "offset_ms")
        duration = _optional_ms(word.get("duration_ms"), "duration_ms")
        if offset is None or duration is None:
            continue
        timed.append((offset, offset + duration))
    if len(timed) < 2:
        return None
    threshold = long_pause_threshold_ms()
    for (_, previous_end), (start, _) in zip(timed, timed[1:], strict=False):
        if start - previous_end > threshold:
            return True
    return False


def _anomalous_pauses(prosody: Any) -> bool | None:
    """``prosody.unexpected_break``; ``None`` when the prosody pass is absent."""
    if prosody is None:
        return None
    if not isinstance(prosody, Mapping):
        raise RubricEvidenceError("acoustic_evidence.prosody must be an object or null")
    flag = prosody.get("unexpected_break")
    if not isinstance(flag, bool):
        raise RubricEvidenceError(
            "acoustic_evidence.prosody.unexpected_break must be a boolean"
        )
    return flag


def _heard_ipa(words: Sequence[Mapping[str, Any]]) -> str | None:
    """IPA of what was heard, per word (NBest candidate or the reference phoneme).

    The provider's ``NBestPhonemes`` are candidates *different* from the expected
    phoneme, so a correctly pronounced phoneme has no heard alternative: the same
    ``heard or expected`` convention of the taxonomy mapping is used here.
    """
    parts: list[str] = []
    for word in words:
        phonemes = word.get("phonemes", [])
        if not isinstance(phonemes, Sequence) or isinstance(phonemes, (str, bytes)):
            raise RubricEvidenceError("acoustic_evidence.words[].phonemes must be a list")
        symbols: list[str] = []
        for phoneme in phonemes:
            if not isinstance(phoneme, Mapping):
                raise RubricEvidenceError(
                    "acoustic_evidence.words[].phonemes[] must be objects"
                )
            symbol = phoneme.get("heard") or phoneme.get("phoneme")
            if not isinstance(symbol, str):
                continue
            text = symbol.strip()
            if text:
                symbols.append(text[:40])
        word_ipa = "".join(symbols)
        if word_ipa:
            parts.append(word_ipa)
    text = " ".join(parts).strip()
    return text[:MAX_HEARD_IPA_CHARS] or None


def parse_evidence(evidence: Mapping[str, Any]) -> CaptEvidence:
    """Parse and validate one ``acoustic_evidence`` object into CAPT facts.

    Raises :class:`RubricEvidenceError` when the payload is not the canonical
    T5.1 contract; :func:`evaluate_review` turns that into a recorded fallback, so
    a malformed provider payload can never crash a review.
    """
    if not isinstance(evidence, Mapping):
        raise RubricEvidenceError(
            f"acoustic_evidence must be an object, got {type(evidence).__name__}"
        )
    overall = evidence.get("overall")
    if not isinstance(overall, Mapping):
        raise RubricEvidenceError("acoustic_evidence has no overall object")
    accuracy = _score_of(overall.get("accuracy_score"), "overall.accuracy_score")
    if accuracy is None:
        raise RubricEvidenceError("acoustic_evidence has no overall.accuracy_score")
    words = _word_sequence(evidence.get("words", []))
    deviations = evidence.get("deviations", [])
    if not isinstance(deviations, Sequence) or isinstance(deviations, (str, bytes)):
        raise RubricEvidenceError("acoustic_evidence.deviations must be a list")
    for deviation in deviations:
        if not isinstance(deviation, Mapping):
            raise RubricEvidenceError(
                f"acoustic_evidence.deviations[] must be objects, got "
                f"{type(deviation).__name__}"
            )
    return CaptEvidence(
        accuracy=accuracy,
        prosody=_score_of(overall.get("prosody_score"), "overall.prosody_score"),
        pron_score=_score_of(overall.get("pron_score"), "overall.pron_score"),
        fluency_score=_score_of(overall.get("fluency_score"), "overall.fluency_score"),
        heard_ipa=_heard_ipa(words),
        long_midclause_pause=_long_midclause_pause(words),
        anomalous_pauses=_anomalous_pauses(evidence.get("prosody")),
        critical_pb_interference=bool(deviations),
    )


# --------------------------------------------------------------------------- #
# The review entry point
# --------------------------------------------------------------------------- #
def capt_failure(error: BaseException) -> CaptFailure:
    """Map one raised CAPT/T5.1 error onto the recorded fallback reason."""
    code = "capt_error"
    for cls in type(error).__mro__:
        mapped = CAPT_ERROR_CODES.get(cls.__name__)
        if mapped is not None:
            code = mapped
            break
    detail = _bounded(f"{type(error).__name__}: {error}", MAX_CAPT_ERROR_CHARS)
    return CaptFailure(code=code, detail=detail)


def _answer_facts(
    *, review_result: Mapping[str, Any], transcript: str, onset_latency_ms: int
) -> semantic.AnswerFacts:
    """Validate the review inputs and measure the facts the API does not supply."""
    if not isinstance(review_result, Mapping):
        raise RubricInputError(
            f"review_result must be an object, got {type(review_result).__name__}"
        )
    structure = review_result.get("target_structure_present")
    meaning = review_result.get("meaning_ok")
    if not isinstance(structure, bool) or not isinstance(meaning, bool):
        raise RubricInputError(
            "review_result must carry boolean target_structure_present and meaning_ok"
        )
    if not isinstance(transcript, str) or not transcript.strip():
        raise RubricInputError("transcript is empty: there is no answer to grade")
    if isinstance(onset_latency_ms, bool) or not isinstance(onset_latency_ms, int):
        raise RubricInputError(
            f"onset_latency_ms must be an integer, got {onset_latency_ms!r}"
        )
    if onset_latency_ms < 0:
        raise RubricInputError(f"onset_latency_ms must be >= 0, got {onset_latency_ms}")
    return semantic.AnswerFacts(
        target_structure_present=structure,
        meaning_ok=meaning,
        fillers=semantic.count_fillers(transcript.strip()),
        speech_onset_s=semantic.onset_seconds(onset_latency_ms),
    )


def _review_facts(
    base: semantic.AnswerFacts, capt: CaptEvidence | None, *, spontaneous_live_correct: bool
) -> ReviewFacts:
    facts = ReviewFacts(
        target_structure_present=base.target_structure_present,
        meaning_ok=base.meaning_ok,
        fillers=base.fillers,
        speech_onset_s=base.speech_onset_s,
        spontaneous_live_correct=spontaneous_live_correct,
    )
    if capt is None:
        return facts
    return ReviewFacts(
        target_structure_present=facts.target_structure_present,
        meaning_ok=facts.meaning_ok,
        fillers=facts.fillers,
        speech_onset_s=facts.speech_onset_s,
        accuracy=capt.accuracy,
        prosody=capt.prosody,
        long_midclause_pause=capt.long_midclause_pause,
        anomalous_pauses=capt.anomalous_pauses,
        critical_pb_interference=capt.critical_pb_interference,
        spontaneous_live_correct=spontaneous_live_correct,
    )


def evaluate_review(
    *,
    review_result: Mapping[str, Any],
    transcript: str,
    onset_latency_ms: int,
    evidence: Mapping[str, Any] | None = None,
    capt_failure: CaptFailure | None = None,
    spontaneous_live_correct: bool = False,
    rubric: Mapping[str, Any] | None = None,
) -> ReviewGrading:
    """Rate one spoken review with the canonical CAPT → FSRS rubric.

    ``evidence`` is the ``acoustic_evidence`` T5.1 produced for the take;
    ``capt_failure`` is the recorded reason CAPT could not produce it.  The full
    CAPT table applies only when both acoustic axes were measured; otherwise the
    T4.3 fallback table applies and the reason travels in the decision.  The
    injected ``rubric`` is the test seam (production reads the canonical file).
    """
    data = _rubric_data(rubric)
    base = _answer_facts(
        review_result=review_result, transcript=transcript, onset_latency_ms=onset_latency_ms
    )
    failure = capt_failure
    capt: CaptEvidence | None = None
    stored_evidence: dict[str, Any] | None = None
    if failure is None and evidence is not None:
        try:
            capt = parse_evidence(evidence)
        except RubricEvidenceError as error:
            failure = CaptFailure(
                code="capt_invalid_evidence", detail=_bounded(str(error), MAX_CAPT_ERROR_CHARS)
            )
            logger.warning("the CAPT evidence of a review is invalid: %s", error)
        else:
            stored_evidence = dict(evidence)
    if capt is not None and capt.prosody is None:
        failure = CaptFailure(
            code="capt_missing_prosody",
            detail=(
                "acoustic_evidence.overall.prosody_score is null: the en-US prosody pass "
                "of ADR-019 did not run (or failed)"
            ),
        )
    facts = _review_facts(base, capt, spontaneous_live_correct=spontaneous_live_correct)
    if capt is not None and failure is None:
        decision = _with_deviations(evaluate_capt(facts, rubric=data), review_result)
    else:
        decision = fallback_decision(
            facts,
            fallback_reason=failure.code if failure is not None else None,
            rubric=data,
            result=review_result,
        )
    scores = ReviewScores.from_capt(capt) if capt is not None else ReviewScores()
    grading = ReviewGrading(
        result=dict(review_result),
        decision=decision,
        scores=scores,
        evidence=stored_evidence,
        capt_failure=failure,
        studio=studio_plan(decision.rating, rubric=data),
        fsrs=fsrs_policy(decision.rating, rubric=data),
    )
    logger.info(
        "review rubric: table=%s matched=%s rating=%s accuracy=%s prosody=%s onset=%.3fs",
        grading.table,
        grading.matched,
        grading.rating,
        None if capt is None else capt.accuracy,
        None if capt is None else capt.prosody,
        facts.speech_onset_s,
    )
    return grading


# --------------------------------------------------------------------------- #
# Policies of the other rubric blocks (§3.6)
# --------------------------------------------------------------------------- #
def studio_plan(rating: int, *, rubric: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``on_again_or_hard`` of the rubric: whether/where the Take Studio opens.

    The trigger is ``open_studio`` *and* the rating being Again/Hard: both the
    boolean and the guide speeds/target/repetition ceiling come from the YAML, so
    T6.1 never hardcodes them.
    """
    data = _rubric_data(rubric)
    block = data.get(STUDIO_BLOCK)
    if not isinstance(block, Mapping):
        raise RubricConfigError(f"{RUBRIC_PATH} has no {STUDIO_BLOCK} block")
    speeds = block.get("guide_speeds")
    if not isinstance(speeds, Sequence) or isinstance(speeds, (str, bytes)):
        raise RubricConfigError(f"{RUBRIC_PATH}:{STUDIO_BLOCK}.guide_speeds must be a list")
    target = block.get("target_score")
    reps = block.get("max_reps_per_passage")
    if isinstance(target, bool) or not isinstance(target, int):
        raise RubricConfigError(f"{RUBRIC_PATH}:{STUDIO_BLOCK}.target_score must be an integer")
    if isinstance(reps, bool) or not isinstance(reps, int):
        raise RubricConfigError(
            f"{RUBRIC_PATH}:{STUDIO_BLOCK}.max_reps_per_passage must be an integer"
        )
    return {
        "open_studio": bool(block.get("open_studio")) and rating in AGAIN_OR_HARD,
        "guide_speeds": [_number(speed, where=f"{STUDIO_BLOCK}.guide_speeds") for speed in speeds],
        "target_score": target,
        "max_reps_per_passage": reps,
    }


def fsrs_policy(rating: int, *, rubric: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``fsrs_on_good`` / ``fsrs_on_easy`` of the rubric for the given rating."""
    block_key = FSRS_BLOCK_BY_RATING.get(int(rating))
    if block_key is None:
        return {}
    block = _rubric_data(rubric).get(block_key)
    if not isinstance(block, Mapping):
        raise RubricConfigError(f"{RUBRIC_PATH} has no {block_key} block")
    return dict(block)


# --------------------------------------------------------------------------- #
# Seam for the API layer: T5.1's synchronous take assessment
# --------------------------------------------------------------------------- #
def sync_takes_assessor(
    *, record: bool = True, mode: str = "scripted"
) -> EvidenceAssessor:
    """Build the production CAPT assessor of the review route (T5.1 ``evaluate_take``).

    Wired once by the app bootstrap::

        from app.ext.api.reviews import set_capt_assessor
        from app.ext.grading.rubric import sync_takes_assessor
        set_capt_assessor(sync_takes_assessor())

    The import of :mod:`app.ext.capt.sync_takes` happens inside the call, so a
    deployment without the CAPT stack can still import the grading package; a
    provider/budget failure is raised to the route, which records it and falls
    back (it never 500s the review).
    """

    async def assess(audio: bytes, content_type: str, reference_text: str) -> Mapping[str, Any]:
        from app.ext.capt.sync_takes import evaluate_take

        take = await evaluate_take(
            audio, reference_text=reference_text, mode=mode, record=record
        )
        return dict(take.evidence)

    return assess


def clear_caches() -> None:
    """Drop the cached rubric (tests that rewrite the canonical YAML)."""
    load_rubric.cache_clear()


__all__ = [
    "AGAIN_OR_HARD",
    "CAPT_ERROR_CODES",
    "CAPT_FALLBACK_PT",
    "CAPT_TABLE",
    "FALLBACK_TABLE",
    "FSRS_BLOCK_BY_RATING",
    "KEY_LABEL_PT",
    "MAX_CAPT_ERROR_CHARS",
    "MAX_HEARD_IPA_CHARS",
    "MAX_REASON_CHARS",
    "RATING_BY_KEY",
    "RUBRIC_PATH",
    "STUDIO_BLOCK",
    "CaptEvidence",
    "CaptFailure",
    "EvidenceAssessor",
    "ReviewFacts",
    "ReviewGrading",
    "ReviewScores",
    "RubricConfigError",
    "RubricDecision",
    "RubricError",
    "RubricEvidenceError",
    "RubricInputError",
    "capt_failure",
    "clear_caches",
    "evaluate_capt",
    "evaluate_review",
    "fallback_decision",
    "fsrs_policy",
    "load_rubric",
    "long_pause_threshold_ms",
    "parse_evidence",
    "studio_plan",
    "sync_takes_assessor",
]
