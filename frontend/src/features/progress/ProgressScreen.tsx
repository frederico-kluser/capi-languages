'use client'

import { csvHref } from './api'
import {
  AuditBlock,
  BaselineBlock,
  Block,
  CefrTimeline,
  ChangesBlock,
  ConfidenceTrendBlock,
  FsrsBlock,
  MetricChart,
  PillarsBlock,
  RecentSessionsBlock,
  TotalsRow,
  UnavailableBlock,
  WordsBlock,
  costSummary,
} from './blocks'
import {
  formatBrl,
  formatDateTimePt,
  formatNumberPt,
  formatPercentPt,
  formatWeek,
} from './contract'
import { useProgress, type ProgressPorts } from './useProgress'

/**
 * "Evolução" — the evidence-based progress panel (ROADMAP §7 T8.2).
 *
 * One screen, every series recomputed by the backend from the `ep` evidence:
 * CEFR sub-scores and the PB→EN interference index from the weekly snapshots;
 * WPM/MLR/fillers; FSRS load and real vs target retention; time per pillar; BRL
 * per speaking hour; the EchoWise-style Confidence Trend; the word-bank mastery
 * evolution; the baseline (H1) × re-recordings (H6) comparison with audio; the
 * monthly multimodal audit text; and the latest sessions' insights.
 *
 * Movement is shown with the same weight in both directions — the "Piorou" block
 * is as prominent as "Melhorou" — and every block without evidence says so
 * instead of showing a zero or an invented target. Read-only: the screen never
 * mutates anything.
 */

export interface ProgressScreenProps {
  ports?: ProgressPorts
  /** Window in ISO weeks (the backend default is 12). */
  weeks?: number
}

