'use client'

import { formatMetric, type ReportActivity } from './contract'

/**
 * Activities suggested for the session (ROADMAP §4.3, §7 T4.4).
 *
 * Each activity shows the Portuguese "por quê" written by the synthesizer and the
 * strand it trains; the learner never sees an unexplained task. The id is the
 * `ep.activities.id` that `POST /api/ext/activities/{id}/complete` (T7.1) will take,
 * so an activity created here is already actionable when that route lands.
 */

export interface ActivityListProps {
  activities: ReportActivity[]
}

const STRAND_LABEL: Record<string, string> = {
  input: 'Entrada',
  study: 'Estudo',
  fluency: 'Fluência',
  output: 'Produção',
}

export function ActivityList({ activities }: ActivityListProps) {
  if (activities.length === 0) return null
  return (
    <ul className="space-y-3">
      {activities.map((activity, index) => (
        <li
          key={activity.id ?? `${activity.type}:${index}`}
          className="border-fl-border border p-3"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-fl-caption text-fl-fg">{activity.title}</span>
            <span className="border-fl-border text-fl-hint text-fl-muted-2 border px-1.5 py-0.5 font-mono uppercase">
              {activity.type}
            </span>
            {activity.strand ? (
              <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                {STRAND_LABEL[activity.strand] ?? activity.strand}
              </span>
            ) : null}
            <span className="text-fl-hint text-fl-muted-3 ml-auto font-mono uppercase">
              {formatMetric(activity.estimatedMinutes)} min
            </span>
          </div>
          <p className="text-fl-caption text-fl-muted-0 mt-1">
            <span className="text-fl-muted-2 font-mono text-fl-hint uppercase">Por quê: </span>
            {activity.whyPt}
          </p>
        </li>
      ))}
    </ul>
  )
}

export default ActivityList
