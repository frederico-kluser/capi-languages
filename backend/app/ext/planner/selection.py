"""Deterministic core of the daily planner (ROADMAP §4.4, §7 T7.1).

The module turns the gathered :class:`~app.ext.planner.contracts.PlanContext` into
a :class:`~app.ext.planner.contracts.PlanDraft`: a list of slots whose minutes come
from :mod:`app.ext.planner.balance` and whose candidates are complete activities
already linked to their evidence (error node, pending activity, due cards, word
bank or the §8 human calendar). No database, no network and no LLM is involved
here, which is why the four rules of the task are unit-testable:

* the Four Strands are always all present, and their minutes add up to the day;
* the word game enters the study block on days with due/new words (§4.5);
* a concrete activity is never picked three days in a row — every slot exposes at
  least one alternate and :func:`pick` walks the history of the last two stored
  plans (``tolerance`` rule of §7 T7.1);
* every candidate carries a Portuguese "why" plus a link to its source.

The LLM of Appendix A.5 only ever chooses among ``PlanSlot.options``; it cannot
create an activity, change a minute or move an item to another strand.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from app.ext.planner.balance import day_budget
from app.ext.planner.contracts import (
    FluencySnapshot,
    HistoryItem,
    PendingActivity,
    PlanContext,
    PlanDraft,
    PlanOption,
    PlanSlot,
    PlanSource,
    Scenario,
    WeakNode,
)
from app.ext.planner.errors import PlanSelectionError

#: Portuguese labels of the PB→EN taxonomy (ROADMAP §4.2), used in titles/why.
TAXONOMY_LABELS: dict[str, str] = {
    "pb_epenthesis": "epêntese de vogal (sky → isky)",
    "pb_palatalization": "palatalização de /t, d/",
    "vowel_collapse": "colapso de vogais (i–ɪ, ɛ–æ, u–ʊ)",
    "stress_timing": "ritmo silábico e acento",
    "pro_drop_syntax": "sujeito ou expletivo omitido",
    "passive_overlap": "passiva com 'se'",
    "collocation_gap": "colocação literal",
    "pragmatic_hedging": "hedging mal calibrado",
}

#: Acoustic taxonomies the shadowing block targets (§4.2 "detectável por acústica").
ACOUSTIC_TAXONOMIES: tuple[str, ...] = (
    "pb_epenthesis",
    "pb_palatalization",
    "vowel_collapse",
    "stress_timing",
)

#: Drill type of each taxonomy, in preference order (§4.3).
DRILLS_BY_TAXONOMY: dict[str, tuple[str, ...]] = {
    "pb_epenthesis": ("minimal_pairs",),
    "pb_palatalization": ("minimal_pairs",),
    "vowel_collapse": ("minimal_pairs",),
    "stress_timing": ("minimal_pairs",),
    "pro_drop_syntax": ("self_repair_drill", "register_rewrite"),
    "passive_overlap": ("self_repair_drill", "register_rewrite"),
    "collocation_gap": ("chunk_drill", "register_rewrite"),
    "pragmatic_hedging": ("register_rewrite", "self_repair_drill"),
}

#: Study-block drill types a pending activity may fill (§4.3).
STUDY_DRILL_TYPES: tuple[str, ...] = (
    "minimal_pairs",
    "self_repair_drill",
    "chunk_drill",
    "register_rewrite",
)

#: Speech act preferred when the recent metrics point at a fluency weakness.
FLUENCY_SPEECH_ACT = "take_hold_turn"

#: Professional themes used when the learner has no mined topics yet.
FALLBACK_TOPICS: tuple[str, ...] = (
    "reunião de sprint",
    "negociação de prazo",
    "revisão de incidente",
    "entrevista técnica",
    "apresentação de resultados",
    "feedback ao time",
)

#: Upper bounds of the persisted strings (``PlanItem`` / ``PlanOption``).
TITLE_LIMIT = 160
WHY_LIMIT = 400

#: Prefix of the stable rotation key of every slot (never a bare type).
_KEY_SEPARATOR = ":"


@dataclass(frozen=True, slots=True)
class HistoryIndex:
    """The last stored plans, indexed for the "2 days in a row" rule."""

    days: tuple[date, ...]
    keys: dict[date, frozenset[str]]
    types: dict[date, frozenset[str]]

    @property
    def recent_days(self) -> tuple[date, ...]:
        """The two most recent days that had a plan (most recent first)."""
        return self.days[:2]

    def repeated_key(self, key: str) -> bool:
        """True when ``key`` appeared on each of the last two planned days."""
        recent = self.recent_days
        return len(recent) == 2 and all(key in self.keys[day] for day in recent)

    def repeated_type(self, activity: str) -> bool:
        """True when the activity *type* appeared on each of the last two days."""
        recent = self.recent_days
        return len(recent) == 2 and all(activity in self.types[day] for day in recent)


class RotationIndex(Protocol):
    """What :func:`pick` needs from a history (``HistoryIndex`` or a stub)."""

    def repeated_key(self, key: str) -> bool: ...

    def repeated_type(self, activity: str) -> bool: ...


def history_index(history: Iterable[HistoryItem]) -> HistoryIndex:
    """Index the previous plan items by day (most recent first)."""
    keys: dict[date, set[str]] = {}
    types: dict[date, set[str]] = {}
    for item in history:
        keys.setdefault(item.day, set()).add(item.key)
        types.setdefault(item.day, set()).add(item.activity)
    days = tuple(sorted(keys, reverse=True))
    return HistoryIndex(
        days=days,
        keys={day: frozenset(items) for day, items in keys.items()},
        types={day: frozenset(items) for day, items in types.items()},
    )


def pick(options: Sequence[PlanOption], index: RotationIndex) -> PlanOption:
    """First candidate that does not repeat an activity 3 days in a row.

    Two passes: the first avoids both the concrete key *and* the activity type
    (so a repeated drill changes type when the taxonomy allows it); the second
    only avoids the concrete key (e.g. two different acoustic nodes still use
    ``minimal_pairs``). When every candidate repeats, the preference order wins —
    the protocol blocks cannot be skipped, only their content rotated.
    """
    if not options:
        raise PlanSelectionError("a plan slot was built without any candidate")
    for option in options:
        if not index.repeated_key(option.key) and not index.repeated_type(option.activity):
            return option
    for option in options:
        if not index.repeated_key(option.key):
            return option
    return options[0]


# --------------------------------------------------------------------------- #
# Small builders of titles/why/sources
# --------------------------------------------------------------------------- #
def _clip(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _pct(mastery: float) -> int:
    return int(round(100 * max(0.0, min(1.0, mastery))))


def taxonomy_label(node: WeakNode) -> str:
    """Short Portuguese label of a node's taxonomy."""
    return TAXONOMY_LABELS.get(node.taxonomy, node.taxonomy)


