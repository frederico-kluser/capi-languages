"""Composition of the human-tutor dossier document (ROADMAP §7 T7.5).

The builder is **pure**: it turns the evidence collected by
:mod:`app.ext.integrations.dossier.evidence` into the typed document of
:mod:`app.ext.integrations.dossier.schemas` plus the Portuguese Markdown/text
renderings.  Two rules shape every field:

* **no invented findings.**  The fossil errors, the quotes, the clips, the
  pronunciation deviations and the numbers are copied from the evidence; the
  remaining sections (practice suggestions, scripts, tutor questions) are
  *derived* from it and each one names the pattern/node/card it comes from;
* **useful to a human tutor.**  The document is short, in Portuguese and ordered by
  what the tutor must know: what is fossilised, what to listen for, what the week
  measured, what to drill next, which script to run and which three questions to
  ask.

The output is deterministic for a fixed evidence snapshot, which is what makes the
period cache idempotent: no ``now()``, no randomness, no dictionary ordering.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.ext.integrations.dossier.config import DossierConfig
from app.ext.integrations.dossier.evidence import DossierEvidence
from app.ext.integrations.dossier.schemas import (
    DossierOut,
    EpisodenTopicOut,
    PeriodOut,
    PracticeSuggestionOut,
    PrivacyOut,
    ScriptsOut,
    ToastmastersScriptOut,
)

#: Activity used when the canonical taxonomy map has no activity for a pattern.
DEFAULT_ACTIVITY = "chunk_drill"

#: Minutes of a single practice suggestion (the drill protocol is 5–10 min).
SUGGESTION_MINUTES = 5

#: Duration of the Toastmasters Pathways speech (5–7 min, §7 T7.5).
TOASTMASTERS_DURATION = [5, 7]

#: Duration of one Episoden round (7 min, §7 T7.5).
EPISODEN_MINUTES = 7

#: How many Episoden topics the dossier proposes.
EPISODEN_TOPICS = 5

#: What the export includes/never includes (the privacy review of T7.5).
PRIVACY_INCLUDED: tuple[str, ...] = (
    "os padrões de erro recorrentes, com recorrência e datas de primeira/última observação",
    "citações literais curtas da fala do aluno (máximo de 400 caracteres por citação)",
    "referências de sessão e turno de cada citação",
    "as métricas de fluência medidas na semana",
    "a evidência acústica efetivamente medida (notas e desvios por palavra)",
    "os alvos pragmáticos ligados a evidência",
)

PRIVACY_EXCLUDED: tuple[str, ...] = (
    "a transcrição completa das sessões",
    "o áudio integral das sessões (só trechos curtos, quando existem)",
    "a fala do tutor ou de qualquer outro participante",
    "nomes, apelidos ou dados de contato de terceiros",
    "dados de pagamento, conta ou autenticação",
)


def _first_activity(evidence: DossierEvidence, taxonomy: str) -> str:
    spec = evidence.taxonomy.get(taxonomy)
    if isinstance(spec, Mapping):
        activities = spec.get("activities")
        if isinstance(activities, (list, tuple)) and activities:
            return str(activities[0])
    return DEFAULT_ACTIVITY


def _strand(evidence: DossierEvidence, activity_type: str) -> str:
    spec = evidence.activities.get(activity_type)
    if isinstance(spec, Mapping) and spec.get("strand"):
        return str(spec["strand"])
    return "study"


def _suggestion(
    evidence: DossierEvidence,
    *,
    title_pt: str,
    why_pt: str,
    activity_type: str,
    error_node_id: str | None = None,
    pattern_key: str | None = None,
    evidence_refs: list[Any] | None = None,
) -> PracticeSuggestionOut:
    return PracticeSuggestionOut(
        title_pt=title_pt,
        why_pt=why_pt,
        activity_type=activity_type,
        strand=_strand(evidence, activity_type),
        minutes=SUGGESTION_MINUTES,
        error_node_id=error_node_id,
        pattern_key=pattern_key,
        evidence=evidence_refs or [],
    )


def build_suggestions(
    evidence: DossierEvidence, config: DossierConfig
) -> list[PracticeSuggestionOut]:
    """3–5 concrete drills derived from the patterns, the CAPT and the pragmatic note."""
    suggestions: list[PracticeSuggestionOut] = []
    for fossil in evidence.fossils:
        activity = _first_activity(evidence, fossil.taxonomy)
        why = (
            f"Padrão {fossil.pattern_key} aparece {fossil.recurrence_count}× "
            f"ao longo de {fossil.persistence_days} dia(s)"
        )
        if fossil.example_right:
            why = f"{why}; alvo: “{fossil.example_right}”"
        suggestions.append(
            _suggestion(
                evidence,
                title_pt=f"Treino dirigido · {fossil.pattern_key}",
                why_pt=why,
                activity_type=activity,
                error_node_id=fossil.error_node_id,
                pattern_key=fossil.pattern_key,
                evidence_refs=list(fossil.evidence),
            )
        )
    seen_taxonomy = {fossil.taxonomy for fossil in evidence.fossils}
    for finding in evidence.pronunciation.findings:
        if finding.taxonomy in seen_taxonomy:
            continue
        seen_taxonomy.add(finding.taxonomy)
        activity = _first_activity(evidence, finding.taxonomy)
        ref = {
            "session_id": finding.session_id or "",
            "utterance_id": finding.utterance_id,
            "quote": "",
        }
        suggestions.append(
            _suggestion(
                evidence,
                title_pt=f"Treino medido · {finding.word} ({finding.taxonomy})",
                why_pt=(
                    f"Medido em {finding.engine}: esperado {finding.expected_ipa}, "
                    f"ouvido {finding.heard_ipa} (nota {finding.score:.0f})"
                ),
                activity_type=activity,
                evidence_refs=[ref] if finding.session_id else [],
            )
        )
    for target in evidence.pragmatic_targets:
        refs = [ref for ref in target.evidence]
        suggestions.append(
            _suggestion(
                evidence,
                title_pt=f"Role-play pragmático · {target.pattern_key}",
                why_pt=f"Alvo de fala: {target.target_pt}",
                activity_type="pragmatics_roleplay",
                error_node_id=target.error_node_id,
                pattern_key=target.pattern_key,
                evidence_refs=refs,
            )
        )
    week = evidence.fluency.week
    if len(suggestions) < config.suggestions_min and (
        week.wpm is not None or week.fillers_per_100w is not None
    ):
        measured = []
        if week.wpm is not None:
            measured.append(f"WPM {week.wpm:g}")
        if week.fillers_per_100w is not None:
            measured.append(f"fillers/100 {week.fillers_per_100w:g}")
        suggestions.append(
            _suggestion(
                evidence,
                title_pt="4/3/2 sobre um tema seu",
                why_pt=(
                    "Métrica medida na semana: " + ", ".join(measured) + "; "
                    "grave a terceira rodada e compare as pausas longas."
                ),
                activity_type="four_three_two",
            )
        )
    return suggestions[: config.suggestions_max]


def build_questions(evidence: DossierEvidence) -> list[str]:
    """The three questions the learner takes to the human tutor (§7 T7.5)."""
    questions: list[str] = []
    if evidence.fossils:
        keys = ", ".join(fossil.pattern_key for fossil in evidence.fossils[:2])
        questions.append(
            f"Entre os padrões {keys}, qual você trataria primeiro nas próximas duas "
            "semanas e que critério objetivo mostra que eu melhorei?"
        )
    else:
        questions.append(
            "Sem um padrão recorrente na semana, o que você quer ouvir na próxima "
            "conversa para conseguir avaliar meu progresso?"
        )
    if evidence.pronunciation.findings:
        finding = evidence.pronunciation.findings[0]
        questions.append(
            f"A medição acústica apontou “{finding.word}” ({finding.expected_ipa} → "
            f"{finding.heard_ipa}, nota {finding.score:.0f}). Que ajuste de boca/língua "
            "você recomenda e como eu percebo sozinho que acertei?"
        )
    else:
        questions.append(
            "Pode marcar dois momentos da gravação em que a inteligibilidade caiu, "
            "mesmo sem medição automática, e me dizer o que eu faço diferente neles?"
        )
    if evidence.pragmatic_targets:
        target = evidence.pragmatic_targets[0]
        questions.append(
            f"Para o alvo “{target.target_pt}”, qual formulação um nativo usaria numa "
            "reunião de trabalho e o que eu devo evitar?"
        )
    else:
        questions.append(
            "Nas métricas medidas desta semana, você priorizaria fluência, precisão "
            "gramatical ou prosódia — e como eu treino a prioridade que você escolher?"
        )
    return questions


def build_scripts(evidence: DossierEvidence) -> ScriptsOut:
    """Toastmasters (Pathways 5–7 min) and five 7-min Episoden rounds."""
    themes = list(evidence.themes) or ["sua rotina de trabalho"]
    patterns = list(evidence.fossils)
    outline: list[dict[str, Any]] = [
        {
            "section": "Abertura",
            "minutes": 1,
            "instruction_pt": (
                f"Uma história real sobre {themes[0]} que mostre por que você precisa "
                "dessa habilidade em inglês."
            ),
        }
    ]
    for index, fossil in enumerate(patterns[:3], 1):
        target = fossil.example_right or fossil.description
        outline.append(
            {
                "section": f"Ponto {index}",
                "minutes": 1,
                "instruction_pt": (
                    f"Descreva uma situação de {themes[(index - 1) % len(themes)]} e use "
                    f"três vezes a forma correta: “{target}”."
                ),
                "pattern_key": fossil.pattern_key,
                "error_node_id": fossil.error_node_id,
            }
        )
    outline.append(
        {
            "section": "Fechamento",
            "minutes": 1,
            "instruction_pt": "Retome a história de abertura com a forma que você treinou.",
        }
    )
    delivery_focus: list[str] = []
    for fossil in patterns[:2]:
        delivery_focus.append(f"Produzir “{fossil.example_right or fossil.pattern_key}” sem pausa.")
    for finding in evidence.pronunciation.findings[:2]:
        delivery_focus.append(
            f"{finding.word}: alvo {finding.expected_ipa} (ouvido {finding.heard_ipa})."
        )
    if evidence.fluency.week.wpm is not None:
        delivery_focus.append(f"Ritmo medido na semana: {evidence.fluency.week.wpm:g} WPM.")
    toastmasters = ToastmastersScriptOut(
        title_pt=f"Discurso Pathways · {themes[0]}",
        duration_min=list(TOASTMASTERS_DURATION),
        themes=themes,
        outline=outline,
        delivery_focus=delivery_focus,
    )
    episoden: list[EpisodenTopicOut] = []
    for index in range(EPISODEN_TOPICS):
        theme = themes[index % len(themes)]
        if patterns:
            fossil = patterns[index % len(patterns)]
            target = fossil.example_right or fossil.description
            topic = EpisodenTopicOut(
                topic_pt=(
                    f"Rodada de 7 min sobre {theme}: produza “{target}” pelo menos "
                    "três vezes e marque uma correção para a próxima sessão."
                ),
                minutes=EPISODEN_MINUTES,
                pattern_key=fossil.pattern_key,
                error_node_id=fossil.error_node_id,
                evidence=list(fossil.evidence),
            )
        else:
            topic = EpisodenTopicOut(
                topic_pt=(
                    f"Rodada de 7 min sobre {theme}: fale sem notas e marque uma correção "
                    "para a próxima sessão humana."
                ),
                minutes=EPISODEN_MINUTES,
            )
        episoden.append(topic)
    return ScriptsOut(toastmasters=toastmasters, episoden=episoden)


def build_summary(evidence: DossierEvidence) -> str:
    """Two or three factual Portuguese sentences (no praise, no estimate)."""
    week = evidence.fluency.week
    measured = []
    if week.wpm is not None:
        measured.append(f"{week.wpm:g} WPM")
    if week.fillers_per_100w is not None:
        measured.append(f"{week.fillers_per_100w:g} fillers/100 palavras")
    measured_pt = ", ".join(measured) if measured else "sem métricas de fala medidas"
    parts = [
        f"{evidence.session_count} sessão(ões) e {evidence.learner_turns} turno(s) do "
        f"aluno nesta semana; {measured_pt}.",
    ]
    if evidence.fossils:
        keys = ", ".join(fossil.pattern_key for fossil in evidence.fossils[:3])
        parts.append(f"Padrões persistentes no grafo: {keys}.")
    else:
        parts.append("Nenhum padrão de erro recorrente persistiu nesta janela.")
    if evidence.pronunciation.measured:
        parts.append(
            f"Pronúncia medida em {evidence.pronunciation.measured_turns} turno(s) "
            f"({', '.join(evidence.pronunciation.engines)})."
        )
    else:
        parts.append("Nenhuma evidência acústica medida nesta semana; sem achados de pronúncia.")
    return " ".join(parts)


def build_document(evidence: DossierEvidence, *, config: DossierConfig) -> DossierOut:
    """Compose the deterministic dossier document of one period."""
    return DossierOut(
        period=PeriodOut.model_validate(evidence.period.as_dict()),
        generated_for={
            "level": evidence.learner.level,
            "professional_domain": evidence.learner.professional_domain,
            "native_language": evidence.learner.native_language,
            "target_language": evidence.learner.target_language,
        },
        summary_pt=build_summary(evidence),
        fossil_errors=list(evidence.fossils),
        audio_clips=list(evidence.clips),
        pronunciation=evidence.pronunciation,
        fluency=evidence.fluency,
        pragmatic_targets=list(evidence.pragmatic_targets),
        practice_suggestions=build_suggestions(evidence, config),
        questions_for_tutor=build_questions(evidence),
        scripts=build_scripts(evidence),
        privacy=PrivacyOut(included=list(PRIVACY_INCLUDED), excluded=list(PRIVACY_EXCLUDED)),
    )


__all__ = [
    "DEFAULT_ACTIVITY",
    "EPISODEN_TOPICS",
    "PRIVACY_EXCLUDED",
    "PRIVACY_INCLUDED",
    "SUGGESTION_MINUTES",
    "build_document",
    "build_questions",
    "build_scripts",
    "build_suggestions",
    "build_summary",
]
