"""The script call of the daily episode (ROADMAP §7 T7.4).

Primary path: one ``structured()`` call to the profile configured in
``flags.yaml['episode']['script_profile']`` (``voice_fast`` by default — a
background job, not a latency-critical turn), asking for the dialogue JSON of
:data:`app.ext.integrations.episode.contracts.SCRIPT_SCHEMA`.  The answer is then
validated twice (schema, then **grounding**):

* every cited card id must be one of the due cards of the input;
* every due card's target sentence must appear in the dialogue (verbatim,
  case/punctuation-insensitive);
* the pragmatic chunk must appear verbatim;
* every note quote must be a substring of the note it cites, and at least one
  quoted note must be spoken;
* both voices must speak and the dialogue must contain repetition pauses.

A grounded-but-imperfect answer gets one **repair attempt** listing exactly what
is missing.  When the provider fails or the second answer is still not grounded,
the job falls back to a deterministic dialogue built only from the same facts
(cards, notes, chunk) — the morning episode is too useful to lose to a creative
model, and the fallback cannot invent content because it only repeats input
sentences.

Tone and evidence rules of §7.2 are part of the system prompt: the episode
states facts, never praises the learner for nothing and never diagnoses
pronunciation (P3).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import date
from typing import Any

from app.ext.core import config as ext_config
from app.ext.integrations.episode.config import CHARS_PER_SECOND, EpisodeConfig
from app.ext.integrations.episode.contracts import (
    SCRIPT_SCHEMA,
    SOURCE_FALLBACK,
    SOURCE_LLM,
    EpisodeScript,
    GroundingReport,
    NoteReference,
    ScriptContext,
    ScriptOutcome,
    ScriptSegment,
    estimate_seconds,
    normalise_text,
    script_chars,
    script_text,
)
from app.ext.integrations.episode.errors import EpisodeScriptError
from app.ext.integrations.episode.llm import default_router, message
from app.ext.integrations.episode.selection import context_payload

logger = logging.getLogger(__name__)

#: ``schema_name`` sent to the provider (stable across prompt revisions).
SCHEMA_NAME = "daily_episode"

#: Canonical prompt of the script call.  It lives in code because
#: ``content/prompts/`` is generated from the ROADMAP Appendix A and T7.4 owns no
#: Appendix block; the paste-ready canonical text is proposed in
#: ``.work/roadmap/T7.4.md``.  Nothing here is learner content: the input document
#: is the only content the model may use.
SYSTEM_PROMPT = """\
You write the spoken script of a five-minute English practice episode for one
Brazilian learner of English (target accent en-GB, level B2-C1). The episode is
generated every morning from three facts: the spoken cards due today, the
learner's own work notes for the day ("notas do dia", in Portuguese) and one
pragmatic chunk of the week. You return JSON only: {"title", "segments", "notes"}.

HARD RULES
1. Two voices, "A" and "B", in a natural dialogue. A may speak Portuguese when it
   quotes the learner's notes or sets a situation; B answers in natural English.
2. Use the TARGET SENTENCE of every due card verbatim inside the dialogue, as a
   complete line or inside one. Never paraphrase it and never translate it. Cite
   the card id in that segment's "cards" array.
3. Use the PRAGMATIC CHUNK verbatim in one segment and set "chunk": true there.
4. When there are notes, quote at least one of them verbatim in Portuguese and
   add a "notes" entry {"index", "quote"} whose "quote" is that exact text (at
   most 200 characters). Never invent a note or a fact about the learner.
5. Leave "pause_after_ms" of about the configured pause after each sentence the
   learner is supposed to repeat (shadowing); the player and the MP3 insert that
   silence.
6. The spoken text should last about the requested number of seconds. It is a
   morning briefing, not a lesson: no grammar explanations, no score, no praise,
   no mock evaluation, no pronunciation diagnosis.
7. Do not introduce new target sentences, vocabulary lists, statistics or
   personal facts. If a card does not fit a dialogue beat, build a short
   situational turn around its prompt cue and say the target sentence anyway.