def _node_focus(node: WeakNode) -> str:
    """What the node is about, preferring its own (long) description."""
    description = " ".join(str(node.description or "").split())
    if 3 <= len(description) <= 80:
        return description
    return taxonomy_label(node)


def _node_source(node: WeakNode) -> PlanSource:
    return PlanSource(
        kind="error_node",
        ref=node.error_node_id,
        label_pt=f"{taxonomy_label(node)} · {node.pattern_key}",
    )


def _protocol_source(block: str, label_pt: str) -> PlanSource:
    return PlanSource(
        kind="protocol",
        ref=f"content/protocols/daily_plan.yaml#{block}",
        label_pt=label_pt,
    )


def _weak(ctx: PlanContext, taxonomies: Sequence[str] | None = None) -> list[WeakNode]:
    """Nodes below the mastered threshold, weakest first."""
    nodes = [
        node
        for node in ctx.weak_nodes
        if node.ewma_mastery < ctx.mastered_threshold
        and (taxonomies is None or node.taxonomy in taxonomies)
    ]
    return sorted(nodes, key=lambda node: (node.ewma_mastery, -node.recurrence_count))


def _topic_pool(ctx: PlanContext) -> list[str]:
    """Ordered topic candidates: mined vocabulary first, then the catalog."""
    pool: list[str] = []
    for topic in ctx.recent_topics:
        _append_unique(pool, topic)
    for scenario in ctx.scenarios:
        _append_unique(pool, scenario.act_label_pt)
    for scenario in ctx.scenarios:
        _append_unique(pool, scenario.title)
    for topic in FALLBACK_TOPICS:
        _append_unique(pool, topic)
    return pool


