'use client'

import type { ReactNode } from 'react'
import {
  CEFR_CRITERIA,
  STRANDS,
  STRAND_LABEL,
  cycleLabel,
  deltaChangeText,
  formatBrl,
  formatDateTimePt,
  formatNumberPt,
  formatPercentPt,
  formatSecondsPt,
  formatWeek,
  metricSeries,
  pillarShare,
  tierCounts,
  tierEntries,
  type Adherence,
  type Baseline,
  type Changes,
  type ConfidenceTrend,
  type FsrsLoad,
  type MonthlyAudit,
  type ProgressTotals,
  type RecentSession,
  type WeekPoint,
  type Words,
} from './contract'
import { CEFR_LEVELS, lineSegments, scaleY, seriesSummary, valueExtent, xPositions } from './chart'

/**
 * Blocks of the evolution panel (ROADMAP §7 T8.2).
 *
 * Every block is factual and dependency-free: SVG/CSS charts (no chart library
 * is installed), a text summary for accessibility, and an explicit "sem dados"
 * when the evidence does not exist. No gamification, no praise.
 */

export interface BlockProps {
  title: string
  hint?: string
  children: ReactNode
  testId?: string
}

export function Block({ title, hint, children, testId }: BlockProps) {
  return (
    <article
      className="border-fl-border bg-fl-surface border p-3"
      aria-label={title}
      data-testid={testId}
    >
      <div className="mb-2 flex flex-wrap items-baseline gap-x-2">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          {title}
        </h2>
        {hint ? (
          <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">{hint}</span>
        ) : null}
      </div>
      {children}
    </article>
  )
}

function EmptyLine({ children }: { children: ReactNode }) {
  return <p className="text-fl-caption text-fl-muted-3">{children}</p>
}

export interface MetricChartProps {
  title: string
  weeks: WeekPoint[]
  pick: (week: WeekPoint) => number | null
  format?: (value: number) => string
  unit?: string | null
  testId?: string
}

const CHART_WIDTH = 320
const CHART_HEIGHT = 64

/** One weekly series as a dependency-free SVG line (null = no data that week). */
export function MetricChart({ title, weeks, pick, format = (value) => formatNumberPt(value, 1), unit, testId }: MetricChartProps) {
  const series = metricSeries(weeks, pick)
  const values = series.map((point) => point.value)
  const segments = lineSegments(values, CHART_WIDTH, CHART_HEIGHT, { top: 6, bottom: 6 })
  const extent = valueExtent(values)
  const xs = xPositions(values.length, CHART_WIDTH, {})
  const measured = values
    .map((value, index) => ({ value, index }))
    .filter((item): item is { value: number; index: number } => item.value !== null)
  const latest = measured[measured.length - 1]
  const previous = measured[measured.length - 2]
  const summary = seriesSummary(title, values, unit ?? null, format)
  return (
    <figure className="min-w-0" data-testid={testId}>
      <figcaption className="text-fl-caption text-fl-muted-1 flex flex-wrap items-baseline gap-x-2">
        <span>{title}</span>
        <span className="text-fl-fg font-code ml-auto text-sm">
          {latest ? format(latest.value) : '—'}
        </span>
      </figcaption>
      <svg
        role="img"
        aria-label={summary}
        viewBox={`0 0 ${String(CHART_WIDTH)} ${String(CHART_HEIGHT)}`}
        preserveAspectRatio="none"
        className="text-fl-accent mt-1 h-16 w-full"
      >
        <title>{summary}</title>
        {segments.map((segment, index) => (
          <polyline
            key={`${title}-${String(index)}`}
            points={segment}
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        ))}
        {latest ? (
          <circle
            cx={xs[latest.index] ?? 0}
            cy={scaleY(latest.value, extent, CHART_HEIGHT, { top: 6, bottom: 6 })}
            r="2.5"
            fill="currentColor"
          />
        ) : null}
      </svg>
      <p className="text-fl-hint text-fl-muted-3 font-mono uppercase">
        {previous
          ? `anterior ${format(previous.value)} · ${String(series.length)} semanas`
          : latest
            ? `${String(series.length)} semanas`
            : 'sem medição nesta janela'}
      </p>
    </figure>
  )
}

export interface ChangesBlockProps {
  changes: Changes
}

