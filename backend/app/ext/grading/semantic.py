"""Semantic grader of the oral review queue (ROADMAP §7 T4.3, Apêndice A.4).

Two halves, deliberately separate:

* **the model** compares the verbatim transcript of the learner's answer with the
  card target and the situational cue. The canonical prompt is
  ``content/prompts/review_semantic.txt`` (Apêndice A.4, generated from the
  ROADMAP) and the answer is a JSON object validated against
  ``content/schemas/review_result.json``. The model never judges pronunciation
  (there is no CAPT in v1: that is T5.1/T6.2) and its
  ``suggested_rating_without_capt`` is **informational only**;
* **the rubric** decides the FSRS rating. ``content/rubrics/review_rubric.yaml``
  (§3.6) is the single source of the thresholds, read through
  :mod:`app.ext.core.config`. Without acoustic evidence the table that applies is
  ``fallback_without_capt`` — ``target_structure_present``, ``meaning_ok``, the
  filler count measured on the verbatim and the speech-onset latency — evaluated
  in the canonical ``precedence`` order, else ``default``. The full CAPT rubric
  (accuracy/prosody) is T6.2 and reuses this same evaluator idea in
  ``app.ext.grading.rubric``.

The rating scale is the FSRS one (``again`` 1, ``hard`` 2, ``good`` 3, ``easy``
4 — :func:`app.ext.srs.scheduler.to_rating`).

Nothing here writes ``ep.spoken_review_logs``: the single writer is
:func:`app.ext.srs.queue.review`, called by the API layer, so the append-only log
keeps one owner. Every failure mode is typed, because the HTTP layer has to tell
"the model answered garbage" (:class:`SemanticAnswerError`, retryable) from "the
provider is down" (:class:`SemanticUnavailable`).
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Final

import jsonschema

from app.ext.core import config as ext_config

logger = logging.getLogger("app.ext.grading.semantic")

#: Canonical prompt (Apêndice A.4) and answer contract of the grader.
PROMPT_NAME: Final = "review_semantic.txt"
SCHEMA_PATH: Final = "content/schemas/review_result.json"
SCHEMA_NAME: Final = "review_result"

#: Rubric of §3.6 and the table that applies while CAPT is not wired in.
RUBRIC_PATH: Final = "content/rubrics/review_rubric.yaml"
FALLBACK_TABLE: Final = "fallback_without_capt"

#: Provider profile of ``config/providers.yaml``. A.4 is a bounded comparison of
#: two sentences (it does not judge pronunciation), so the cheapest text profile
#: of §3.6 answers it; moving it is a config decision, not a code change.
SEMANTIC_PROFILE: Final = "voice_fast"

#: ``ep.spoken_review_logs.mode`` of a review answered in the queue (§3.5).
REVIEW_MODE: Final = "active_drill"

#: Rubric key -> FSRS rating (Again/Hard/Good/Easy).
RATING_BY_KEY: Final[Mapping[str, int]] = {
    "again": 1,
    "hard": 2,
    "good": 3,
    "easy": 4,
}

#: Guiding label of each rubric key, used by the Portuguese reason.
KEY_LABEL_PT: Final[Mapping[str, str]] = {
    "again": "De novo",
    "hard": "Difícil",
    "good": "Bom",
    "easy": "Fácil",
}

#: Deviation type -> short Portuguese label of the revealed diff.
DEVIATION_PT: Final[Mapping[str, str]] = {
    "missing_subject": "sujeito ausente",
    "missing_object": "objeto ausente",
    "wrong_preposition": "preposição",
    "literal_translation": "tradução literal",
    "tense_aspect": "tempo/aspecto",
    "missing_collocation": "colocação",
    "register": "registro",
    "other": "ajuste",
}

#: Differences quoted in the Portuguese reason (the rest stay in the JSON).
MAX_REASON_DEVIATIONS: Final = 2

#: Local checkout path of the router package (deployments install it instead).
LOCAL_ROUTER_PATH: Final = "packages/llm_router"

_OPERATORS: Final = ("_between", "_gte", "_lte", "_gt", "_lt", "_eq")


class SemanticError(RuntimeError):
    """Base class of every grading failure."""


class SemanticInputError(SemanticError):
    """The transcript or the latency handed to the grader is unusable."""


class SemanticAnswerError(SemanticError):
    """The model answer does not satisfy ``review_result`` (retryable)."""


class SemanticUnavailable(SemanticError):
    """No model could answer: provider, configuration or transport failure."""


class SemanticRubricError(SemanticError):
    """``review_rubric.yaml`` is missing a table, a threshold or a key."""


# --------------------------------------------------------------------------- #
# Prompt and answer contract
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=1)
def load_schema() -> dict[str, Any]:
    """``content/schemas/review_result.json`` (Draft 2020-12), checked once."""
    path = ext_config.repo_root() / SCHEMA_PATH
    if not path.is_file():
        raise SemanticError(f"missing schema {SCHEMA_PATH} at {path}")
    schema: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return schema


@lru_cache(maxsize=1)
def load_rubric() -> dict[str, Any]:
    """The canonical rubric of §3.6, required to carry the fallback table."""
    rubric: dict[str, Any] = dict(ext_config.review_rubric())
    if not isinstance(rubric.get(FALLBACK_TABLE), Mapping):
        raise SemanticRubricError(f"{RUBRIC_PATH} has no {FALLBACK_TABLE} table")
    if not rubric.get("precedence"):
        raise SemanticRubricError(f"{RUBRIC_PATH} has no precedence list")
    return rubric


@lru_cache(maxsize=1)
def _llm() -> Any:
    """The imported :mod:`llm_router` package (deferred, checkout-path aware)."""
    try:
        import llm_router
    except ImportError:
        local = ext_config.repo_root() / LOCAL_ROUTER_PATH
        if not local.is_dir():
            raise SemanticUnavailable(
                "llm_router is not importable and packages/llm_router is missing; run "
                "`pip install -e packages/llm_router` (ROADMAP T2.1)"
            ) from None
        if str(local) not in sys.path:
            sys.path.insert(0, str(local))
        import llm_router
    return llm_router


def default_router() -> Any:
    """Process-wide router (``FakeRouter`` in tests and without API keys)."""
    return _llm().get_router()


def build_messages(
    *,
    prompt_cue: str,
    target_sentence: str,
    transcript: str,
    onset_latency_ms: int,
    fillers: int,
) -> list[Any]:
    """System prompt A.4 plus one user message with the card, the answer and the timing.

    A.4 is the canonical text byte for byte (ROADMAP §3.8); the situational cue and
    the target travel in the user message so the prompt itself never depends on
    session data (same shape as the A.8/A.9 workers of T3.6).
    """
    message = _llm().Message
    system = ext_config.read_prompt(PROMPT_NAME).strip()
    payload = {
        "card": {
            "prompt_cue_pt": prompt_cue,
            "target_sentence": target_sentence,
        },
        "answer": {
            "verbatim": transcript,
            "speech_onset_ms": onset_latency_ms,
            "fillers": fillers,
        },
        "context": {
            "task": "semantic comparison of a spoken review answer",
            "capt_available": False,
            "judge_pronunciation": False,
            "schema": SCHEMA_PATH,
        },
    }
    return [
        message(role="system", content=system),
        message(role="user", content=json.dumps(payload, ensure_ascii=False)),
    ]


def validate_result(data: object, *, schema: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Validate one answer against ``review_result`` and return it as a plain dict.

    The router validates before answering; this second pass is what makes the
    contract local to the grader (a router injected by a worker or a test cannot
    skip it).
    """
    if not isinstance(data, Mapping):
        raise SemanticAnswerError(
            f"{SCHEMA_NAME} answer must be a JSON object, got {type(data).__name__}"
        )
    contract = dict(schema) if schema is not None else load_schema()
    validator = jsonschema.Draft202012Validator(contract)
    failures = sorted(validator.iter_errors(dict(data)), key=lambda item: list(item.absolute_path))
    if failures:
        details = "; ".join(
            f"{'/'.join(str(part) for part in error.absolute_path) or '<root>'}: "
            f"{error.message}"
            for error in failures[:5]
        )
        raise SemanticAnswerError(f"{SCHEMA_NAME} answer rejected by {SCHEMA_PATH}: {details}")
    return dict(data)


