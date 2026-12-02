'use client'

import type { DossierController } from './useDossier'
import {
  DIRECTION_LABEL,
  STRAND_LABEL,
  evidenceLabel,
  formatDossierDate,
  formatMetric,
  type DossierSnapshot,
  type EvidenceRef,
  type ExportFormat,
} from './contract'

/**
 * Dossier panel of the human-tutor screen (ROADMAP §7 T7.5).
 *
 * Renders exactly what the backend document says: the fossilised errors with their
 * literal quotes and session/turn links, the real audio clips, the measured
 * pronunciation (or an explicit "not measured"), the fluency week/trend, the
 * pragmatic targets, the 3–5 practice suggestions, the Toastmasters/Episoden
 * scripts, the three tutor questions and the privacy note.  Downloads are two
 * buttons (Markdown/JSON) because they are the artifacts the human tutor receives.
 */

export interface DossierViewProps {
  controller: DossierController
}

function Section({
  title,
  hint,
  children,
}: {
  title: string
  hint?: string
  children: React.ReactNode
}) {
  return (
    <section className="border-fl-border border-t pt-3 first:border-t-0 first:pt-0">
      <div className="mb-2 flex flex-wrap items-baseline gap-x-2">
        <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          {title}
        </h3>
        {hint ? (
          <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
            {hint}
          </span>
        ) : null}
      </div>
      {children}
    </section>
  )
}

function EvidenceLinks({ refs }: { refs: EvidenceRef[] }) {
  if (refs.length === 0) return null
  return (
    <ul className="mt-1 space-y-1">
      {refs.map((ref, index) => (
        <li
          key={`${ref.sessionId}:${ref.turnIndex ?? 'x'}:${index}`}
          className="text-fl-caption text-fl-fg-2"
        >
          {ref.quote ? <span className="text-fl-fg">“{ref.quote}”</span> : null}{' '}
          <span className="text-fl-muted-3 text-fl-hint font-mono">
            — {evidenceLabel(ref)}
          </span>
        </li>
      ))}
    </ul>
  )
}