/** What improved and what worsened, side by side with the same weight. */
export function ChangesBlock({ changes }: ChangesBlockProps) {
  return (
    <div className="space-y-2" data-testid="changes">
      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <h3 className="text-fl-hint text-fl-muted-3 font-mono uppercase">Melhorou</h3>
          <ul className="mt-1 space-y-1" data-testid="changes-improved">
            {changes.improved.length === 0 ? (
              <li className="text-fl-caption text-fl-muted-3">Nada melhorou na comparação.</li>
            ) : (
              changes.improved.map((delta) => (
                <li key={delta.metric} className="text-fl-caption text-fl-fg-2">
                  <span>{delta.labelPt}</span>{' '}
                  <span className="text-fl-muted-2 font-mono text-fl-hint">
                    {deltaChangeText(delta)}
                  </span>
                </li>
              ))
            )}
          </ul>
        </div>
        <div>
          <h3 className="text-fl-hint text-fl-muted-3 font-mono uppercase">Piorou</h3>
          <ul className="mt-1 space-y-1" data-testid="changes-worsened">
            {changes.worsened.length === 0 ? (
              <li className="text-fl-caption text-fl-muted-3">Nada piorou na comparação.</li>
            ) : (
              changes.worsened.map((delta) => (
                <li key={delta.metric} className="text-fl-caption text-fl-fg-2">
                  <span>{delta.labelPt}</span>{' '}
                  <span className="text-fl-muted-2 font-mono text-fl-hint">
                    {deltaChangeText(delta)}
                  </span>
                </li>
              ))
            )}
          </ul>
        </div>
      </div>
      {changes.summaryPt.length > 0 ? (
        <ul className="space-y-1">
          {changes.summaryPt.map((line) => (
            <li key={line} className="text-fl-caption text-fl-muted-2">
              {line}
            </li>
          ))}
        </ul>
      ) : null}
      {changes.stable.length > 0 ? (
        <p className="text-fl-hint text-fl-muted-4 font-mono uppercase">
          {String(changes.stable.length)} métrica(s) estável(is) dentro da tolerância
        </p>
      ) : null}
    </div>
  )
}

