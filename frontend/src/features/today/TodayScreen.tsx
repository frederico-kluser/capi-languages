'use client'

import type { ReactNode } from 'react'
import { useToday, type TodayPorts } from './useToday'
import { StrandBar } from './StrandBar'
import { EpisodePlayer } from './episode'
import { AdherenceBlock, PlanBlock } from './PlanBlock'
import {
  STRAND_LABEL,
  formatDay,
  formatNumber,
  planActivityIds,
  pendingActivities,
  type DayStreak,
  type ReviewQueue,
  type Strand,
  type TodayActivity,
} from './contract'

/**
 * "Hoje" v1 (ROADMAP §4.4, §7 T4.4).
 *
 * Four blocks, all read from the backend: the review queue (cue-only, T4.3), the
 * pending activities, the weekly Four Strands bar and the day streak. The screen
 * has no other numbers: when a route is not mounted yet the block says
 * "indisponível" instead of showing a zero or an invented target.
 *
 * The plan itself is T7.1's — this screen only renders what `/plan/today` and
 * `/reviews/due` answer.
 */

export interface TodayScreenProps {
  ports?: TodayPorts
}

function Block({
  title,
  hint,
  children,
}: {
  title: string
  hint?: string
  children: ReactNode
}) {
  return (
    <article className="border-fl-border border p-3" aria-label={title}>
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

function Unavailable({ block }: { block: string }) {
  return (
    <p className="text-fl-caption text-fl-muted-3">
      {block}: ainda não disponível neste ambiente.
    </p>
  )
}

function StreakBlock({ streak }: { streak: DayStreak | null }) {
  if (!streak) return <Unavailable block="Sequência de dias" />
  return (
    <div className="flex flex-wrap items-baseline gap-x-2">
      <span className="font-code text-fl-fg text-2xl">{formatNumber(streak.currentDays)}</span>
      <span className="text-fl-caption text-fl-muted-2">
        {streak.currentDays === 1 ? 'dia seguido' : 'dias seguidos'}
      </span>
      {streak.bestDays !== null ? (
        <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
          recorde {formatNumber(streak.bestDays)}
        </span>
      ) : null}
    </div>
  )
}

function QueueBlock({ queue }: { queue: ReviewQueue | null }) {
  if (!queue) return <Unavailable block="Fila de revisão" />
  const shown = queue.items.slice(0, 5)
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-code text-fl-fg text-2xl">{formatNumber(queue.due)}</span>
        <span className="text-fl-caption text-fl-muted-2">
          {queue.due === 1 ? 'card vencido' : 'cards vencidos'}
        </span>
        {queue.newAvailable !== null ? (
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            {formatNumber(queue.newAvailable)} novos liberados hoje
          </span>
        ) : null}
      </div>
      {shown.length > 0 ? (
        <ul className="space-y-1">
          {shown.map((item, index) => (
            <li key={item.id ?? `${item.promptCue}:${index}`} className="text-fl-caption text-fl-fg-2">
              <span className="text-fl-muted-3 font-mono text-fl-hint">·</span> {item.promptCue}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-fl-caption text-fl-muted-2">Nenhum card vencido.</p>
      )}
      {queue.items.length > shown.length ? (
        <p className="text-fl-hint text-fl-muted-4 font-mono uppercase">
          +{queue.items.length - shown.length} na fila
        </p>
      ) : null}
    </div>
  )
}

function ActivitiesBlock({ activities }: { activities: TodayActivity[] }) {
  if (activities.length === 0) {
    return <p className="text-fl-caption text-fl-muted-2">Nenhuma atividade pendente.</p>
  }
  return (
    <ul className="space-y-2">
      {activities.map((activity, index) => (
        <li
          key={activity.id ?? `${activity.type}:${index}`}
          className="border-fl-border border-t pt-2 first:border-t-0 first:pt-0"
        >
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-fl-caption text-fl-fg">{activity.title}</span>
            <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
              {activity.strand
                ? (STRAND_LABEL[activity.strand as Strand] ?? activity.strand)
                : activity.type}
            </span>
            <span className="text-fl-hint text-fl-muted-3 ml-auto font-mono uppercase">
              {formatNumber(activity.estimatedMinutes)} min
            </span>
          </div>
          <p className="text-fl-caption text-fl-muted-0">{activity.whyPt}</p>
        </li>
      ))}
    </ul>
  )
}

export function TodayScreen({ ports }: TodayScreenProps) {
  const { state, reload, complete } = useToday(ports)
  const snapshot = state.snapshot
  const day = formatDay(snapshot?.day ?? null)
  const plannedIds = planActivityIds(snapshot?.plan ?? null)
  const pending = snapshot
    ? pendingActivities(snapshot).filter(
        (activity) => !activity.id || !plannedIds.has(activity.id)
      )
    : []
  const hasPlan = Boolean(snapshot?.plan)

  return (
    <section className="border-fl-border bg-fl-surface border p-6" aria-label="Hoje">
      <header className="border-fl-border mb-4 flex flex-wrap items-center gap-2 border-b pb-4">
        <span className="text-fl-label text-fl-muted-2">●</span>
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Hoje
        </span>
        {day ? (
          <span className="text-fl-label text-fl-muted-2 font-mono uppercase">{day}</span>
        ) : null}
        <button
          type="button"
          onClick={() => void reload()}
          disabled={state.status === 'loading'}
          className="border-fl-border ml-auto px-3 py-1 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50"
        >
          Recarregar
        </button>
      </header>

      {state.status === 'loading' || state.status === 'idle' ? (
        <div aria-busy="true" className="space-y-2">
          <p className="text-fl-caption text-fl-muted-2">Carregando o dia…</p>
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

      {state.status === 'empty' && snapshot ? (
        <div role="status" className="space-y-2">
          <p className="text-fl-caption text-fl-fg-2">Sem dados para hoje.</p>
          {snapshot.unavailable.length > 0 ? (
            <ul className="space-y-1">
              {snapshot.unavailable.map((block) => (
                <li key={block} className="text-fl-caption text-fl-muted-3">
                  {block}: ainda não disponível neste ambiente.
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {state.status === 'ready' && snapshot ? (
        <div className="space-y-3">
          <div className="grid gap-3 md:grid-cols-2">
            <Block title="Sequência de dias">
              <StreakBlock streak={snapshot.streak} />
            </Block>
            <Block title="Fila de revisão">
              <QueueBlock queue={snapshot.reviewQueue} />
            </Block>
          </div>

          {snapshot.strands ? (
            <StrandBar week={snapshot.strands} />
          ) : (
            <Block title="Quatro Pilares · semana">
              <Unavailable block="Quatro Pilares" />
            </Block>
          )}

          {/* T7.4: the daily audio episode has its own block and route. */}
          <EpisodePlayer />

          {snapshot.plan ? (
            <PlanBlock
              plan={snapshot.plan}
              onComplete={(activityId) => complete(activityId)}
            />
          ) : null}

          {snapshot.adherence ? <AdherenceBlock week={snapshot.adherence} /> : null}

          {hasPlan && pending.length === 0 ? null : (
            <Block title="Atividades pendentes" hint={`${pending.length}`}>
              <ActivitiesBlock activities={pending} />
            </Block>
          )}
        </div>
      ) : null}
    </section>
  )
}

export default TodayScreen
