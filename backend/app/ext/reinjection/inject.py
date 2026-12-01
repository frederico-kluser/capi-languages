"""Tail-only injection of ``[HIDDEN_TARGETS]`` (ROADMAP §3.4, §7 T4.5, Appendix A.2).

The canonical context has two halves (:mod:`app.ext.tutor.prompting`):

* the **prefix** — ``content/prompts/tutor_core.txt`` and nothing else.  It is the
  KV-cache key of every call (K2 §5, ADR-013): one byte more and the provider stops
  discounting the re-sent prompt;
* the **tail** — ``content/prompts/tutor_tail.txt``, rebuilt every turn, always the
  last message, and the only place where the session data lives (§3.4 step 3).

The hidden targets of the reinjection therefore travel **only in the tail**, inside
the ``[HIDDEN_TARGETS]`` block of Appendix A.2.  This module is the seam that makes
that a checked invariant instead of a promise:

* :func:`hidden_targets` converts a :class:`~app.ext.reinjection.selector.SessionPlan`
  into the ``HiddenTarget`` value objects the renderer consumes;
* :func:`assert_prefix_unchanged` refuses a context whose prefix hash moved;
* :func:`assert_targets_only_in_tail` refuses a context that leaks a target (or the
  block header) into the prefix, or drops one from the tail;
* :func:`build_with_targets` assembles the context twice — without and with the
  targets — and returns the injected one only after both checks passed.

Nothing here calls a provider: it is string assembly plus the canonical engine.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from app.ext.reinjection.selector import SessionPlan, Target

#: Header of the canonical block (``content/prompts/tutor_tail.txt``, A.2).
MARKER = "[HIDDEN_TARGETS]"

#: Empty rendering of the block (the engine writes it when there is no target).
EMPTY = "- none"


class InjectionError(RuntimeError):
    """A hidden target reached the prefix, or a promised target is missing."""


def _prompting() -> Any:
    """Return :mod:`app.ext.tutor.prompting`, imported lazily (needs ``llm_router``)."""
    try:
        from app.ext.tutor import prompting
    except ImportError as error:  # pragma: no cover - depends on the checkout
        raise InjectionError(
            "app.ext.tutor.prompting is unavailable (it needs the llm_router package); "
            "install it with `pip install -e packages/llm_router`"
        ) from error
    return prompting


def hidden_targets(targets: Sequence[Target] | SessionPlan) -> tuple[Any, ...]:
    """Convert targets into the ``HiddenTarget`` objects of the canonical engine."""
    prompting = _prompting()
    plan_targets = targets.targets if isinstance(targets, SessionPlan) else tuple(targets)
    return tuple(
        prompting.HiddenTarget(
            text=target.text, taxonomy=target.taxonomy, pattern_key=target.pattern_key
        )
        for target in plan_targets
    )


def wire_targets(plan: SessionPlan | Sequence[Target]) -> list[dict[str, str]]:
    """The ``(target_sentence, taxonomy, pattern_key)`` payload of the context API.

    Shape of ``app.ext.api.internal.HiddenTarget`` (§3.7 ``GET /internal/.../context``);
    kept as plain dicts so this package never imports the HTTP layer.
    """
    plan_targets = plan.targets if isinstance(plan, SessionPlan) else tuple(plan)
    return [
        {
            "target_sentence": target.text,
            "taxonomy": target.taxonomy,
            "pattern_key": target.pattern_key,
        }
        for target in plan_targets
    ]


def assert_prefix_unchanged(baseline_sha256: str, context: Any) -> None:
    """Refuse a context whose ``prefix_sha256`` differs from the baseline.

    ``baseline_sha256`` is the hash of the prefix assembled **without** targets
    (``app.ext.tutor.prompting.render_prefix``); it is one value for every session
    and must stay one value for every turn and every learner (§3.4, ADR-013).
    """
    actual = str(getattr(context, "prefix_sha256", ""))
    if not baseline_sha256:
        raise InjectionError("the baseline prefix hash is empty; render the prefix first")
    if actual != baseline_sha256:
        raise InjectionError(
            "the prefix changed when the hidden targets were injected "
            f"({actual[:12]}… != {baseline_sha256[:12]}…): the targets must stay in the tail"
        )


def assert_targets_only_in_tail(
    targets: Sequence[Target] | SessionPlan, *, prefix: str, tail: str
) -> None:
    """Refuse a rendering that puts a target in the prefix, or drops it from the tail.

    The *header* is not forbidden in the prefix: ``tutor_core.txt`` itself names
    ``[HIDDEN_TARGETS]`` in its steering rule, so the invariant is about the target
    sentences and their ``(taxonomy, pattern_key)`` coordinate, never the block name.
    """
    plan_targets = targets.targets if isinstance(targets, SessionPlan) else tuple(targets)
    for target in plan_targets:
        sentence = " ".join(str(target.text).split())
        if sentence and sentence in prefix:
            raise InjectionError(
                f"hidden target {target.target_id} leaked into the prefix: {sentence!r}"
            )
        coordinate = f"{target.taxonomy}/{target.pattern_key}"
        if coordinate in prefix:
            raise InjectionError(
                f"the coordinate of target {target.target_id} leaked into the prefix: "
                f"{coordinate!r}"
            )
        if sentence and sentence not in tail:
            raise InjectionError(
                f"hidden target {target.target_id} is missing from the tail: {sentence!r}"
            )
    if plan_targets and EMPTY in {line.strip() for line in tail.splitlines()}:
        raise InjectionError("the tail lists targets and still renders '- none'")


def assert_prefix_is_canonical(prefix: str) -> None:
    """The prefix must be ``content/prompts/tutor_core.txt`` byte for byte."""
    prompting = _prompting()
    try:
        canonical = prompting.read_prompt_file(prompting.CORE_PROMPT)
    except prompting.PromptError as error:  # pragma: no cover - missing checkout
        raise InjectionError(str(error)) from error
    if prefix != canonical:
        raise InjectionError(
            "the prefix is not content/prompts/tutor_core.txt byte for byte; the KV cache "
            "of every session is keyed on that file (§3.4, K2 §5)"
        )


def build_with_targets(
    targets: Sequence[Target] | SessionPlan,
    *,
    build: Callable[..., Any],
    **kwargs: Any,
) -> Any:
    """Assemble the context with the targets, proving the prefix did not move.

    ``build`` is ``app.ext.tutor.prompting.build_context`` (or the ``/internal``
    variant with the same contract); it is called twice — first without targets to
    obtain the baseline ``prefix_sha256``, then with them.  The injected context is
    returned only after the prefix hash and the tail-only checks passed.
    """
    baseline = build(hidden_targets=(), **kwargs)
    injected = build(hidden_targets=hidden_targets(targets), **kwargs)
    assert_prefix_unchanged(str(getattr(baseline, "prefix_sha256", "")), injected)
    assert_prefix_is_canonical(str(getattr(injected, "prefix", "")))
    assert_targets_only_in_tail(
        targets, prefix=str(getattr(injected, "prefix", "")), tail=str(getattr(injected, "tail", ""))
    )
    return injected


__all__ = [
    "EMPTY",
    "MARKER",
    "InjectionError",
    "assert_prefix_is_canonical",
    "assert_prefix_unchanged",
    "assert_targets_only_in_tail",
    "build_with_targets",
    "hidden_targets",
    "wire_targets",
]