TONE: factual, calm, specific. Never praise ("great job", "you are improving"),
never scold, never mention being an AI, never fill silence with platitudes.
Return only the JSON object described by the schema.
"""


def script_bounds(target_seconds: int) -> tuple[int, int]:
    """Minimum and maximum spoken characters for a grounded script."""
    return (
        int(target_seconds * CHARS_PER_SECOND * 0.55),
        int(target_seconds * CHARS_PER_SECOND * 1.35),
    )


def build_messages(
    context: ScriptContext, *, problems: tuple[str, ...] = ()
) -> list[Any]:
    """System prompt plus the facts document; ``problems`` adds a repair turn."""
    user = {
        "task": (
            "Write today's episode script from the facts below. "
            f"It should last about {context.target_seconds} seconds. "
            f"Leave {context.pause_ms} ms of pause after repeated sentences."
        ),
        "facts": context_payload(context),
        "min_script_chars": script_bounds(context.target_seconds)[0],
        "max_script_chars": script_bounds(context.target_seconds)[1],
    }
    messages = [message("system", SYSTEM_PROMPT), message("user", _json(user))]
    if problems:
        messages.append(message("user", repair_instructions(problems, context)))
    return messages


def repair_instructions(problems: tuple[str, ...], context: ScriptContext) -> str:
    """The correction turn of the second attempt (facts, not scolding)."""
    lines = [
        "Your previous JSON was rejected by the grounding check. Fix exactly these",
        "problems and answer with the complete JSON again:",
    ]
    lines.extend(f"- {problem}" for problem in problems)
    if context.cards:
        lines.append("TARGET SENTENCES (use each verbatim):")
        lines.extend(f"- {card.target_sentence}" for card in context.cards)
    if context.chunk is not None:
        lines.append(f"CHUNK (verbatim): {context.chunk.text}")
    if context.notes:
        lines.append("NOTES (quote one verbatim in Portuguese):")
        lines.extend(f"- {note.text}" for note in context.notes)
    return "\n".join(lines)


def validate_grounding(
    script: EpisodeScript,
    context: ScriptContext,
    *,
    check_length: bool = True,
) -> GroundingReport:
    """Prove the script only uses the facts of ``context`` (no invented content)."""
    spoken = normalise_text(script_text(script))
    problems: list[str] = []
    unknown_cards: list[str] = []
    missing_cards: list[str] = []
    invalid_notes: list[int] = []
    missing_notes = False
    missing_chunk = False

    known = set(context.card_ids)
    cited = {card_id for segment in script.segments for card_id in segment.cards}
    unknown = sorted(cited - known)
    if unknown:
        unknown_cards = unknown
        problems.append(f"unknown card ids (not in the input): {', '.join(unknown)}")

    for card in context.cards:
        if normalise_text(card.target_sentence) not in spoken:
            missing_cards.append(card.card_id)
    if missing_cards:
        problems.append(
            f"target sentences missing for {len(missing_cards)} due card(s): "
            + ", ".join(missing_cards)
        )

    if context.chunk is not None:
        if normalise_text(context.chunk.text) not in spoken:
            missing_chunk = True
            problems.append(f"pragmatic chunk missing: {context.chunk.text!r}")
        elif not any(segment.chunk for segment in script.segments):
            problems.append("no segment is marked with \"chunk\": true")

    if context.notes:
        note_by_index = {note.index: note for note in context.notes}
        quoted: list[NoteReference] = []
        for reference in script.notes:
            note = note_by_index.get(reference.index)
            if note is None or normalise_text(reference.quote) not in normalise_text(note.text):
                invalid_notes.append(reference.index)
                continue
            if normalise_text(reference.quote) in spoken:
                quoted.append(reference)
        if invalid_notes:
            problems.append(
                "note quotes not found in the cited notes: "
                + ", ".join(str(index) for index in invalid_notes)
            )
        if not quoted:
            missing_notes = True
            problems.append("no note is quoted verbatim in the dialogue")

    speakers = {segment.speaker for segment in script.segments}
    if speakers != {"A", "B"}:
        problems.append("both voices A and B must speak")

    longest_pause = max((segment.pause_after_ms for segment in script.segments), default=0)
    if longest_pause < min(1_500, context.pause_ms):
        problems.append("no repetition pause (pause_after_ms) in the dialogue")

    chars = script_chars(script)
    if check_length:
        minimum, maximum = script_bounds(context.target_seconds)
        if chars < minimum or chars > maximum:
            problems.append(
                f"spoken text has {chars} characters; expected between {minimum} and {maximum}"
            )
        estimated = estimate_seconds(script)
        if not (context.target_seconds * 0.45 <= estimated <= context.target_seconds * 1.6):
            problems.append(
                f"estimated duration is {estimated:.0f}s; target is {context.target_seconds}s"
            )
    return GroundingReport(
        problems=tuple(problems),
        unknown_cards=tuple(unknown_cards),
        missing_cards=tuple(missing_cards),
        missing_chunk=missing_chunk,
        invalid_notes=tuple(invalid_notes),
        missing_notes=missing_notes,
        estimated_seconds=estimate_seconds(script),
        chars=chars,
    )


def parse_script(data: object) -> EpisodeScript:
    """Validate the provider answer against the Pydantic contract."""
    if not isinstance(data, Mapping):
        raise EpisodeScriptError(f"the script answer is not a JSON object: {type(data).__name__}")
    try:
        return EpisodeScript.model_validate(dict(data))
    except Exception as error:  # noqa: BLE001 - pydantic raises several subclasses
        raise EpisodeScriptError(f"the script answer does not match the contract: {error}") from error


async def generate_script(
    context: ScriptContext,
    *,
    config: EpisodeConfig,
    router: Any | None = None,
) -> ScriptOutcome:
    """Structured LLM script with one repair attempt, then the deterministic one."""
    resolved = router or default_router()
    # Fail before spending money when the canonical profile disappeared (§3.6).
    try:
        ext_config.profile(config.script_profile)
    except ext_config.ConfigError as error:
        logger.warning("episode script profile %r is missing: %s", config.script_profile, error)
        return fallback_outcome(context, config, reason=f"unknown profile: {error}")
    problems: tuple[str, ...] = ()
    attempts = 0
    tokens_in = 0
    tokens_out = 0
    cost_usd = 0.0
    model = ""
    last_problems: tuple[str, ...] = ()
    usages: list[Any] = []
    for _attempt in range(max(1, config.max_attempts)):
        attempts = attempts + 1
        messages = build_messages(context, problems=problems)
        try:
            result = await resolved.structured(
                config.script_profile,
                messages,
                SCRIPT_SCHEMA,
                schema_name=SCHEMA_NAME,
                session_id=f"episode-{context.user_id}-{context.day}",
            )
        except Exception as error:  # noqa: BLE001 - any provider failure degrades to the fallback
            logger.warning("episode script call failed (%s); using the deterministic script", error)
            return fallback_outcome(
                context, config, reason=f"script call failed: {error}", attempts=attempts
            )
        usage = getattr(result, "usage", None)
        if usage is not None:
            usages.append(usage)
            tokens_in += int(getattr(usage, "tokens_in", 0) or 0)
            tokens_out += int(getattr(usage, "tokens_out", 0) or 0)
            cost_usd += float(getattr(usage, "cost_usd", 0.0) or 0.0)
            model = str(getattr(usage, "model", "") or model)
        try:
            script = parse_script(getattr(result, "data", None))
        except EpisodeScriptError as error:
            last_problems = (str(error),)
            problems = last_problems
            logger.warning("episode script attempt %d is not valid: %s", attempts, error)
            continue
        report = validate_grounding(script, context)
        if report.ok:
            return ScriptOutcome(
                script=script,
                source=SOURCE_LLM,
                model=model,
                profile=config.script_profile,
                attempts=attempts,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=round(cost_usd, 9),
                diagnostics=("grounding: ok",),
                usages=tuple(usages),
            )
        last_problems = report.problems
        problems = report.problems
        logger.warning(
            "episode script attempt %d is not grounded: %s", attempts, "; ".join(report.problems)
        )
    return fallback_outcome(
        context,
        config,
        reason="script not grounded: " + "; ".join(last_problems),
        attempts=attempts,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        model=model,
        usages=tuple(usages),
    )


def fallback_outcome(
    context: ScriptContext,
    config: EpisodeConfig,
    *,
    reason: str,
    attempts: int = 0,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
    model: str = "",
    usages: tuple[Any, ...] = (),
) -> ScriptOutcome:
    """The deterministic script plus the honest reason the LLM was not used."""
    script = fallback_script(context, pause_ms=config.pause_ms)
    return ScriptOutcome(
        script=script,
        source=SOURCE_FALLBACK,
        model=model,
        profile=config.script_profile,
        attempts=attempts,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=round(cost_usd, 9),
        fallback_reason=reason,
        diagnostics=(f"fallback: {reason}",),
        usages=usages,
    )


def fallback_script(context: ScriptContext, *, pause_ms: int) -> EpisodeScript:
    """A factual dialogue built only from the input facts (no provider call)."""
    day = _day_from_iso(context.day)
    weekday = day.strftime("%A") if day is not None else "today"
    segments: list[ScriptSegment] = [
        ScriptSegment(
            speaker="A",
            text=(
                f"Good morning. This is your episode for {weekday}, {context.day}. "
                "Listen to each sentence and repeat it during the pause."
            ),
            pause_after_ms=1_500,
        )
    ]
    notes_refs: list[NoteReference] = []
    for note in context.notes[:3]:
        quote = _clip(note.text, 200)
        if not quote:
            continue
        segments.append(
            ScriptSegment(
                speaker="A",
                text=f"Notas do dia: “{_clip(note.text, 300)}”.",
                pause_after_ms=1_000,
            )
        )
        notes_refs.append(NoteReference(index=note.index, quote=quote))
    card_sentences = {card.target_sentence for card in context.cards}
    for position, card in enumerate(context.cards, start=1):
        segments.append(
            ScriptSegment(
                speaker="A",
                text=f"Situation {position}: {card.prompt_cue}",
                pause_after_ms=800,
            )
        )
        segments.append(
            ScriptSegment(
                speaker="B",
                text=card.target_sentence,
                pause_after_ms=pause_ms,
                cards=[card.card_id],
            )
        )
        alternative = (card.register_native or "").strip()
        if alternative and alternative != card.target_sentence:
            segments.append(
                ScriptSegment(
                    speaker="B",
                    text=alternative,
                    pause_after_ms=1_500,
                    cards=[card.card_id],
                )
            )
    chunk = context.chunk
    if chunk is not None:
        if chunk.function_pt:
            segments.append(
                ScriptSegment(
                    speaker="A",
                    text=f"Pragmatic chunk of the week: {chunk.function_pt}.",
                    pause_after_ms=800,
                )
            )
        segments.append(
            ScriptSegment(
                speaker="B",
                text=chunk.text,
                pause_after_ms=pause_ms,
                chunk=True,
            )
        )
        segments.append(
            ScriptSegment(
                speaker="B",
                text=chunk.text,
                pause_after_ms=pause_ms,
                chunk=True,
            )
        )
    if not card_sentences and chunk is not None:
        segments.append(
            ScriptSegment(
                speaker="A",
                text="Nothing is due today. Say the chunk once more and use it in your next meeting.",
                pause_after_ms=pause_ms,
            )
        )
    segments.append(
        ScriptSegment(
            speaker="A",
            text="That is today's episode. Repeat the sentences once more later today.",
            pause_after_ms=1_000,
        )
    )
    title = f"Daily episode — {weekday}, {context.day}"
    return EpisodeScript(title=_clip(title, 120), segments=segments, notes=notes_refs)


def current_script_profile(config: EpisodeConfig) -> str:
    """Profile named by the config (kept as a function for the worker/API)."""
    return config.script_profile


def _json(payload: Mapping[str, Any]) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _clip(text: str, limit: int) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:")
    return cut or cleaned[:limit]


def _day_from_iso(value: str) -> date | None:
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


__all__ = [
    "SCHEMA_NAME",
    "SYSTEM_PROMPT",
    "build_messages",
    "current_script_profile",
    "fallback_outcome",
    "fallback_script",
    "generate_script",
    "parse_script",
    "repair_instructions",
    "script_bounds",
    "validate_grounding",
]
