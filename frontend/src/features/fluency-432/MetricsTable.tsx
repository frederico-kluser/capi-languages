'use client'

import { compareRounds, metricRows, type RoundMetrics } from './contract'
import type { ProtocolMode } from './protocol'

/**
 * Per-round metrics and the 4 → 3 → 2 comparison (ROADMAP §7 T5.3).
 *
 * Every number comes from the verbatim of the recorded delivery (T4.2 canonical
 * definitions, measured by the voice-engine flow). A round without evidence is
 * rendered as "aguardando verbatim" and its cells as "—": no zero, no estimate.
 */

export interface MetricsTableProps {
  rounds: readonly RoundMetrics[]
  mode: ProtocolMode
  title?: string
}

function roundLabel(round: RoundMetrics): string {
  const minutes = round.seconds > 0 ? round.seconds / 60 : 0
  const length = minutes > 0 ? `${minutes} min` : '—'
  return `Rodada ${round.round} (${length})`
}

function comparisonTitle(mode: ProtocolMode): string {
  return mode === 'full' ? 'Comparação 4 → 3 → 2' : 'Comparação 3 → 2 → 1'
}

function verdict(improved: boolean | null): string {
  if (improved === null) return 'sem dados'
  return improved ? 'melhor' : 'pior'
}

export function MetricsTable({ rounds, mode, title = 'Métricas por rodada' }: MetricsTableProps) {
  const ordered = [...rounds].sort((left, right) => left.round - right.round)
  const comparison = compareRounds(ordered)

  return (
    <section className="border-fl-border space-y-4 border-t pt-5" aria-label={title}>
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          {title}
        </h2>
        <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">verbatim T4.2</span>
      </div>

      {ordered.length === 0 ? (
        <p className="text-fl-caption text-fl-muted-2">
          Sem métricas recebidas ainda. Cada rodada aparece quando o verbatim do turno gravado chega.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <caption className="sr-only">
              WPM, MLR, fillers por 100 palavras e pausas longas de cada rodada
            </caption>
            <thead>
              <tr className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                <th scope="col" className="border-fl-border border-b px-2 py-2 font-normal">
                  Métrica
                </th>
                {ordered.map((round) => (
                  <th
                    key={round.round}
                    scope="col"
                    className="border-fl-border border-b px-2 py-2 text-right font-normal"
                  >
                    {roundLabel(round)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {metricRows(ordered[0]).map((row) => (
                <tr key={row.key}>
                  <th scope="row" className="text-fl-caption text-fl-fg-2 px-2 py-2 font-normal">
                    {row.label}
                  </th>
                  {ordered.map((round) => {
                    const value = metricRows(round).find((item) => item.key === row.key)?.value
                    return (
                      <td
                        key={round.round}
                        className="text-fl-caption text-fl-fg-2 px-2 py-2 text-right font-code"
                      >
                        {round.pending || value === null || value === undefined
                          ? '—'
                          : row.format(value)}
                      </td>
                    )
                  })}
                </tr>
              ))}
              <tr>
                <th scope="row" className="text-fl-caption text-fl-muted-2 px-2 py-2 font-normal">
                  Palavras
                </th>
                {ordered.map((round) => (
                  <td
                    key={round.round}
                    className="text-fl-caption text-fl-muted-2 px-2 py-2 text-right font-code"
                  >
                    {round.pending ? '—' : round.words}
                  </td>
                ))}
              </tr>
            </tbody>
          </table>
        </div>
      )}

      {ordered.some((round) => round.pending) ? (
        <p className="text-fl-caption text-fl-muted-2">Aguardando verbatim das rodadas com “—”.</p>
      ) : null}

      {comparison.length > 0 ? (
        <div className="space-y-2">
          <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
            {comparisonTitle(mode)}
          </h3>
          <ul className="space-y-1">
            {comparison.map((row) => (
              <li
                key={row.key}
                className="text-fl-caption text-fl-fg-2 flex flex-wrap items-baseline gap-x-2"
              >
                <span className="text-fl-muted-2">{row.label}:</span>
                <span className="font-code">
                  {row.first === null ? '—' : row.format(row.first)} →{' '}
                  {row.last === null ? '—' : row.format(row.last)}
                </span>
                <span className="text-fl-muted-3 font-mono text-fl-hint uppercase">
                  {row.delta === null
                    ? 'sem dados'
                    : `${row.delta > 0 ? '+' : ''}${row.format(row.delta)} ${verdict(
                        row.improved
                      )}`}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  )
}

export default MetricsTable