# --------------------------------------------------------------------------- #
# Facts measured in code (never asked to the model)
# --------------------------------------------------------------------------- #
def count_fillers(transcript: str) -> int:
    """Disfluencies of the verbatim, by the canonical lexicon of T4.2.

    The count is delegated to :func:`app.ext.verbatim.metrics.filler_counts`, the
    same function the verbatim worker and ``eval/eval_verbatim.py`` use against the
    golden set, so the ``fillers_*`` rules of the rubric and the F1 of R4.3 can
    never disagree on what a filler is. The import is local because
    :mod:`app.ext.verbatim` builds the provider client at import time.
    """
    from app.ext.verbatim.metrics import filler_counts

    return sum(filler_counts(transcript).values())


def onset_seconds(onset_latency_ms: int) -> float:
    """Speech-onset latency in seconds (the unit of every ``speech_onset_*`` rule)."""
    return round(int(onset_latency_ms) / 1000.0, 3)


@dataclass(frozen=True, slots=True)
class AnswerFacts:
    """What the rubric may look at without acoustic evidence (T4.3 v1)."""

    target_structure_present: bool
    meaning_ok: bool
    fillers: int
    speech_onset_s: float

    def as_dict(self) -> dict[str, Any]:
        """The mapping the rule evaluator reads."""
        return {
            "target_structure_present": self.target_structure_present,
            "meaning_ok": self.meaning_ok,
            "fillers": self.fillers,
            "speech_onset_s": self.speech_onset_s,
        }


