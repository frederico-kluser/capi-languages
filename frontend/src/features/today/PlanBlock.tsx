'use client'

import { useState } from 'react'
import {
  formatDay,
  formatNumber,
  PLAN_MODE_LABEL,
  type AdherenceView,
  type DailyPlanView,
  type PlanItemView,
} from './contract'

/**
 * "Plano do dia" (ROADMAP §7 T7.1, v2).
 *
 * The day in Four Strands order. Every item shows its minutes, its title, the
 * Portuguese "why it is in the plan" and its source (error node, pending activity,
 * due cards, word bank or the §8 human calendar). Items linked to an
 * `ep.activities` row can be completed from here — the completion closes the loop
 * with the adherence of the week.
 *
 * The component renders only what the payload says: no target, no minute and no
 * "why" is invented in the browser.
 */

export interface PlanBlockProps {
  plan: DailyPlanView
  onComplete?: (activityId: string, minutesSpent?: number) => Promise<void>
}

function SourceTag({ item }: { item: PlanItemView }) {
  return (
    <p className="text-fl-hint text-fl-muted-4 mt-0.5 font-mono uppercase">
      {item.source.labelPt ? `origem: ${item.source.labelPt}` : 'origem: protocolo'}
      {item.source.ref ? ` · ${item.source.ref}` : ''}
    </p>
  )
}

function PlanItemRow({
  item,
  busy,
  onComplete,
}: {
  item: PlanItemView
  busy: boolean
  onComplete?: PlanBlockProps['onComplete']
}) {
  const done = item.status === 'done'
  return (
    <li className="border-fl-border border-t pt-2 first:border-t-0 first:pt-0">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="font-code text-fl-fg">{formatNumber(item.minutes)} min</span>
        <span className="text-fl-caption text-fl-fg">{item.title}</span>
        {item.mode !== 'in_app' ? (
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            {PLAN_MODE_LABEL[item.mode] ?? item.mode}
          </span>
        ) : null}
        {done ? (
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">feito</span>
        ) : null}
        {item.activityId && onComplete && !done ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => void onComplete(item.activityId as string)}
            className="border-fl-border ml-auto px-2 py-0.5 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50"
          >
            Concluir
          </button>
        ) : null}
      </div>
      <p className="text-fl-caption text-fl-muted-0">{item.whyPt}</p>
      <SourceTag item={item} />
    </li>
  )
}

export function PlanBlock({ plan, onComplete }: PlanBlockProps) {
  const [busyId, setBusyId] = useState<string | null>(null)
  const day = formatDay(plan.day)
  const humanDay = plan.inputs.humanDay
  const inputs = [
    plan.inputs.dueCards > 0 ? `${formatNumber(plan.inputs.dueCards)} cards vencidos` : null,
    plan.inputs.dueWords > 0
      ? `${formatNumber(plan.inputs.dueWords)} palavras vencidas`
      : null,
    plan.inputs.newWords > 0 ? `${formatNumber(plan.inputs.newWords)} palavras novas` : null,
  ].filter((value): value is string => Boolean(value))

  const complete = async (activityId: string) => {
    if (!onComplete) return
    setBusyId(activityId)
    try {
      await onComplete(activityId)
    } finally {
      setBusyId(null)
    }
  }

  return (
    <section className="border-fl-border border p-3" aria-label="Plano do dia">
      <div className="mb-2 flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Plano do dia
        </h2>
        <span className="font-code text-fl-fg">{formatNumber(plan.minutes)} min</span>
        {day ? (
          <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">{day}</span>
        ) : null}
        <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
          {plan.source === 'llm' ? 'escolhido pela A.5' : 'gerado pelo código'}
        </span>
        {humanDay ? (
          <span className="text-fl-hint text-fl-muted-2 font-mono uppercase">
            dia de fricção humana
          </span>
        ) : null}
        {inputs.length > 0 ? (
          <span className="text-fl-hint text-fl-muted-4">
            {inputs.join(' · ')}
          </span>
        ) : null}
      </div>

      <div className="space-y-3">
        {plan.blocks.map((block) => (
          <div key={block.strand} aria-label={`Pilar ${block.label}`}>
            <div className="flex flex-wrap items-baseline gap-x-2">
              <h3 className="text-fl-label text-fl-muted-2">{block.label}</h3>
              <span className="font-code text-fl-caption text-fl-fg">
                {formatNumber(block.minutes)} min
              </span>
              {block.targetMinutes > 0 ? (
                <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
                  meta {formatNumber(block.targetMinutes)} min
                </span>
              ) : null}
            </div>
            {block.items.length > 0 ? (
              <ul className="mt-1 space-y-2">
                {block.items.map((item) => (
                  <PlanItemRow
                    key={item.id}
                    item={item}
                    busy={busyId === item.activityId}
                    onComplete={onComplete ? complete : undefined}
                  />
                ))}
              </ul>
            ) : (
              <p className="text-fl-caption text-fl-muted-3">
                Nenhuma atividade planejada para este pilar hoje.
              </p>
            )}
          </div>
        ))}
      </div>
    </section>
  )
}

/**
 * "Aderência da semana" (ROADMAP §7 T7.1).
 *
 * Real minutes per strand against the weekly target and the payload tolerance.
 * The pace (`adherence_pct`) compares the recorded minutes with the days that have
 * already elapsed, so a Monday morning does not look like a failed week.
 */
export function AdherenceBlock({ week }: { week: AdherenceView }) {
  const start = formatDay(week.weekStart)
  const end = formatDay(week.weekEnd)
  return (
    <section className="border-fl-border border p-3" aria-label="Aderência da semana">
      <div className="mb-2 flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Aderência da semana
        </h2>
        {start && end ? (
          <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
            {start}–{end}
          </span>
        ) : null}
        {week.adherencePct !== null ? (
          <span className="font-code text-fl-fg">
            {formatNumber(week.adherencePct)}% do ritmo
          </span>
        ) : null}
        <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
          {week.onTarget ? 'distribuição na meta' : 'distribuição fora da meta'}
        </span>
        {week.tolerancePp !== null ? (
          <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
            tolerância ±{formatNumber(week.tolerancePp)} pp
          </span>
        ) : null}
      </div>

      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-code text-fl-fg text-2xl">
          {formatNumber(week.totalMinutes)}
        </span>
        <span className="text-fl-caption text-fl-muted-2">
          min gravados de {formatNumber(week.expectedMinutes)} esperados em{' '}
          {formatNumber(week.daysElapsed)} dia(s)
        </span>
      </div>

      <ul className="mt-2 space-y-1">
        {week.rows.map((row) => (
          <li
            key={row.strand}
            className="text-fl-caption flex flex-wrap items-baseline gap-x-2 gap-y-0.5"
          >
            <span className="text-fl-muted-2 w-20">{row.label}</span>
            <span className="font-code text-fl-fg">
              {formatNumber(row.minutes)}/{formatNumber(row.targetMinutes)} min
            </span>
            <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
              {formatNumber(row.actualPct)}%
            </span>
            {row.onTarget ? null : (
              <span className="text-fl-hint text-fl-warning font-mono uppercase">
                fora da meta
              </span>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}

export default PlanBlock