function DossierBody({ snapshot }: { snapshot: DossierSnapshot }) {
  const { pronunciation, fluency, scripts } = snapshot
  return (
    <div className="space-y-4">
      <Section title="Resumo">
        <p className="text-fl-caption text-fl-fg-2">{snapshot.summaryPt}</p>
      </Section>

      <Section title="Erros fósseis" hint="recorrência × tempo">
        {snapshot.fossils.length === 0 ? (
          <p className="text-fl-caption text-fl-muted-2">
            Nenhum padrão persistente no grafo nesta janela.
          </p>
        ) : (
          <ol className="space-y-3">
            {snapshot.fossils.map((fossil) => (
              <li
                key={fossil.errorNodeId}
                className="border-fl-border border-l pl-3"
              >
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-fl-hint text-fl-muted-3 font-mono">
                    {fossil.rank}.
                  </span>
                  <span className="text-fl-caption text-fl-fg">
                    {fossil.patternKey}
                  </span>
                  <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                    {fossil.taxonomy}
                  </span>
                </div>
                <p className="text-fl-caption text-fl-fg-2">
                  {fossil.description}
                </p>
                <p className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                  {fossil.recurrenceCount}× · {fossil.persistenceDays} dia(s) ·
                  domínio {formatMetric(fossil.mastery, 2)}
                </p>
                {fossil.exampleRight ? (
                  <p className="text-fl-caption text-fl-muted-0">
                    Forma correta: “{fossil.exampleRight}”
                  </p>
                ) : null}
                <EvidenceLinks refs={fossil.evidence} />
              </li>
            ))}
          </ol>
        )}
      </Section>

      <Section title="Trechos de áudio" hint="trechos reais gravados">
        {snapshot.clips.length === 0 ? (
          <p className="text-fl-caption text-fl-muted-2">
            Nenhum trecho com áudio guardado e citação validada nesta janela.
          </p>
        ) : (
          <ul className="space-y-2">
            {snapshot.clips.map((clip) => (
              <li
                key={`${clip.sessionId}:${clip.utteranceId}`}
                className="text-fl-caption text-fl-fg-2"
              >
                <span className="text-fl-fg">
                  Clipe {clip.clipId}: “{clip.quote}”
                </span>
                <span className="text-fl-muted-3 text-fl-hint font-mono">
                  {' '}
                  · {formatMetric(clip.durationMs)} ms · sessão{' '}
                  {clip.sessionId.slice(0, 8)}
                </span>
                {clip.audioUrl ? (
                  <a
                    href={clip.audioUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="text-fl-accent ml-1 underline underline-offset-2"
                  >
                    ouvir
                  </a>
                ) : (
                  <span className="text-fl-muted-3"> · áudio indisponível</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="Pronúncia medida"
        hint={pronunciation.measured ? 'só medida' : 'sem medição'}
      >
        {!pronunciation.measured ? (
          <p className="text-fl-caption text-fl-muted-2">
            Sem medição acústica nesta semana: o dossiê não traz achado de
            pronúncia.
          </p>
        ) : (
          <div className="space-y-1">
            <p className="text-fl-caption text-fl-muted-0">
              {pronunciation.measuredTurns} turno(s) medidos ·{' '}
              {pronunciation.engines.join(', ')}
            </p>
            {pronunciation.findings.map((finding, index) => (
              <p
                key={`${finding.word}:${index}`}
                className="text-fl-caption text-fl-fg-2"
              >
                {finding.word}: {finding.expectedIpa} → {finding.heardIpa}{' '}
                <span className="text-fl-muted-3 text-fl-hint font-mono">
                  nota {formatMetric(finding.score)} · {finding.engine}
                </span>
              </p>
            ))}
          </div>
        )}
      </Section>

      <Section
        title="Fluência da semana"
        hint={DIRECTION_LABEL[fluency.direction] ?? fluency.direction}
      >
        <p className="text-fl-caption text-fl-fg-2">
          {fluency.sessions} sessão(ões) · {fluency.learnerTurns} turnos ·{' '}
          {fluency.words} palavras
        </p>
        <p className="text-fl-caption text-fl-muted-0">
          WPM {formatMetric(fluency.wpm)} · fillers/100{' '}
          {formatMetric(fluency.fillersPer100w)} · MLR{' '}
          {formatMetric(fluency.meanLengthRun)} · pausas longas{' '}
          {formatMetric(fluency.longPauses)}
        </p>
        {fluency.points.length > 0 ? (
          <ul className="mt-1 space-y-0.5">
            {fluency.points.map((point) => (
              <li
                key={point.weekStart}
                className="text-fl-hint text-fl-muted-3 font-mono uppercase"
              >
                {formatDossierDate(point.weekStart)} · WPM{' '}
                {formatMetric(point.wpm)} · fillers/100{' '}
                {formatMetric(point.fillersPer100w)} · CEFR{' '}
                {point.cefrFluency ?? '—'}
              </li>
            ))}
          </ul>
        ) : null}
      </Section>

      <Section title="Alvos pragmáticos">
        {snapshot.pragmaticTargets.length === 0 ? (
          <p className="text-fl-caption text-fl-muted-2">
            Nenhum alvo com evidência nesta janela.
          </p>
        ) : (
          <ul className="space-y-2">
            {snapshot.pragmaticTargets.map((target, index) => (
              <li
                key={`${target.patternKey}:${index}`}
                className="text-fl-caption text-fl-fg-2"
              >
                <span className="text-fl-hint text-fl-muted-3 font-mono">
                  {target.patternKey}
                </span>
                <p>{target.targetPt}</p>
                <EvidenceLinks refs={target.evidence} />
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="Sugestões de treino"
        hint={`${snapshot.suggestions.length}`}
      >
        <ol className="space-y-2">
          {snapshot.suggestions.map((suggestion, index) => (
            <li
              key={`${suggestion.titlePt}:${index}`}
              className="text-fl-caption text-fl-fg-2"
            >
              <span className="text-fl-fg">{suggestion.titlePt}</span>{' '}
              <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                {suggestion.activityType} ·{' '}
                {STRAND_LABEL[suggestion.strand] ?? suggestion.strand} ·{' '}
                {suggestion.minutes} min
              </span>
              <p className="text-fl-muted-0">{suggestion.whyPt}</p>
            </li>
          ))}
        </ol>
      </Section>

      <Section title="Roteiros da semana">
        {scripts.toastmasters ? (
          <div className="space-y-1">
            <p className="text-fl-caption text-fl-fg">
              Toastmasters: {scripts.toastmasters.titlePt}{' '}
              <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                {scripts.toastmasters.durationMin.join('–')} min ·{' '}
                {scripts.toastmasters.themes.join(', ')}
              </span>
            </p>
            <ul className="space-y-0.5">
              {scripts.toastmasters.outline.map((item, index) => (
                <li
                  key={`${item.section}:${index}`}
                  className="text-fl-caption text-fl-muted-0"
                >
                  {item.section}
                  {item.minutes !== null ? ` (${item.minutes} min)` : ''}:{' '}
                  {item.instruction}
                </li>
              ))}
            </ul>
            {scripts.toastmasters.deliveryFocus.length > 0 ? (
              <ul className="space-y-0.5">
                {scripts.toastmasters.deliveryFocus.map((focus, index) => (
                  <li
                    key={`${focus}:${index}`}
                    className="text-fl-hint text-fl-muted-3"
                  >
                    foco: {focus}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
        {scripts.episoden.length > 0 ? (
          <ol className="mt-2 space-y-1">
            {scripts.episoden.map((topic, index) => (
              <li
                key={`${topic.topicPt}:${index}`}
                className="text-fl-caption text-fl-fg-2"
              >
                <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                  Episoden {index + 1}
                </span>{' '}
                {topic.topicPt}
              </li>
            ))}
          </ol>
        ) : null}
      </Section>

      <Section
        title="Perguntas para o professor"
        hint={`${snapshot.questions.length}`}
      >
        <ol className="list-decimal space-y-1 pl-5">
          {snapshot.questions.map((question, index) => (
            <li
              key={`${question}:${index}`}
              className="text-fl-caption text-fl-fg-2"
            >
              {question}
            </li>
          ))}
        </ol>
      </Section>

      <Section title="Privacidade">
        <p className="text-fl-caption text-fl-muted-0">Incluído no dossiê:</p>
        <ul className="list-disc pl-5">
          {snapshot.privacy.included.map((item) => (
            <li key={item} className="text-fl-hint text-fl-muted-3">
              {item}
            </li>
          ))}
        </ul>
        <p className="text-fl-caption text-fl-muted-0">Não incluído:</p>
        <ul className="list-disc pl-5">
          {snapshot.privacy.excluded.map((item) => (
            <li key={item} className="text-fl-hint text-fl-muted-3">
              {item}
            </li>
          ))}
        </ul>
      </Section>
    </div>
  )
}

export function DossierView({ controller }: DossierViewProps) {
  const { state, reload, refresh, download } = controller
  const snapshot = state.snapshot
  const busy = state.status === 'loading' || state.status === 'idle'

  const handleDownload = (format: ExportFormat) => {
    void download(format)
  }

  return (
    <section
      className="border-fl-border bg-fl-surface border p-4 sm:p-6"
      aria-label="Dossiê para tutor humano"
    >
      <header className="border-fl-border mb-3 flex flex-wrap items-center gap-2 border-b pb-3">
        <span className="text-fl-label text-fl-muted-2">●</span>
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Dossiê para o tutor humano
        </h2>
        {snapshot ? (
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            {snapshot.periodKey} · gerado{' '}
            {formatDossierDate(snapshot.generatedAt)}
          </span>
        ) : null}
        <div className="ml-auto flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => void refresh()}
            disabled={busy}
            className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase disabled:opacity-50"
          >
            Gerar de novo
          </button>
          <button
            type="button"
            onClick={() => handleDownload('markdown')}
            disabled={!snapshot}
            className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase disabled:opacity-50"
          >
            Markdown
          </button>
          <button
            type="button"
            onClick={() => handleDownload('json')}
            disabled={!snapshot}
            className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase disabled:opacity-50"
          >
            JSON
          </button>
        </div>
      </header>

      {busy ? (
        <div aria-busy="true" className="space-y-2">
          <p className="text-fl-caption text-fl-muted-2">
            Gerando o dossiê da semana…
          </p>
          <div className="border-fl-border bg-fl-surface-2 h-3 w-2/3 border" />
          <div className="border-fl-border bg-fl-surface-2 h-3 w-1/2 border" />
        </div>
      ) : null}

      {state.status === 'error' ? (
        <div role="alert" className="space-y-2">
          <p className="text-fl-caption text-fl-error-fg">{state.error}</p>
          <button
            type="button"
            onClick={() => void reload()}
            className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase"
          >
            Tentar de novo
          </button>
        </div>
      ) : null}

      {state.status === 'empty' && snapshot ? (
        <div role="status" className="space-y-2">
          <p className="text-fl-caption text-fl-fg-2">
            Sem evidência suficiente nesta janela para um dossiê.
          </p>
          <p className="text-fl-caption text-fl-muted-3">
            Faça uma sessão de voz ou envie uma conversa humana e gere de novo.
          </p>
        </div>
      ) : null}

      {state.status === 'ready' && snapshot ? (
        <DossierBody snapshot={snapshot} />
      ) : null}
    </section>
  )
}

export default DossierView