export function ProgressScreen({ ports, weeks }: ProgressScreenProps) {
  const { state, reload } = useProgress(ports, weeks)
  const view = state.view
  const loading = state.status === 'loading' || state.status === 'idle'

  return (
    <section
      className="border-fl-border bg-fl-surface border p-4 sm:p-6"
      aria-label="Evolução"
      data-testid="progress-screen"
    >
      <header className="border-fl-border mb-4 flex flex-wrap items-baseline gap-2 border-b pb-4">
        <span className="text-fl-label text-fl-muted-2">●</span>
        <h1 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Evolução
        </h1>
        {view ? (
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            {formatWeek(view.window.fromWeek)} → {formatWeek(view.window.toWeek)} ·{' '}
            {String(view.window.weeks)} semanas
          </span>
        ) : null}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <a
            className="border-fl-border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest"
            href={csvHref()}
            download
          >
            CSV
          </a>
          <button
            type="button"
            onClick={() => void reload()}
            disabled={loading}
            className="border-fl-border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50"
          >
            Recarregar
          </button>
        </div>
      </header>

      {loading ? (
        <div aria-busy="true" className="space-y-2">
          <p className="text-fl-caption text-fl-muted-2">Carregando a evolução…</p>
          <div className="border-fl-border bg-fl-surface-2 h-3 w-2/3 border" />
          <div className="border-fl-border bg-fl-surface-2 h-3 w-1/2 border" />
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

      {state.status === 'empty' && view ? (
        <div role="status" className="space-y-2" data-testid="progress-empty">
          <p className="text-fl-caption text-fl-fg-2">
            Sem evidência medida nesta janela: o painel começa quando houver sessões
            auditadas, revisões ou snapshots semanais.
          </p>
          <UnavailableBlock blocks={view.unavailable} />
        </div>
      ) : null}

      {state.status === 'ready' && view ? (
        <div className="space-y-3">
          <TotalsRow totals={view.totals} />

          <Block
            title="O que mudou"
            hint={
              view.changes.fromWeek && view.changes.toWeek
                ? `${formatWeek(view.changes.fromWeek)} → ${formatWeek(view.changes.toWeek)}`
                : undefined
            }
          >
            <ChangesBlock changes={view.changes} />
          </Block>

          <div className="grid gap-3 md:grid-cols-2">
            <Block title="Fluência" testId="fluency-block">
              <div className="space-y-3">
                <MetricChart
                  title="WPM"
                  weeks={view.weeks}
                  pick={(week) => week.wpm}
                  unit="palavras/min"
                  testId="metric-wpm"
                />
                <MetricChart
                  title="MLR"
                  weeks={view.weeks}
                  pick={(week) => week.mlr}
                  unit="palavras"
                  testId="metric-mlr"
                />
                <MetricChart
                  title="Muletas/100 palavras"
                  weeks={view.weeks}
                  pick={(week) => week.fillerRate}
                  unit="por 100 palavras"
                  testId="metric-fillers"
                />
              </div>
            </Block>
            <Block title="Interferência PB→EN" testId="interference-block">
              <MetricChart
                title="Índice de interferência"
                weeks={view.weeks}
                pick={(week) => week.interferenceIndex}
                unit="recorrências/100 palavras"
                testId="metric-interference"
              />
              <p className="text-fl-hint text-fl-muted-3 mt-1">
                Quanto menor, melhor: recorrências ponderadas por 100 palavras faladas.
              </p>
            </Block>
          </div>

          <Block title="Sub-scores CEFR" hint="semana a semana">
            <CefrTimeline weeks={view.weeks} />
          </Block>

          <div className="grid gap-3 md:grid-cols-2">
            <Block title="Confidence Trend" testId="confidence-block">
              <ConfidenceTrendBlock trend={view.confidenceTrend} />
            </Block>
            <Block title="Retenção FSRS real × alvo" testId="retention-block">
              <MetricChart
                title="Retenção real"
                weeks={view.weeks}
                pick={(week) => week.retention}
                format={(value) => formatPercentPt(value, 0)}
                unit="fração"
                testId="metric-retention"
              />
              <p className="text-fl-hint text-fl-muted-3 mt-1">
                Alvo médio dos cards revisados:{' '}
                {formatPercentPt(view.fsrs.targetRetention, 0)}.
              </p>
            </Block>
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            <Block title="Tempo por pilar" testId="pillars-block">
              <PillarsBlock weeks={view.weeks} adherence={view.adherence} />
            </Block>
            <Block title="Carga FSRS" testId="fsrs-block">
              <FsrsBlock fsrs={view.fsrs} />
            </Block>
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            <Block title="Custo em R$/h" testId="cost-block">
              <MetricChart
                title="R$ por hora de fala"
                weeks={view.weeks}
                pick={(week) => week.costBrlPerHour}
                format={(value) => formatBrl(value)}
                unit="R$/h"
                testId="metric-cost"
              />
              <p className="text-fl-hint text-fl-muted-3 mt-1">{costSummary(view.weeks)}</p>
            </Block>
            <Block title="Banco de palavras" testId="words-block">
              <WordsBlock words={view.words} />
            </Block>
          </div>

          <Block title="Baseline × re-gravações" hint="H1 · H6">
            <BaselineBlock baseline={view.baseline} />
          </Block>

          <Block title="Auditoria mensal" hint={view.audit.month ?? undefined} testId="audit-block">
            <AuditBlock audit={view.audit} />
          </Block>

          <Block title="Sessões recentes" testId="sessions-block">
            <RecentSessionsBlock sessions={view.recentSessions} />
          </Block>

          <Block title="Blocos sem dados" hint="sem invenção">
            <UnavailableBlock blocks={view.unavailable} />
          </Block>

          <p className="text-fl-hint text-fl-muted-4 font-mono uppercase">
            Gerado em {formatDateTimePt(view.generatedAt)} · {formatNumberPt(view.totals.sessions)}{' '}
            sessões · {formatNumberPt(view.totals.spokenWords)} palavras
          </p>
        </div>
      ) : null}
    </section>
  )
}

export default ProgressScreen