def _append_unique(pool: list[str], value: str) -> None:
    clean = " ".join(str(value or "").split())
    if clean and clean not in pool:
        pool.append(clean)


def _pick_topic(
    ctx: PlanContext, index: HistoryIndex, *, used: set[str], key_prefix: str
) -> str:
    """Next topic that is neither used today nor repeated on the last two days."""
    pool = _topic_pool(ctx)
    for topic in pool:
        if topic in used:
            continue
        if not index.repeated_key(f"{key_prefix}{_KEY_SEPARATOR}{topic}"):
            return topic
    for topic in pool:
        if topic not in used:
            return topic
    return pool[0]


# --------------------------------------------------------------------------- #
# Slots
# --------------------------------------------------------------------------- #
def _fixed_option(activity: PendingActivity) -> PlanOption:
    """Candidate that reuses a persisted pending activity (keeps its id)."""
    return PlanOption(
        option_id=f"activity:{activity.activity_id}",
        key=f"{activity.type}{_KEY_SEPARATOR}{activity.activity_id}",
        activity=activity.type,  # type: ignore[arg-type]  # validated by the caller
        title=_clip(activity.title, TITLE_LIMIT),
        why_pt=_clip(activity.why_pt, WHY_LIMIT),
        source=PlanSource(
            kind="activity", ref=activity.activity_id, label_pt="atividade pendente"
        ),
        error_node_id=activity.error_node_id,
        activity_id=activity.activity_id,
        topic=None,
        mode="in_app",
    )


def _input_slots(
    ctx: PlanContext, minutes: int, index: HistoryIndex, used_topics: set[str]
) -> list[PlanSlot]:
    """Input block: mining of near-comprehensible sentences (§4.4 input_mining).

    The spoken review queue lives in the same block per the protocol
    (``in_app_pt``: "asbplayer → mining + fila de revisão falada"); when cards are
    due the *why* names them and the queue itself stays a ``GET /reviews/due``
    block of the "Hoje" screen, not a second activity type.
    """
    topic = _pick_topic(ctx, index, used=used_topics, key_prefix="mining")
    used_topics.add(topic)
    options: list[PlanOption] = []
    for activity in ctx.pending("mining"):
        options.append(_fixed_option(activity))
    review = (
        f" Os {ctx.due_cards} cards vencidos entram na fila de revisão falada."
        if ctx.due_cards
        else ""
    )
    title = f"Mineração de 5–8 frases quase entendidas: {topic}"
    if ctx.due_cards:
        title += f" + revisão de {ctx.due_cards} cards"
    options.append(
        PlanOption(
            option_id="mining:protocol",
            key=f"mining{_KEY_SEPARATOR}{topic}",
            activity="mining",
            title=_clip(title, TITLE_LIMIT),
            why_pt=_clip(
                f"Bloco de entrada de {minutes} min: 5–8 frases que você quase entendeu "
                f"(faixa de 95–98% de palavras conhecidas), no tema {topic}.{review}",
                WHY_LIMIT,
            ),
            source=_protocol_source("input_mining", "protocolo diário · input"),
            topic=topic,
        )
    )
    return [
        PlanSlot(
            slot_id="input-mining",
            strand="input",
            minutes=minutes,
            options=tuple(options),
        )
    ]