/** The five CEFR sub-scores, week over week (T7.2's snapshots). */
export function CefrTimeline({ weeks }: { weeks: WeekPoint[] }) {
  const shown = weeks.slice(-8)
  if (shown.length === 0) return <EmptyLine>Sem snapshots semanais nesta janela.</EmptyLine>
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left" data-testid="cefr-timeline">
        <caption className="text-fl-caption text-fl-muted-3 mb-1 text-left">
          Sub-scores CEFR por semana (ep.cefr_snapshots).
        </caption>
        <thead>
          <tr>
            <th scope="col" className="text-fl-hint text-fl-muted-3 font-mono uppercase">
              eixo
            </th>
            {shown.map((week) => (
              <th
                key={week.weekStart}
                scope="col"
                className="text-fl-hint text-fl-muted-3 px-1 font-mono uppercase"
              >
                {formatWeek(week.weekStart)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {CEFR_CRITERIA.map(([criterion, label]) => (
            <tr key={criterion} className="border-fl-border border-t">
              <th scope="row" className="text-fl-caption text-fl-muted-1 pr-2 font-normal">
                {label}
              </th>
              {shown.map((week) => {
                const band = week.cefr[criterion]
                const level = band ? CEFR_LEVELS.indexOf(band as (typeof CEFR_LEVELS)[number]) : -1
                return (
                  <td
                    key={`${criterion}-${week.weekStart}`}
                    className="text-fl-caption text-fl-fg px-1 font-code"
                    title={band ? `${label}: ${band} (nível ${String(level)})` : `${label}: sem dado`}
                  >
                    {band ?? '—'}
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** Confidence Trend: moving average of the last N sentences (EchoWise, MIT). */
export function ConfidenceTrendBlock({ trend }: { trend: ConfidenceTrend }) {
  const values = trend.points.map((point) => point.value)
  const segments = lineSegments(values, CHART_WIDTH, CHART_HEIGHT, { top: 6, bottom: 6 })
  const latest = values[values.length - 1]
  const summary = `Confidence Trend: média móvel de ${String(trend.window)} frases, último valor ${formatPercentPt(latest, 0)}.`
  return (
    <div data-testid="confidence-trend">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="text-fl-fg font-code text-sm">{formatPercentPt(latest, 0)}</span>
        <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
          média móvel de {String(trend.window)} frases
        </span>
      </div>
      <svg
        role="img"
        aria-label={summary}
        viewBox={`0 0 ${String(CHART_WIDTH)} ${String(CHART_HEIGHT)}`}
        preserveAspectRatio="none"
        className="text-fl-accent mt-1 h-16 w-full"
      >
        <title>{summary}</title>
        {segments.map((segment, index) => (
          <polyline
            key={`trend-${String(index)}`}
            points={segment}
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
          />
        ))}
      </svg>
      <p className="text-fl-hint text-fl-muted-3">{trend.notePt}</p>
    </div>
  )
}

/** Time per pillar of the latest week plus the current adherence metric. */
export function PillarsBlock({ weeks, adherence }: { weeks: WeekPoint[]; adherence: Adherence | null }) {
  const latest = [...weeks].reverse().find((week) => week.hasData) ?? null
  if (!latest) return <EmptyLine>Sem minutos por pilar nesta janela.</EmptyLine>
  return (
    <div className="space-y-2" data-testid="pillars">
      {STRANDS.map((strand) => {
        const minutes = latest.pillars[strand] ?? 0
        const share = pillarShare(latest.pillars, strand)
        return (
          <div key={strand} className="space-y-1">
            <div className="text-fl-caption text-fl-muted-1 flex items-baseline justify-between gap-2">
              <span>{STRAND_LABEL[strand]}</span>
              <span className="font-code text-fl-muted-2">
                {formatNumberPt(minutes, 1)} min · {formatPercentPt(share, 0)}
              </span>
            </div>
            <div className="bg-fl-border h-1.5" role="progressbar" aria-label={STRAND_LABEL[strand]} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share * 100)}>
              <div className="bg-fl-accent h-full" style={{ width: `${String(Math.round(share * 100))}%` }} />
            </div>
          </div>
        )
      })}
      {adherence ? (
        <p className="text-fl-caption text-fl-muted-2">
          Semana de {formatWeek(adherence.weekStart)}: {formatNumberPt(adherence.totalMinutes, 1)} min
          de {formatNumberPt(adherence.targetMinutes, 0)} ·{' '}
          {adherence.onTarget ? 'dentro da tolerância' : 'fora da tolerância'} (±
          {formatNumberPt(adherence.tolerancePp, 0)} p.p.)
        </p>
      ) : (
        <EmptyLine>Aderência semanal indisponível.</EmptyLine>
      )}
    </div>
  )
}

/** FSRS load: due now, forecast and real vs target retention. */
export function FsrsBlock({ fsrs }: { fsrs: FsrsLoad }) {
  const maxForecast = Math.max(1, ...fsrs.forecast.map((day) => day.spokenCards + day.words))
  return (
    <div className="space-y-2" data-testid="fsrs">
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        <span className="text-fl-caption text-fl-muted-1">
          <span className="text-fl-fg font-code text-base">{formatNumberPt(fsrs.dueNowSpoken)}</span>{' '}
          cards devidos
        </span>
        <span className="text-fl-caption text-fl-muted-1">
          <span className="text-fl-fg font-code text-base">{formatNumberPt(fsrs.dueNowWords)}</span>{' '}
          palavras devidas · {formatNumberPt(fsrs.newWords)} novas
        </span>
      </div>
      <div className="space-y-1">
        <div className="text-fl-caption text-fl-muted-1 flex justify-between gap-2">
          <span>Retenção real</span>
          <span className="font-code">
            {formatPercentPt(fsrs.retention, 0)} / alvo {formatPercentPt(fsrs.targetRetention, 0)}
          </span>
        </div>
        <div className="bg-fl-border h-1.5" role="progressbar" aria-label="Retenção real" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((fsrs.retention ?? 0) * 100)}>
          <div
            className="bg-fl-accent h-full"
            style={{ width: `${String(Math.round((fsrs.retention ?? 0) * 100))}%` }}
          />
        </div>
      </div>
      <ul className="space-y-1">
        {fsrs.forecast.map((day) => {
          const total = day.spokenCards + day.words
          return (
            <li key={day.day} className="flex items-center gap-2">
              <span className="text-fl-hint text-fl-muted-3 w-12 font-mono uppercase">
                {formatWeek(day.day).slice(0, 5)}
              </span>
              <span className="bg-fl-border h-1.5 flex-1">
                <span
                  className="bg-fl-accent block h-full"
                  style={{ width: `${String(Math.round((total / maxForecast) * 100))}%` }}
                />
              </span>
              <span className="text-fl-hint text-fl-muted-2 w-8 text-right font-code">
                {formatNumberPt(total)}
              </span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** Word-bank mastery over time, T4.6 records and the ranking link. */
export function WordsBlock({ words }: { words: Words }) {
  return (
    <div className="space-y-3" data-testid="words">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {tierCounts(words.counts).map((tier) => (
          <div key={tier.tier} className="border-fl-border border p-2">
            <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">{tier.label}</span>
            <div className="text-fl-fg font-code text-xl" data-testid={`count-${tier.tier}`}>
              {formatNumberPt(tier.count)}
            </div>
          </div>
        ))}
      </div>
      {words.history.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left" data-testid="word-tiers">
            <caption className="text-fl-caption text-fl-muted-3 mb-1 text-left">
              Faixas do banco por semana (replay FSRS-6 dos logs).
            </caption>
            <thead>
              <tr>
                <th scope="col" className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                  semana
                </th>
                {['Dominada', 'Consolidando', 'Aprendendo', 'Nova'].map((label) => (
                  <th key={label} scope="col" className="text-fl-hint text-fl-muted-3 px-1 font-mono uppercase">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {words.history.slice(-8).map((point) => (
                <tr key={point.weekStart} className="border-fl-border border-t">
                  <th scope="row" className="text-fl-caption text-fl-muted-2 font-normal">
                    {formatWeek(point.weekStart)}
                  </th>
                  {tierEntries(point).map((tier) => (
                    <td key={tier.tier} className="text-fl-caption text-fl-fg px-1 font-code">
                      {formatNumberPt(tier.count)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyLine>Ainda não há banco de palavras com revisões para reconstruir as faixas.</EmptyLine>
      )}
      <p className="text-fl-caption text-fl-muted-2">
        Recordes: {formatNumberPt(words.records.wordsCorrect)} acertos em{' '}
        {formatNumberPt(words.records.minutesPlayed, 1)} min · maior sequência{' '}
        {formatNumberPt(words.records.bestStreak)} · RT mediano{' '}
        {words.records.medianRtMs === null
          ? '—'
          : `${formatNumberPt(words.records.medianRtMs / 1000, 2)} s`}
      </p>
      <a className="text-fl-caption text-fl-accent underline" href={words.rankingHref}>
        Ver o ranking de palavras aprendidas
      </a>
      <p className="text-fl-hint text-fl-muted-4">{words.notePt}</p>
    </div>
  )
}

/** Baseline (H1) vs re-recordings (H6): audio and measured metrics. */
export function BaselineBlock({ baseline }: { baseline: Baseline }) {
  if (!baseline.available) {
    return <EmptyLine>{baseline.hintPt}</EmptyLine>
  }
  return (
    <div className="space-y-2" data-testid="baseline">
      <div className="grid gap-2 md:grid-cols-2">
        {baseline.samples.map((sample) => (
          <div key={sample.sessionId} className="border-fl-border border p-2" data-testid={`baseline-${sample.cycle}`}>
            <div className="flex flex-wrap items-baseline gap-x-2">
              <span className="text-fl-label text-fl-muted-2 font-mono uppercase">
                {cycleLabel(sample.cycle)}
              </span>
              <span className="text-fl-hint text-fl-muted-4 font-mono">
                {formatDateTimePt(sample.capturedAt)}
              </span>
            </div>
            <p className="text-fl-caption text-fl-fg-2 mt-1">{sample.label}</p>
            {sample.audioUrl ? (
              <audio className="mt-1 w-full" controls preload="none" src={sample.audioUrl}>
                áudio da amostra
              </audio>
            ) : (
              <p className="text-fl-hint text-fl-muted-3">sem áudio armazenado</p>
            )}
            <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-fl-caption">
              <dt className="text-fl-muted-3">WPM</dt>
              <dd className="text-fl-fg font-code">{formatNumberPt(sample.wpm, 1)}</dd>
              <dt className="text-fl-muted-3">MLR</dt>
              <dd className="text-fl-fg font-code">{formatNumberPt(sample.mlr, 1)}</dd>
              <dt className="text-fl-muted-3">Muletas/100</dt>
              <dd className="text-fl-fg font-code">{formatNumberPt(sample.fillerRate, 1)}</dd>
              <dt className="text-fl-muted-3">Pausas longas</dt>
              <dd className="text-fl-fg font-code">{formatNumberPt(sample.longPauses)}</dd>
              <dt className="text-fl-muted-3">Palavras</dt>
              <dd className="text-fl-fg font-code">{formatNumberPt(sample.words)}</dd>
              <dt className="text-fl-muted-3">Duração</dt>
              <dd className="text-fl-fg font-code">{formatSecondsPt(sample.durationSeconds)}</dd>
            </dl>
          </div>
        ))}
      </div>
      <p className="text-fl-hint text-fl-muted-4">{baseline.hintPt}</p>
    </div>
  )
}

/** The monthly multimodal audit stored in `fusion_audit_md` (data, not docs). */
export function AuditBlock({ audit }: { audit: MonthlyAudit }) {
  if (!audit.available || !audit.fusionAuditMd) {
    return <EmptyLine>{audit.hintPt}</EmptyLine>
  }
  return (
    <div className="space-y-2" data-testid="audit">
      <p className="text-fl-caption text-fl-muted-1">
        Mês auditado: <span className="font-code">{audit.month ?? '—'}</span> · painel A.6 + juiz
      </p>
      <pre className="border-fl-border bg-fl-surface-2 text-fl-caption text-fl-fg-2 max-h-72 overflow-auto border p-2 whitespace-pre-wrap" data-testid="audit-text">
        {audit.fusionAuditMd}
      </pre>
    </div>
  )
}

/** Latest sessions with the insights of the T6.3 synthesizer. */
export function RecentSessionsBlock({ sessions }: { sessions: RecentSession[] }) {
  if (sessions.length === 0) return <EmptyLine>Sem sessões nesta janela.</EmptyLine>
  return (
    <ul className="space-y-2" data-testid="recent-sessions">
      {sessions.map((session) => (
        <li key={session.sessionId} className="border-fl-border border-t pt-2 first:border-t-0 first:pt-0">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-fl-caption text-fl-fg">{session.kind}</span>
            <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
              {formatDateTimePt(session.startedAt)}
            </span>
            <span className="text-fl-hint text-fl-muted-4 ml-auto font-mono">
              {formatNumberPt(session.spokenWords)} palavras · {formatNumberPt(session.wpm, 1)} WPM
            </span>
          </div>
          {session.insightsSummaryPt ? (
            <p className="text-fl-caption text-fl-muted-1 mt-1">{session.insightsSummaryPt}</p>
          ) : null}
          {session.nextSessionFocus.length > 0 ? (
            <ul className="mt-1 space-y-0.5">
              {session.nextSessionFocus.map((focus) => (
                <li key={focus} className="text-fl-caption text-fl-muted-2">
                  · {focus}
                </li>
              ))}
            </ul>
          ) : null}
        </li>
      ))}
    </ul>
  )
}

/** Header numbers of the window (factual totals, no score). */
export function TotalsRow({ totals }: { totals: ProgressTotals }) {
  return (
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5" data-testid="totals">
      <div className="border-fl-border border p-2">
        <dt className="text-fl-hint text-fl-muted-3 font-mono uppercase">Sessões</dt>
        <dd className="text-fl-fg font-code text-lg">{formatNumberPt(totals.sessions)}</dd>
      </div>
      <div className="border-fl-border border p-2">
        <dt className="text-fl-hint text-fl-muted-3 font-mono uppercase">Palavras faladas</dt>
        <dd className="text-fl-fg font-code text-lg">{formatNumberPt(totals.spokenWords)}</dd>
      </div>
      <div className="border-fl-border border p-2">
        <dt className="text-fl-hint text-fl-muted-3 font-mono uppercase">Revisões FSRS</dt>
        <dd className="text-fl-fg font-code text-lg">{formatNumberPt(totals.reviews)}</dd>
      </div>
      <div className="border-fl-border border p-2">
        <dt className="text-fl-hint text-fl-muted-3 font-mono uppercase">Custo R$/h</dt>
        <dd className="text-fl-fg font-code text-lg">
          {formatBrl(totals.costBrlPerHour)} <span className="text-fl-hint text-fl-muted-3">/h</span>
        </dd>
      </div>
      <div className="border-fl-border border p-2">
        <dt className="text-fl-hint text-fl-muted-3 font-mono uppercase">Prática</dt>
        <dd className="text-fl-fg font-code text-lg">
          {formatNumberPt(totals.practiceMinutes, 0)} min
        </dd>
      </div>
    </dl>
  )
}

/** The blocks the backend flagged as unavailable, shown instead of faked data. */
export function UnavailableBlock({ blocks }: { blocks: string[] }) {
  if (blocks.length === 0) return null
  return (
    <ul className="space-y-1" data-testid="unavailable">
      {blocks.map((blockName) => (
        <li key={blockName} className="text-fl-caption text-fl-muted-3">
          {blockName}: ainda sem dados nesta janela.
        </li>
      ))}
    </ul>
  )
}

/** Cost of the window per week (BRL per speaking hour), for the cost chart. */
export function costSummary(weeks: WeekPoint[]): string {
  const latest = [...weeks].reverse().find((week) => week.costBrlPerHour !== null)
  if (!latest || latest.costBrlPerHour === null) return 'Sem custo medido por hora de fala.'
  return `Último custo medido: ${formatBrl(latest.costBrlPerHour)} por hora de fala · US$ ${latest.costUsd.toFixed(2)} na semana.`
}