@dataclass(frozen=True, slots=True)
class RatingDecision:
    """The rating the rubric picked, why, and the facts behind it."""

    key: str
    rating: int
    reason_pt: str
    facts: AnswerFacts
    conditions: tuple[tuple[str, Any], ...] = ()

    @property
    def is_default(self) -> bool:
        """True when no rule matched and ``default`` of the rubric applied."""
        return self.key == "default"


@dataclass(frozen=True, slots=True)
class SemanticGrading:
    """One graded answer: the validated ``review_result`` plus the rubric decision."""

    result: dict[str, Any]
    decision: RatingDecision
    attempts: int = 1

    @property
    def model_rating(self) -> int:
        """The model's own suggestion (informational; the rubric decides)."""
        return int(self.result.get("suggested_rating_without_capt", 0))

    def as_semantic_json(self) -> dict[str, Any]:
        """The shape stored in ``ep.spoken_review_logs.semantic_json`` (§3.5)."""
        return {
            "review_result": dict(self.result),
            "rubric": {
                "table": FALLBACK_TABLE,
                "matched": self.decision.key,
                "rating": self.decision.rating,
                "conditions": [
                    [name, value] for name, value in self.decision.conditions
                ],
                "facts": self.decision.facts.as_dict(),
            },
            "reason_pt": self.decision.reason_pt,
        }