def _shadow_options(ctx: PlanContext, *, minimum: int) -> list[PlanOption]:
    """Shadowing candidates: pending activity, then acoustic nodes, then protocol."""
    options: list[PlanOption] = []
    for activity in ctx.pending("shadowing"):
        options.append(_fixed_option(activity))
    for node in _weak(ctx, ACOUSTIC_TAXONOMIES):
        options.append(
            PlanOption(
                option_id=f"shadowing:{node.pattern_key}",
                key=f"shadowing{_KEY_SEPARATOR}{node.pattern_key}",
                activity="shadowing",
                title=_clip(f"Shadowing 60–90 s: {taxonomy_label(node)}", TITLE_LIMIT),
                why_pt=_clip(
                    f"Seu nó mais fraco é {_node_focus(node)} (domínio de "
                    f"{_pct(node.ewma_mastery)}%, {node.recurrence_count} recorrências). "
                    "Shadowing ataca a prosódia no mesmo trecho, com 5–8 repetições, "
                    "e grava a última tentativa.",
                    WHY_LIMIT,
                ),
                source=_node_source(node),
                error_node_id=node.error_node_id,
                topic=taxonomy_label(node),
            )
        )
    options.append(
        PlanOption(
            option_id="shadowing:protocol",
            key=f"shadowing{_KEY_SEPARATOR}protocol",
            activity="shadowing",
            title="Shadowing 60–90 s: trecho autêntico do seu domínio",
            why_pt=_clip(
                f"Protocolo do pilar de estudo: {minimum} min de shadowing com 60–90 s e "
                "5–8 repetições; ainda não há nó acústico abaixo do limiar para dirigir o drill.",
                WHY_LIMIT,
            ),
            source=_protocol_source("phonetics_prosody_vocab", "protocolo diário · shadowing"),
            topic="trecho autêntico",
        )
    )
    return options


def _drill_options(ctx: PlanContext, *, fluency_gap: bool) -> list[PlanOption]:
    """Study drill candidates, concrete error first and fluency heuristic last."""
    options: list[PlanOption] = []
    for activity in ctx.pending(*STUDY_DRILL_TYPES):
        options.append(_fixed_option(activity))
    for node in _weak(ctx, tuple(DRILLS_BY_TAXONOMY)):
        for drill in DRILLS_BY_TAXONOMY[node.taxonomy]:
            options.append(_drill_option(node, drill))
    if fluency_gap:
        snapshot = ctx.fluency
        options.append(
            PlanOption(
                option_id="chunk_drill:fluency",
                key=f"chunk_drill{_KEY_SEPARATOR}fluency",
                activity="chunk_drill",
                title="Chunks formulaicos para ganhar velocidade",
                why_pt=_clip(
                    "Suas métricas recentes mostram fluência lenta "
                    f"({_metric(snapshot.wpm, 'wpm')}, "
                    f"{_metric(snapshot.fillers_per_100w, 'muletas/100 palavras')}). "
                    "5 min de chunks formulaicos falados atacam o custo de montar a frase.",
                    WHY_LIMIT,
                ),
                source=_protocol_source(
                    "phonetics_prosody_vocab", "protocolo diário · chunks fluência"
                ),
                topic="chunks formulaicos",
            )
        )
    options.append(
        PlanOption(
            option_id="minimal_pairs:protocol",
            key=f"minimal_pairs{_KEY_SEPARATOR}protocol",
            activity="minimal_pairs",
            title="Pares mínimos HVPT: contrastes PB→EN",
            why_pt=_clip(
                "Nenhum nó específico abaixo do limiar ainda: 5 min de pares mínimos com "
                "≥4 vozes no contraste do português (i–ɪ, ɛ–æ, u–ʊ) treinam a percepção.",
                WHY_LIMIT,
            ),
            source=_protocol_source(
                "phonetics_prosody_vocab", "protocolo diário · pares mínimos"
            ),
            topic="contrastes PB→EN",
        )
    )
    return options


