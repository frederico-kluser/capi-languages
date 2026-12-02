"""Markdown/text renderings of the dossier (ROADMAP §7 T7.5).

The tutor receives either a Markdown file (readable in any editor, printable) or a
plain-text version (WhatsApp/email).  Both are rendered from the **same typed
document**, so they can never disagree, and both are deterministic (the cached
generation is the only source of the text).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence

from app.ext.integrations.dossier.schemas import (
    DossierOut,
    EvidenceRefOut,
    FluencyOut,
    FossilErrorOut,
    PracticeSuggestionOut,
)


def _number(value: float | int | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return f"{float(value):.{digits}f}".replace(".", ",")


def _format_date(value: str | None) -> str:
    """``YYYY-MM-DD…`` → ``dd/mm/aaaa`` without a timezone (deterministic)."""
    if not value:
        return "—"
    match = value[:10]
    if len(match) == 10 and match[4] == "-" and match[7] == "-":
        return f"{match[8:10]}/{match[5:7]}/{match[0:4]}"
    return value


def _evidence_label(ref: EvidenceRefOut) -> str:
    parts = [f"sessão {ref.session_id}"]
    if ref.turn_index is not None:
        parts.append(f"turno {ref.turn_index}")
    if ref.session_started_at:
        parts.append(_format_date(ref.session_started_at))
    if ref.error_node_id:
        parts.append(f"nó {ref.error_node_id}")
    return " · ".join(parts)


def _quote_line(ref: EvidenceRefOut) -> str:
    quote = f"“{ref.quote}”" if ref.quote else "(nota pragmática)"
    return f"{quote} — {_evidence_label(ref)}"


def _fossil_block(fossil: FossilErrorOut) -> list[str]:
    lines = [
        f"### {fossil.rank}. {fossil.taxonomy} · `{fossil.pattern_key}`",
        "",
        f"- Descrição: {fossil.description}",
        f"- Recorrência: {fossil.recurrence_count}× · persistência: "
        f"{fossil.persistence_days} dia(s) (primeira {_format_date(fossil.first_seen_at)}, "
        f"última {_format_date(fossil.last_seen_at)})",
        f"- Domínio atual estimado (0 fraco → 1 dominado): {_number(fossil.ewma_mastery, 2)}",
    ]
    if fossil.example_right:
        lines.append(f"- Forma correta observada nas sessões: “{fossil.example_right}”")
    if fossil.evidence:
        lines.append("- Trechos literais do aluno:")
        lines.extend(f"  - {_quote_line(ref)}" for ref in fossil.evidence)
    else:
        lines.append("- Sem citação literal validada nesta janela (o padrão vem do grafo).")
    lines.append("")
    return lines


def _pronunciation_lines(document: DossierOut) -> list[str]:
    pronunciation = document.pronunciation
    if not pronunciation.measured:
        return [
            "Nenhuma medição acústica nesta semana: **não há achado de pronúncia** no "
            "dossiê (o tutor deve ouvir e marcar, não supor).",
            "",
        ]
    lines = [
        f"Medições: {pronunciation.measured_turns} turno(s), "
        f"motores: {', '.join(pronunciation.engines)}.",
        "",
    ]
    for engine, values in pronunciation.overall.items():
        rendered = ", ".join(f"{key} {_number(value)}" for key, value in values.items())
        if rendered:
            lines.append(f"- {engine}: {rendered}")
    if pronunciation.findings:
        lines.extend(["", "Desvios medidos (os de menor nota primeiro):"])
        for finding in pronunciation.findings:
            session = f" · sessão {finding.session_id}" if finding.session_id else ""
            lines.append(
                f"- {finding.word}: {finding.expected_ipa} → {finding.heard_ipa} "
                f"(nota {_number(finding.score)}, {finding.engine}{session})"
            )
    lines.append("")
    return lines


def _fluency_lines(document: DossierOut) -> list[str]:
    fluency: FluencyOut = document.fluency
    week = fluency.week
    lines = [
        f"- Sessões na janela: {week.sessions} · turnos do aluno: {week.learner_turns} · "
        f"palavras: {week.words}",
        f"- WPM medido: {_number(week.wpm)} · fillers/100 palavras: "
        f"{_number(week.fillers_per_100w)} · MLR: {_number(week.mean_length_run)} · "
        f"pausas longas: {_number(week.long_pauses)}",
    ]
    direction = fluency.direction
    label = {
        "improving": "melhora",
        "stable": "estável",
        "worsening": "piora",
        "insufficient_data": "dados insuficientes para tendência",
    }[direction]
    delta = ""
    if fluency.delta:
        delta = (
            " ("
            + ", ".join(f"{key} {_number(value, 2)}" for key, value in fluency.delta.items())
            + ")"
        )
    lines.append(f"- Tendência das últimas semanas: **{label}**{delta}")
    if fluency.points:
        lines.extend(["", "Semanas registradas:"])
        for point in fluency.points:
            lines.append(
                f"- {_format_date(point.week_start)}: WPM {_number(point.wpm)}, "
                f"fillers/100 {_number(point.fillers_per_100w)}, "
                f"MLR {_number(point.mean_length_run)}, CEFR fluência "
                f"{point.cefr_fluency or '—'}"
            )
    lines.append("")
    return lines


def _suggestion_lines(suggestions: Sequence[PracticeSuggestionOut]) -> list[str]:
    lines: list[str] = []
    for index, suggestion in enumerate(suggestions, 1):
        lines.append(
            f"{index}. **{suggestion.title_pt}** ({suggestion.activity_type}, "
            f"{suggestion.minutes} min, pilar {suggestion.strand})"
        )
        lines.append(f"   - Por quê: {suggestion.why_pt}")
        for ref in suggestion.evidence:
            lines.append(f"   - Evidência: {_quote_line(ref)}")
    lines.append("")
    return lines


def _script_lines(document: DossierOut) -> list[str]:
    scripts = document.scripts
    lines: list[str] = ["### Toastmasters (Pathways)", ""]
    toastmasters = scripts.toastmasters
    if toastmasters is None:
        lines.extend(["Não proposto nesta janela.", ""])
    else:
        lines.append(
            f"**{toastmasters.title_pt}** — {toastmasters.duration_min[0]}–"
            f"{toastmasters.duration_min[1]} min · temas: {', '.join(toastmasters.themes)}"
        )
        for item in toastmasters.outline:
            lines.append(
                f"- {item.get('section')} ({item.get('minutes')} min): {item.get('instruction_pt')}"
            )
        if toastmasters.delivery_focus:
            lines.append("- Foco de entrega:")
            lines.extend(f"  - {focus}" for focus in toastmasters.delivery_focus)
        lines.append("")
    lines.extend(["### Episoden (5 rodadas de 7 min)", ""])
    for index, topic in enumerate(scripts.episoden, 1):
        lines.append(f"{index}. {topic.topic_pt}")
    lines.append("")
    return lines


def render_markdown(document: DossierOut) -> str:
    """The tutor-facing Markdown artifact (short, printable, evidence-linked)."""
    period = document.period
    lines = [
        f"# Dossiê para o tutor humano · {period.key}",
        "",
        f"Janela: {_format_date(period.start)} a {_format_date(period.end)} ({period.kind}).",
        "",
        "> Gerado a partir de evidência registrada no app (sessões, insights, grafo de "
        "erros, métricas e CAPT). Nada aqui é estimado: pronúncia só aparece quando foi "
        "medida, e cada citação traz a sessão e o turno de origem.",
        "",
        "## Resumo",
        "",
        document.summary_pt,
        "",
        "## 1. Erros fósseis (recorrência × tempo)",
        "",
    ]
    if document.fossil_errors:
        for fossil in document.fossil_errors:
            lines.extend(_fossil_block(fossil))
    else:
        lines.extend(["Nenhum padrão persistente no grafo nesta janela.", ""])
    lines.extend(["## 2. Trechos de áudio reais", ""])
    if document.audio_clips:
        for clip in document.audio_clips:
            lines.append(f"- Clipe {clip.clip_id} — “{clip.quote}”")
            lines.append(
                f"  - sessão {clip.session_id} · turno: {clip.utterance_id} · "
                f"{_number(clip.duration_ms)} ms"
            )
            if clip.audio_url:
                lines.append(f"  - áudio: {clip.audio_url}")
        lines.append("")
    else:
        lines.extend(["Nenhum trecho com áudio guardado e citação validada nesta janela.", ""])
    lines.extend(["## 3. Pronúncia medida", ""])
    lines.extend(_pronunciation_lines(document))
    lines.extend(["## 4. Fluência da semana e tendência", ""])
    lines.extend(_fluency_lines(document))
    lines.extend(["## 5. Alvos pragmáticos", ""])
    if document.pragmatic_targets:
        for target in document.pragmatic_targets:
            lines.append(f"- `{target.pattern_key}`: {target.target_pt}")
            for ref in target.evidence:
                lines.append(f"  - {_quote_line(ref)}")
        lines.append("")
    else:
        lines.extend(["Nenhum alvo pragmático com evidência nesta janela.", ""])
    lines.extend(["## 6. Sugestões de treino", ""])
    lines.extend(_suggestion_lines(document.practice_suggestions))
    lines.extend(["## 7. Roteiros para a semana", ""])
    lines.extend(_script_lines(document))
    lines.extend(["## 8. Perguntas para o professor", ""])
    for index, question in enumerate(document.questions_for_tutor, 1):
        lines.append(f"{index}. {question}")
    lines.extend(["", "## Privacidade", "", "Incluído:"])
    lines.extend(f"- {item}" for item in document.privacy.included)
    lines.extend(["", "Não incluído:"])
    lines.extend(f"- {item}" for item in document.privacy.excluded)
    lines.append("")
    return "\n".join(lines)


def _plain_title(title: str) -> list[str]:
    return [title, "-" * min(len(title), 72), ""]


def render_text(document: DossierOut) -> str:
    """A plain-text version for email/WhatsApp (same facts, no Markdown syntax)."""
    period = document.period
    lines = [
        f"DOSSIE PARA O TUTOR HUMANO - {period.key}",
        f"Janela: {_format_date(period.start)} a {_format_date(period.end)} ({period.kind})",
        "",
        "Gerado a partir de evidencia registrada. Pronuncia so aparece quando medida;",
        "cada citacao traz a sessao e o turno de origem.",
        "",
        "RESUMO",
        document.summary_pt,
        "",
        "1. ERROS FOSSEIS (recorrencia x tempo)",
    ]
    if document.fossil_errors:
        for fossil in document.fossil_errors:
            lines.append("")
            lines.append(f"[{fossil.rank}] {fossil.taxonomy} / {fossil.pattern_key}")
            lines.append(f"    {fossil.description}")
            lines.append(
                f"    Recorrencia: {fossil.recurrence_count}x | persistencia: "
                f"{fossil.persistence_days} dia(s) | dominio: {_number(fossil.ewma_mastery, 2)}"
            )
            if fossil.example_right:
                lines.append(f"    Forma correta: {fossil.example_right}")
            for ref in fossil.evidence:
                quote = f'"{ref.quote}"' if ref.quote else "(nota pragmatica)"
                lines.append(f"    - {quote} [{_evidence_label(ref)}]")
    else:
        lines.append("    Nenhum padrao persistente nesta janela.")
    lines.extend(["", "2. TRECHOS DE AUDIO REAIS"])
    if document.audio_clips:
        for clip in document.audio_clips:
            lines.append(
                f'  - Clipe {clip.clip_id}: "{clip.quote}" (sessao {clip.session_id}, '
                f"turno {clip.utterance_id}, {_number(clip.duration_ms)} ms)"
            )
            if clip.audio_url:
                lines.append(f"    audio: {clip.audio_url}")
    else:
        lines.append("  Nenhum trecho com audio guardado e citacao validada.")
    lines.extend(["", "3. PRONUNCIA MEDIDA"])
    if not document.pronunciation.measured:
        lines.append("  Sem medicao acustica nesta semana: nao ha achado de pronuncia.")
    else:
        pronunciation = document.pronunciation
        lines.append(
            f"  Medicoes: {pronunciation.measured_turns} turno(s); "
            f"motores: {', '.join(pronunciation.engines)}"
        )
        for engine, values in pronunciation.overall.items():
            rendered = ", ".join(f"{key} {_number(value)}" for key, value in values.items())
            if rendered:
                lines.append(f"  - {engine}: {rendered}")
        for finding in pronunciation.findings:
            lines.append(
                f"  - {finding.word}: {finding.expected_ipa} -> {finding.heard_ipa} "
                f"(nota {_number(finding.score)}, {finding.engine})"
            )
    lines.extend(["", "4. FLUENCIA DA SEMANA E TENDENCIA"])
    lines.extend(f"  {line.lstrip('- ')}" for line in _fluency_lines(document) if line.strip())
    lines.extend(["", "5. ALVOS PRAGMATICOS"])
    if document.pragmatic_targets:
        for target in document.pragmatic_targets:
            lines.append(f"  - {target.pattern_key}: {target.target_pt}")
    else:
        lines.append("  Nenhum alvo pragmatico com evidencia nesta janela.")
    lines.extend(["", "6. SUGESTOES DE TREINO"])
    for index, suggestion in enumerate(document.practice_suggestions, 1):
        lines.append(
            f"  {index}. {suggestion.title_pt} ({suggestion.activity_type}, "
            f"{suggestion.minutes} min) - {suggestion.why_pt}"
        )
    lines.extend(["", "7. ROTEIROS PARA A SEMANA"])
    toastmasters = document.scripts.toastmasters
    if toastmasters is not None:
        lines.append(f"  Toastmasters: {toastmasters.title_pt}")
        for item in toastmasters.outline:
            lines.append(
                f"    - {item.get('section')} ({item.get('minutes')} min): {item.get('instruction_pt')}"
            )
        if toastmasters.delivery_focus:
            lines.extend(f"    Foco: {focus}" for focus in toastmasters.delivery_focus)
    for index, topic in enumerate(document.scripts.episoden, 1):
        lines.append(f"  Episoden {index}: {topic.topic_pt}")
    lines.extend(["", "8. PERGUNTAS PARA O PROFESSOR"])
    for index, question in enumerate(document.questions_for_tutor, 1):
        lines.append(f"  {index}. {question}")
    lines.extend(["", "PRIVACIDADE", "  Incluido:"])
    lines.extend(f"   - {item}" for item in document.privacy.included)
    lines.extend(["  Nao incluido:"])
    lines.extend(f"   - {item}" for item in document.privacy.excluded)
    lines.append("")
    return "\n".join(lines)


def render_json(document: DossierOut) -> str:
    """The JSON export (the machine-readable dossier of T7.5)."""
    return json.dumps(document.model_dump(mode="json"), ensure_ascii=False, indent=2)


def render(
    document: DossierOut,
    *,
    fmt: str = "markdown",
) -> tuple[str, str, str]:
    """``(content, media_type, extension)`` of the requested export format."""
    if fmt == "markdown":
        return render_markdown(document), "text/markdown; charset=utf-8", "md"
    if fmt == "text":
        return render_text(document), "text/plain; charset=utf-8", "txt"
    if fmt == "json":
        return render_json(document), "application/json; charset=utf-8", "json"
    raise ValueError(f"unknown dossier export format {fmt!r}; expected markdown, text or json")


def _iter_lines(lines: Iterable[str]) -> Iterable[str]:  # pragma: no cover - helper
    yield from lines


__all__ = ["render", "render_json", "render_markdown", "render_text"]
