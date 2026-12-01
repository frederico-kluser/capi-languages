'use client'

import { formatNumber, strandBalance, type StrandWeek } from './contract'

/**
 * Weekly balance of the Four Strands (ROADMAP §4.4, §7 T4.4).
 *
 * One bar split by the minutes actually spent in each strand, plus the target the
 * planner asked for. The targets come from the payload (`target_minutes` or
 * `share`), never from a constant in this file; when the API also reports
 * `tolerance_pp`, a strand outside it is flagged with plain text — no traffic-light
 * gamification.
 */

/** Four opacity steps of the identity accent — one per strand, monochrome. */
const SEGMENT_TONE = ['opacity-100', 'opacity-70', 'opacity-50', 'opacity-30']

export function StrandBar({ week }: { week: StrandWeek }) {
  const rows = strandBalance(week)
  const summary = rows
    .map((row) => `${row.label} ${Math.round(row.actualPct)}%`)
    .join(' · ')
  const targetLabel = rows.map((row) => `${Math.round(row.targetPct)}%`).join('/')

  return (
    <section className="border-fl-border border p-3" aria-label="Quatro Pilares da semana">
      <div className="mb-2 flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Quatro Pilares · semana
        </h2>
        <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
          meta {targetLabel}
          {week.tolerancePp !== null ? ` · tolerância ±${formatNumber(week.tolerancePp)} pp` : ''}
        </span>
      </div>

      <div
        role="img"
        aria-label={`Distribuição da semana: ${summary}`}
        className="border-fl-border bg-fl-surface-2 flex h-3 w-full overflow-hidden border"
      >
        {rows.map((row, index) => (
          <span
            key={row.strand}
            className={`bg-fl-accent ${SEGMENT_TONE[index % SEGMENT_TONE.length]}`}
            style={{ width: `${row.actualPct}%` }}
          />
        ))}
      </div>

      <ul className="mt-2 space-y-1">
        {rows.map((row) => (
          <li
            key={row.strand}
            className="text-fl-caption flex flex-wrap items-baseline gap-x-2 gap-y-0.5"
          >
            <span className="text-fl-muted-2 w-20">{row.label}</span>
            <span className="font-code text-fl-fg">
              {formatNumber(row.minutes)}/{formatNumber(row.targetMinutes)} min
            </span>
            <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
              {Math.round(row.actualPct)}%
            </span>
            {row.onTarget === false ? (
              <span className="text-fl-hint text-fl-warning font-mono uppercase">fora da meta</span>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  )
}

export default StrandBar