def _drill_option(node: WeakNode, drill: str) -> PlanOption:
    titles = {
        "minimal_pairs": f"Pares mínimos HVPT: {taxonomy_label(node)}",
        "self_repair_drill": f"Autorreparo oral: {_node_focus(node)}",
        "chunk_drill": f"Chunks formulaicos: {taxonomy_label(node)}",
        "register_rewrite": f"Reescrever em 3 registros: {taxonomy_label(node)}",
    }
    whys = {
        "minimal_pairs": (
            f"Seu nó {_node_focus(node)} está em {_pct(node.ewma_mastery)}% de domínio "
            f"({node.recurrence_count} recorrências); pares mínimos com ≥4 vozes treinam o "
            "contraste antes da produção."
        ),
        "self_repair_drill": (
            f"O padrão {_node_focus(node)} apareceu {node.recurrence_count}× e está em "
            f"{_pct(node.ewma_mastery)}% de domínio; o autorreparo oral corrige sem recast."
        ),
        "chunk_drill": (
            f"Seu nó {_node_focus(node)} é de colocação ({_pct(node.ewma_mastery)}% de "
            "domínio); chunks formulaicos falados fixam o bloco inteiro."
        ),
        "register_rewrite": (
            f"O nó {_node_focus(node)} pede reformulação: a mesma ideia em casual, nativo e "
            f"formal, com {_pct(node.ewma_mastery)}% de domínio."
        ),
    }
    return PlanOption(
        option_id=f"{drill}:{node.pattern_key}",
        key=f"{drill}{_KEY_SEPARATOR}{node.pattern_key}",
        activity=drill,  # type: ignore[arg-type]  # values come from DRILLS_BY_TAXONOMY
        title=_clip(titles[drill], TITLE_LIMIT),
        why_pt=_clip(whys[drill], WHY_LIMIT),
        source=_node_source(node),
        error_node_id=node.error_node_id,
        topic=node.pattern_key,
    )


def _study_slots(
    ctx: PlanContext, minutes: int, index: HistoryIndex, used_topics: set[str]
) -> list[PlanSlot]:
    """Study block: shadowing 10 min + a 5-min drill, or the word game."""
    words_due = ctx.due_words + ctx.new_words
    needs_word_game = words_due > 0
    slots: list[PlanSlot] = []
    word_minutes = min(5, minutes) if needs_word_game else 0
    shadow_minutes = minutes - word_minutes if needs_word_game else min(10, minutes)
    if shadow_minutes > 0:
        options = _shadow_options(ctx, minimum=shadow_minutes)
        chosen = pick(options, index)
        ordered = (chosen,) + tuple(option for option in options if option is not chosen)
        used_topics.add(chosen.topic or "")
        slots.append(
            PlanSlot(
                slot_id="study-shadowing",
                strand="study",
                minutes=shadow_minutes,
                options=ordered,
            )
        )
    drill_minutes = minutes - shadow_minutes - word_minutes
    if drill_minutes > 0:
        options = _drill_options(ctx, fluency_gap=ctx.fluency_gap())
        chosen = pick(options, index)
        ordered = (chosen,) + tuple(option for option in options if option is not chosen)
        used_topics.add(chosen.topic or "")
        slots.append(
            PlanSlot(
                slot_id="study-drill",
                strand="study",
                minutes=drill_minutes,
                options=ordered,
            )
        )
    if word_minutes > 0:
        slots.append(
            PlanSlot(
                slot_id="study-word-game",
                strand="study",
                minutes=word_minutes,
                options=tuple(_word_game_options(ctx)),
            )
        )
    return slots


