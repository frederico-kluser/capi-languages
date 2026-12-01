'use client'

import { useSessionReport, type SessionReportPorts } from './useSessionReport'
import {
  CollocationsSection,
  ErrorPatternsSection,
  FluencySection,
  NextFocusSection,
  PragmaticNoteSection,
  PronunciationSection,
  Section,
  StrengthsSection,
} from './sections'
import { CardReview } from './CardReview'
import { ActivityList } from './ActivityList'
import { SuggestedWords } from './SuggestedWords'
import { formatDateUtc, pendingCards } from './contract'

/**
 * "Relatório da sessão" (ROADMAP §4.1, §7 T4.4).
 *
 * Everything the screen says is backed by the evidence the synthesizer cited: each
 * error pattern shows the literal quote and the player of that turn, collocations
 * come in three registers, pronunciation only appears with acoustic evidence, and
 * the strengths are rendered *only* when they arrived with evidence — there is no
 * generic praise anywhere in this screen.
 *
 * Cards are decisions, not decoration: `Aceitar`, `Editar` and `Descartar` call
 * `PATCH /api/ext/cards/{id}` before anything enters FSRS, and `suggested_words`
 * only enter the bank when the learner clicks "Adicionar ao banco".
 *
 * The component owns its data through `useSessionReport`; `ports` is the test seam.
 */

export interface SessionReportProps {
  sessionId: string
  /** BCP-47 code of the learned language (canonical default `en-GB`). */
  languageCode?: string
  ports?: SessionReportPorts
}

export function SessionReport({
  sessionId,
  languageCode = 'en-GB',
  ports,
}: SessionReportProps) {
  const { state, reload, acceptCard, discardCard, saveCard, addWord } = useSessionReport(
    sessionId,
    ports
  )
  const report = state.report
  const pending = report ? pendingCards(report) : []
  const loadedAt = report ? formatDateUtc(report.createdAt) : null

  return (
    <section
      className="border-fl-border bg-fl-surface border p-6"
      aria-label="Relatório da sessão"
    >
      <header className="border-fl-border mb-4 flex flex-wrap items-center gap-2 border-b pb-4">
        <span className="text-fl-label text-fl-muted-2">●</span>
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Relatório da sessão
        </span>
        {report ? (
          <span className="text-fl-label text-fl-muted-2 ml-auto font-mono uppercase">
            {loadedAt ? `${loadedAt} · ` : ''}v{report.version}
            {report.model ? ` · ${report.model}` : ''}
          </span>
        ) : null}
        <button
          type="button"
          onClick={() => void reload()}
          disabled={state.status === 'loading'}
          className="border-fl-border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50"
        >
          Recarregar
        </button>
      </header>

      {state.status === 'loading' || state.status === 'idle' ? (
        <div aria-busy="true" className="space-y-2">
          <p className="text-fl-caption text-fl-muted-2">Carregando o relatório…</p>
          <div className="border-fl-border bg-fl-surface-2 h-3 w-2/3 border" />
          <div className="border-fl-border bg-fl-surface-2 h-3 w-1/2 border" />
          <div className="border-fl-border bg-fl-surface-2 h-3 w-3/5 border" />
        </div>
      ) : null}

      {state.status === 'not-ready' ? (
        <div role="status" className="space-y-2">
          <p className="text-fl-caption text-fl-fg-2">O relatório ainda não está pronto.</p>
          <p className="text-fl-caption text-fl-muted-2">
            O sintetizador roda quando a sessão termina; recarregue em instantes.
          </p>
          <button
            type="button"
            onClick={() => void reload()}
            className="border-fl-border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest"
          >
            Tentar de novo
          </button>
        </div>
      ) : null}

      {state.status === 'error' ? (
        <div role="alert" className="space-y-2">
          <p className="text-fl-error-fg text-fl-caption">{state.error}</p>
          <button
            type="button"
            onClick={() => void reload()}
            className="border-fl-border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest"
          >
            Tentar de novo
          </button>
        </div>
      ) : null}

      {state.status === 'empty' && report ? (
        <div role="status" className="space-y-2">
          {report.summaryPt ? (
            <p className="text-fl-caption text-fl-fg-2">{report.summaryPt}</p>
          ) : null}
          <p className="text-fl-caption text-fl-muted-2">
            Nenhum achado com evidência nesta sessão.
          </p>
        </div>
      ) : null}

      {state.status === 'ready' && report ? (
        <div className="space-y-5">
          <div className="space-y-2">
            {report.summaryPt ? (
              <p className="text-fl-caption text-fl-fg-2">{report.summaryPt}</p>
            ) : null}
            <p className="text-fl-hint text-fl-muted-3 font-mono uppercase tracking-widest">
              {report.errorPatterns.length} padrões · {pending.length} de {report.cards.length}{' '}
              cartões aguardando decisão · {report.activities.length} atividades
            </p>
          </div>

          <StrengthsSection strengths={report.strengths} languageCode={languageCode} />
          <ErrorPatternsSection patterns={report.errorPatterns} languageCode={languageCode} />
          <CollocationsSection
            collocations={report.collocations}
            languageCode={languageCode}
          />
          <PragmaticNoteSection note={report.pragmaticNote} languageCode={languageCode} />
          <PronunciationSection findings={report.pronunciationFindings} />
          <FluencySection fluency={report.fluency} />

          {report.cards.length > 0 ? (
            <Section
              title="Cartões propostos"
              subtitle={`${pending.length} de ${report.cards.length} aguardando decisão`}
            >
              <CardReview
                cards={report.cards}
                languageCode={languageCode}
                busyCardId={state.busyCardId}
                onAccept={(card) => void acceptCard(card)}
                onDiscard={(card) => void discardCard(card)}
                onSave={(card, edits) => void saveCard(card, edits)}
              />
            </Section>
          ) : null}

          {report.activities.length > 0 ? (
            <Section title="Atividades sugeridas">
              <ActivityList activities={report.activities} />
            </Section>
          ) : null}

          {report.suggestedWords.length > 0 ? (
            <Section
              title="Palavras sugeridas"
              subtitle="nada entra no banco sem o seu clique"
            >
              <SuggestedWords
                words={report.suggestedWords}
                statuses={state.words}
                languageCode={languageCode}
                onAdd={(word) => void addWord(word)}
              />
            </Section>
          ) : null}

          <NextFocusSection focus={report.nextFocus} />
        </div>
      ) : null}

      {state.notice && state.status !== 'empty' ? (
        <p role="status" className="text-fl-caption text-fl-muted-0 mt-3">
          {state.notice}
        </p>
      ) : null}
    </section>
  )
}

export default SessionReport