# --------------------------------------------------------------------------- #
# The rubric: fallback_without_capt, evaluated generically
# --------------------------------------------------------------------------- #
def _number(value: object, *, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SemanticRubricError(f"{RUBRIC_PATH}:{where} must be a number, got {value!r}")
    return float(value)


def _split_condition(name: str) -> tuple[str, str | None]:
    """``speech_onset_gt_s`` -> ``("speech_onset_s", "_gt")``; ``fillers`` -> no operator.

    The canonical rubric writes the unit *after* the operator (``_gt_s``,
    ``_between_s``) and omits it for unitless facts (``fillers_gte``), so the
    operator is looked for both at the end and before a trailing ``_s``.
    """
    for suffix in _OPERATORS:
        if name.endswith(suffix):
            return name[: -len(suffix)], suffix
        if name.endswith(f"{suffix}_s"):
            return f"{name[: -len(suffix) - 2]}_s", suffix
    return name, None


def _condition(name: str, expected: Any, facts: Mapping[str, Any]) -> bool:
    """Evaluate one ``<fact><operator>: <value>`` condition of the rubric."""
    fact, operator = _split_condition(name)
    if fact not in facts:
        raise SemanticRubricError(f"{RUBRIC_PATH} uses unknown fact {fact!r}")
    value = facts[fact]
    if operator is None:
        return value == expected
    if operator == "_between":
        if not isinstance(expected, Sequence) or isinstance(expected, (str, bytes)):
            raise SemanticRubricError(
                f"{RUBRIC_PATH}:{name} expects a [low, high] pair, got {expected!r}"
            )
        if len(expected) != 2:
            raise SemanticRubricError(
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


def _evaluate(node: Any, facts: Mapping[str, Any]) -> tuple[bool, tuple[tuple[str, Any], ...]]:
    """Evaluate one rule node, returning whether it holds and the facts that made it."""
    if isinstance(node, Mapping):
        if "any_of" in node:
            return _evaluate_any(node["any_of"], facts)
        if "all_of" in node:
            return _evaluate_all(node["all_of"], facts)
        return _evaluate_all(node, facts)
    if isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        return _evaluate_all(node, facts)
    raise SemanticRubricError(f"{RUBRIC_PATH} rule node must be a mapping, got {node!r}")


def _evaluate_any(node: Any, facts: Mapping[str, Any]) -> tuple[bool, tuple[tuple[str, Any], ...]]:
    if isinstance(node, Mapping):
        if "any_of" in node or "all_of" in node:
            return _evaluate(node, facts)
        matched: list[tuple[str, Any]] = []
        for name, expected in node.items():
            if _condition(name, expected, facts):
                matched.append((name, expected))
        return bool(matched), tuple(matched)
    if not isinstance(node, Sequence) or isinstance(node, (str, bytes)):
        raise SemanticRubricError(f"{RUBRIC_PATH}: any_of must be a mapping or a list")
    matched = []
    for item in node:
        holds, conditions = _evaluate(item, facts)
        if holds:
            matched.extend(conditions)
    return bool(matched), tuple(matched)


def _evaluate_all(node: Any, facts: Mapping[str, Any]) -> tuple[bool, tuple[tuple[str, Any], ...]]:
    if isinstance(node, Mapping):
        if "any_of" in node or "all_of" in node:
            return _evaluate(node, facts)
        conditions = tuple(node.items())
        for name, expected in conditions:
            if not _condition(name, expected, facts):
                return False, ()
        return True, conditions
    if not isinstance(node, Sequence) or isinstance(node, (str, bytes)):
        raise SemanticRubricError(f"{RUBRIC_PATH}: all_of must be a mapping or a list")
    matched: list[tuple[str, Any]] = []
    for item in node:
        holds, conditions = _evaluate(item, facts)
        if not holds:
            return False, ()
        matched.extend(conditions)
    return True, tuple(matched)


def rating_for_key(key: str) -> int:
    """FSRS rating of a rubric key (``again`` 1 … ``easy`` 4)."""
    try:
        return RATING_BY_KEY[key]
    except KeyError as error:
        raise SemanticRubricError(
            f"{RUBRIC_PATH} uses unknown rating key {key!r}; expected {sorted(RATING_BY_KEY)}"
        ) from error


def _seconds(value: float) -> str:
    """Portuguese decimal comma, one decimal: ``1,2``."""
    return f"{value:.1f}".replace(".", ",")


def _condition_reason(name: str, facts: AnswerFacts) -> str:
    """Short Portuguese phrase for one condition that made the rule match."""
    if name.startswith("target_structure_present"):
        return "estrutura-alvo presente" if facts.target_structure_present else "estrutura-alvo ausente"
    if name.startswith("meaning_ok"):
        return "sentido preservado" if facts.meaning_ok else "sentido diferente do alvo"
    if name.startswith("fillers"):
        if facts.fillers == 0:
            return "sem hesitações"
        return f"{facts.fillers} hesitação" if facts.fillers == 1 else f"{facts.fillers} hesitações"
    if name.startswith("speech_onset"):
        return f"pausa inicial de {_seconds(facts.speech_onset_s)} s"
    raise SemanticRubricError(f"{RUBRIC_PATH} uses unknown fact {name!r}")


def evaluate_fallback(
    facts: AnswerFacts, *, rubric: Mapping[str, Any] | None = None
) -> RatingDecision:
    """Apply ``fallback_without_capt`` in ``precedence`` order and build the reason.

    The thresholds are never written in Python: they come from
    ``content/rubrics/review_rubric.yaml`` (§3.6), so the code cannot drift from
    the canonical table.
    """
    data = dict(rubric) if rubric is not None else load_rubric()
    table = data.get(FALLBACK_TABLE)
    if not isinstance(table, Mapping):
        raise SemanticRubricError(f"{RUBRIC_PATH} has no {FALLBACK_TABLE} table")
    precedence = data.get("precedence") or []
    values = facts.as_dict()

    for key in precedence:
        rule = table.get(key)
        if not isinstance(rule, Mapping):
            raise SemanticRubricError(f"{RUBRIC_PATH}:{FALLBACK_TABLE}.{key} is missing")
        holds, conditions = _evaluate(rule, values)
        if holds:
            return RatingDecision(
                key=str(key),
                rating=rating_for_key(str(key)),
                reason_pt=_reason(facts, conditions),
                facts=facts,
                conditions=conditions,
            )

    default = str(data.get("default") or "hard")
    return RatingDecision(
        key="default",
        rating=rating_for_key(default),
        reason_pt=(
            "Nenhuma regra da rubrica de fallback fechou; "
            f"nota padrão: {KEY_LABEL_PT.get(default, default)}."
        ),
        facts=facts,
    )


def _reason(facts: AnswerFacts, conditions: Sequence[tuple[str, Any]]) -> str:
    """Join the Portuguese phrases of the matched conditions into one sentence."""
    phrases: list[str] = []
    for name, _expected in conditions:
        phrase = _condition_reason(name, facts)
        if phrase not in phrases:
            phrases.append(phrase)
    if not phrases:  # pragma: no cover - a matched rule always carries conditions
        return "Resposta avaliada pela rubrica."
    text = "; ".join(phrases)
    return f"{text[0].upper()}{text[1:]}."


def deviation_note(result: Mapping[str, Any]) -> str | None:
    """``quoted answer -> expected`` of up to two deviations, in Portuguese."""
    notes: list[str] = []
    deviations = result.get("deviations") or []
    for item in list(deviations)[:MAX_REASON_DEVIATIONS]:
        if not isinstance(item, Mapping):
            continue
        label = DEVIATION_PT.get(str(item.get("type")), str(item.get("type")))
        notes.append(f"{label}: '{item.get('quote')}' → '{item.get('expected')}'")
    return " · ".join(notes) or None


def _with_deviations(decision: RatingDecision, result: Mapping[str, Any]) -> RatingDecision:
    note = deviation_note(result)
    if note is None:
        return decision
    return replace(decision, reason_pt=f"{decision.reason_pt.rstrip('.')} · {note}.")


# --------------------------------------------------------------------------- #
# The model call
# --------------------------------------------------------------------------- #
def _require_transcript(transcript: object) -> str:
    if not isinstance(transcript, str):
        raise SemanticInputError(f"transcript must be a string, got {type(transcript).__name__}")
    text = transcript.strip()
    if not text:
        raise SemanticInputError("transcript is empty: there is no answer to grade")
    return text


def _require_onset(onset_latency_ms: object) -> int:
    if isinstance(onset_latency_ms, bool) or not isinstance(onset_latency_ms, int):
        raise SemanticInputError(
            f"onset_latency_ms must be an integer, got {onset_latency_ms!r}"
        )
    if onset_latency_ms < 0:
        raise SemanticInputError(f"onset_latency_ms must be >= 0, got {onset_latency_ms}")
    return onset_latency_ms


async def grade_answer(
    *,
    prompt_cue: str,
    target_sentence: str,
    transcript: str,
    onset_latency_ms: int,
    router: Any | None = None,
    schema: Mapping[str, Any] | None = None,
    rubric: Mapping[str, Any] | None = None,
) -> SemanticGrading:
    """Grade one spoken answer: A.4 through ``structured``, then the rubric.

    ``router``/``schema``/``rubric`` are the injection points of the suite and of a
    worker that wants a budget-guarded router; production passes none of them.
    """
    text = _require_transcript(transcript)
    onset_ms = _require_onset(onset_latency_ms)
    fillers = count_fillers(text)
    contract = dict(schema) if schema is not None else load_schema()
    client = router if router is not None else default_router()
    llm = _llm()
    messages = build_messages(
        prompt_cue=prompt_cue,
        target_sentence=target_sentence,
        transcript=text,
        onset_latency_ms=onset_ms,
        fillers=fillers,
    )

    try:
        answer = await client.structured(
            SEMANTIC_PROFILE, messages, contract, schema_name=SCHEMA_NAME
        )
    except llm.SchemaValidationError as error:
        raise SemanticAnswerError(
            f"model answer rejected by the {SCHEMA_NAME} schema: {error}"
        ) from error
    except llm.LLMError as error:
        # Provider, configuration or any other router failure: a retry may work,
        # but this request has no rating, so the caller answers 502 and logs nothing.
        raise SemanticUnavailable(f"{SEMANTIC_PROFILE} could not answer: {error}") from error

    payload = answer.data if hasattr(answer, "data") else answer
    result = validate_result(payload, schema=contract)
    facts = AnswerFacts(
        target_structure_present=bool(result["target_structure_present"]),
        meaning_ok=bool(result["meaning_ok"]),
        fillers=fillers,
        speech_onset_s=onset_seconds(onset_ms),
    )
    decision = _with_deviations(evaluate_fallback(facts, rubric=rubric), result)
    attempts = int(getattr(answer, "attempts", 1) or 1)
    logger.info(
        "review graded: rating=%s matched=%s onset=%.3fs fillers=%s attempts=%s",
        decision.rating,
        decision.key,
        facts.speech_onset_s,
        facts.fillers,
        attempts,
    )
    return SemanticGrading(result=result, decision=decision, attempts=attempts)


def clear_caches() -> None:
    """Drop the cached schema, rubric and router (tests that edit the config)."""
    for loader in (load_schema, load_rubric, _llm):
        loader.cache_clear()


__all__ = [
    "DEVIATION_PT",
    "FALLBACK_TABLE",
    "KEY_LABEL_PT",
    "LOCAL_ROUTER_PATH",
    "MAX_REASON_DEVIATIONS",
    "PROMPT_NAME",
    "RATING_BY_KEY",
    "REVIEW_MODE",
    "RUBRIC_PATH",
    "SCHEMA_NAME",
    "SCHEMA_PATH",
    "SEMANTIC_PROFILE",
    "AnswerFacts",
    "RatingDecision",
    "SemanticAnswerError",
    "SemanticError",
    "SemanticGrading",
    "SemanticInputError",
    "SemanticRubricError",
    "SemanticUnavailable",
    "build_messages",
    "clear_caches",
    "count_fillers",
    "default_router",
    "deviation_note",
    "evaluate_fallback",
    "grade_answer",
    "load_rubric",
    "load_schema",
    "onset_seconds",
    "rating_for_key",
    "validate_result",
]