def _word_game_options(ctx: PlanContext) -> list[PlanOption]:
    """The mandatory word-game candidate of a day with due/new words (§4.5)."""
    options: list[PlanOption] = []
    for activity in ctx.pending("word_game"):
        options.append(_fixed_option(activity))
    options.append(
        PlanOption(
            option_id="word_game:due",
            key=f"word_game{_KEY_SEPARATOR}{ctx.due_words}-{ctx.new_words}",
            activity="word_game",
            title=_clip(
                f"Minigame de palavras: {ctx.due_words} vencidas · {ctx.new_words} novas",
                TITLE_LIMIT,
            ),
            why_pt=_clip(
                f"Há {ctx.due_words} palavras vencidas e {ctx.new_words} novas no banco; "
                "5 min de escuta→tradução fixam o reconhecimento antes dos cards falados.",
                WHY_LIMIT,
            ),
            source=PlanSource(
                kind="word_game",
                ref="GET /api/ext/word-game/next",
                label_pt=f"{ctx.due_words} vencidas · {ctx.new_words} novas",
            ),
            topic="banco de palavras",
        )
    )
    return options


def _fluency_options(ctx: PlanContext, index: HistoryIndex, used_topics: set[str]) -> list[PlanOption]:
    """4/3/2 candidates: pending activity first, then interleaved topics."""
    options: list[PlanOption] = []
    for activity in ctx.pending("four_three_two"):
        options.append(_fixed_option(activity))
    snapshot = ctx.fluency
    gap = ctx.fluency_gap()
    topics = _topic_pool(ctx)
    avoided = {topic.lower() for topic in ctx.recent_432_topics if topic}
    candidates = [topic for topic in topics if topic not in used_topics]
    # Interleave: a topic already used in a recent 4/3/2 round goes last.
    candidates = [topic for topic in candidates if topic.lower() not in avoided] + [
        topic for topic in candidates if topic.lower() in avoided
    ]
    picked = candidates[:3]
    if not picked:  # pragma: no cover - the fallback pool is never empty
        picked = [FALLBACK_TOPICS[ctx.day.toordinal() % len(FALLBACK_TOPICS)]]
    last_round = ""
    if ctx.recent_432_topics:
        last_round = (
            f" A rodada anterior foi sobre {ctx.recent_432_topics[0]}; hoje o tema muda."
        )
    for position, topic in enumerate(picked):
        if gap:
            why = (
                "Sua fala recente ficou em "
                f"{_metric(snapshot.wpm, 'wpm')} com "
                f"{_metric(snapshot.fillers_per_100w, 'muletas/100 palavras')}. "
                f"4 → 3 → 2 sobre {topic} força a automatizar o mesmo conteúdo, "
                "com tópicos intercalados entre as entregas."
                f"{last_round}"
            )
        else:
            why = (
                f"Fluência: 4 → 3 → 2 sobre {topic}, com 3–5 chunks anotados entre as "
                f"entregas e no máximo 2–3 correções por prompt.{last_round}"
            )
        options.append(
            PlanOption(
                option_id=f"four_three_two:{position}",
                key=f"four_three_two{_KEY_SEPARATOR}{topic}",
                activity="four_three_two",
                title=_clip(f"4/3/2: {topic}", TITLE_LIMIT),
                why_pt=_clip(why, WHY_LIMIT),
                source=_protocol_source("fluency", f"protocolo diário · {topic}"),
                topic=topic,
            )
        )
    used_topics.update(picked)
    chosen = pick(options, index)
    return [chosen] + [option for option in options if option is not chosen]


def _fluency_slots(
    ctx: PlanContext, minutes: int, index: HistoryIndex, used_topics: set[str]
) -> list[PlanSlot]:
    """Fluency block: one 4/3/2 slot with interleaved topic candidates."""
    options = tuple(_fluency_options(ctx, index, used_topics))
    return [
        PlanSlot(
            slot_id="fluency-432",
            strand="fluency",
            minutes=minutes,
            options=options,
        )
    ]


def _scenario_options(ctx: PlanContext, index: HistoryIndex) -> list[PlanOption]:
    """Role-play candidates ordered by the weakest pragmatic evidence."""
    options: list[PlanOption] = []
    for activity in ctx.pending("pragmatics_roleplay"):
        options.append(_fixed_option(activity))
    scenarios = list(ctx.scenarios)
    if not scenarios:
        return options + [_protocol_roleplay_option()]
    weak_pragmatic = [node for node in _weak(ctx) if node.taxonomy == "pragmatic_hedging"]
    preferred_act = ""
    if weak_pragmatic:
        preferred_act = "calibrated_hedging"
    elif ctx.fluency_gap():
        preferred_act = FLUENCY_SPEECH_ACT
    ordered = _rotated_scenarios(scenarios, ctx.day)
    if preferred_act:
        preferred = [item for item in ordered if item.speech_act == preferred_act]
        ordered = preferred + [item for item in ordered if item.speech_act != preferred_act]
    for scenario in ordered:
        options.append(_scenario_option(scenario, weak_pragmatic[0] if weak_pragmatic else None))
    chosen = pick(options, index)
    return [chosen] + [option for option in options if option is not chosen]


def _rotated_scenarios(scenarios: Sequence[Scenario], day: date) -> list[Scenario]:
    """Stable rotation so the same scenario is not always the first option."""
    ordered = sorted(scenarios, key=lambda item: item.scenario_id)
    offset = day.toordinal() % len(ordered)
    return ordered[offset:] + ordered[:offset]


def _scenario_option(
    scenario: Scenario, weak: WeakNode | None
) -> PlanOption:
    suffix = ""
    if weak is not None:
        suffix = (
            f" O nó {_node_focus(weak)} está em {_pct(weak.ewma_mastery)}% de domínio, "
            "então o ato-alvo é o mesmo da sessão."
        )
    return PlanOption(
        option_id=f"pragmatics_roleplay:{scenario.scenario_id}",
        key=f"pragmatics_roleplay{_KEY_SEPARATOR}{scenario.scenario_id}",
        activity="pragmatics_roleplay",
        title=_clip(f"Role-play adversarial: {scenario.title}", TITLE_LIMIT),
        why_pt=_clip(
            f"Produção com fricção: {scenario.act_label_pt}. A persona "
            f"{scenario.persona.replace('_', ' ')} empurra de volta e você faz "
            f"autorreparo.{suffix}",
            WHY_LIMIT,
        ),
        source=PlanSource(
            kind="protocol",
            ref=f"content/scenarios/pragmatics.yaml#{scenario.scenario_id}",
            label_pt=f"cenário · {scenario.act_label_pt}",
        ),
        error_node_id=weak.error_node_id if weak is not None else None,
        topic=scenario.scenario_id,
    )


def _protocol_roleplay_option() -> PlanOption:
    return PlanOption(
        option_id="pragmatics_roleplay:protocol",
        key="pragmatics_roleplay:protocol",
        activity="pragmatics_roleplay",
        title="Role-play adversarial: ato de fala-alvo do dia",
        why_pt=_clip(
            "Produção com fricção: um ato de fala-alvo por sessão (recusar prazo, discordar, "
            "negociar escopo) contra uma persona que empurra de volta, sem elogio.",
            WHY_LIMIT,
        ),
        source=_protocol_source("production_friction", "protocolo diário · role-play"),
        topic="ato de fala-alvo",
    )


def _human_option(ctx: PlanContext) -> PlanOption:
    focus = (ctx.human_focus_pt or "").strip()
    lowered = focus.lower()
    if "episoden" in lowered:
        title = "Fricção humana: Episoden — 2–3 chamadas de 7 min"
        key = "human_calendar:episoden"
    elif "toastmasters" in lowered or "tutor" in lowered or "italki" in lowered:
        title = "Fricção humana: Toastmasters ou tutor certificado"
        key = "human_calendar:toastmasters"
    else:
        title = "Fricção humana da semana"
        key = "human_calendar:week"
    why = (
        "Hoje é dia de fricção humana (§8, H3/H4): "
        f"{focus or 'Episoden, Toastmasters ou tutor certificado'}. "
        "A IA é aquecimento, não substituto."
    )
    return PlanOption(
        option_id="output:human",
        key=key,
        activity="pragmatics_roleplay",
        title=_clip(title, TITLE_LIMIT),
        why_pt=_clip(why, WHY_LIMIT),
        source=PlanSource(
            kind="human_calendar",
            ref="content/protocols/daily_plan.yaml#weekly_pattern",
            label_pt="calendário de fricção humana (§8)",
        ),
        topic="fricção humana",
        mode="human",
    )


def _output_slots(ctx: PlanContext, minutes: int, index: HistoryIndex) -> list[PlanSlot]:
    """Output block: human friction on §8 days, adversarial role-play otherwise."""
    options: tuple[PlanOption, ...]
    if ctx.human_day:
        chosen = _human_option(ctx)
        options = (chosen,)
        for activity in ctx.pending("pragmatics_roleplay"):
            options = options + (_fixed_option(activity),)
    else:
        options = tuple(_scenario_options(ctx, index))
        chosen = options[0]
        options = (chosen,) + tuple(option for option in options[1:] if option is not chosen)
    return [
        PlanSlot(
            slot_id="output-friction",
            strand="output",
            minutes=minutes,
            options=options,
        )
    ]


def _metric(value: float | None, unit: str) -> str:
    if value is None:
        return f"sem medição de {unit}"
    if unit == "wpm":
        return f"{value:.0f} wpm"
    return f"{value:.1f} {unit}"


# --------------------------------------------------------------------------- #
# Draft
# --------------------------------------------------------------------------- #
def build_draft(ctx: PlanContext) -> PlanDraft:
    """Assemble the budgeted day from the context (deterministic, no LLM)."""
    budget = day_budget(
        ctx.minutes,
        ctx.shares,
        week_minutes=ctx.week_minutes,
        tolerance_pp=ctx.tolerance_pp,
    )
    index = history_index(ctx.history)
    used_topics: set[str] = set()
    slots: list[PlanSlot] = []
    slots.extend(_input_slots(ctx, budget["input"], index, used_topics))
    slots.extend(_study_slots(ctx, budget["study"], index, used_topics))
    slots.extend(_fluency_slots(ctx, budget["fluency"], index, used_topics))
    slots.extend(_output_slots(ctx, budget["output"], index))
    planned = sum(slot.minutes for slot in slots)
    if planned != ctx.minutes:  # pragma: no cover - defensive against a slot bug
        raise PlanSelectionError(
            f"the draft allocates {planned} minutes instead of the day budget {ctx.minutes}"
        )
    for strand in budget:
        allocated = sum(slot.minutes for slot in slots if slot.strand == strand)
        if allocated != budget[strand]:  # pragma: no cover - defensive
            raise PlanSelectionError(
                f"strand {strand!r} has {allocated} planned minutes, budget says "
                f"{budget[strand]}"
            )
    return PlanDraft(
        day=ctx.day,
        minutes=ctx.minutes,
        tolerance_pp=ctx.tolerance_pp,
        budget=budget,
        slots=tuple(slots),
        human_day=ctx.human_day,
    )


def fluency_snapshot(ctx: PlanContext) -> FluencySnapshot:
    """The recent fluency metrics of the context (persisted in the plan inputs)."""
    return ctx.fluency


__all__ = [
    "ACOUSTIC_TAXONOMIES",
    "DRILLS_BY_TAXONOMY",
    "FALLBACK_TOPICS",
    "FLUENCY_SPEECH_ACT",
    "HistoryIndex",
    "STUDY_DRILL_TYPES",
    "TAXONOMY_LABELS",
    "build_draft",
    "fluency_snapshot",
    "history_index",
    "pick",
    "taxonomy_label",
]
