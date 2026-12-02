import { apiFetch } from '@/lib/api'
import {
  mapPlanToday,
  mapReviewQueue,
  type TodaySnapshot,
  type WirePlanToday,
  type WireReviewQueue,
} from './contract'

/**
 * Data loading of the "Hoje" screen (ROADMAP §4.4, §3.7, §7 T4.4).
 *
 * Two canonical routes feed the four blocks of the screen. Both belong to other
 * tasks and may not be mounted yet, so a `404`/`501` degrades that block with an
 * explicit reason — the screen never shows a fabricated number. Any other failure
 * (network, 5xx) propagates and becomes the error state.
 */

export const EXT_PLAN_TODAY_PATH = '/api/ext/plan/today'
export const EXT_REVIEWS_DUE_PATH = '/api/ext/reviews/due'

/** `POST /api/ext/activities/{id}/complete` (T7.1). */
export function EXT_ACTIVITY_COMPLETE_PATH(activityId: string): string {
  return `/api/ext/activities/${activityId}/complete`
}

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

export class TodayError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'TodayError'
    this.status = status
  }
}

export const QUEUE_BLOCK = 'Fila de revisão'
export const PLAN_BLOCK = 'Plano do dia'

export interface SectionResult<T> {
  value: T | null
  reason: string | null
}

async function readError(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown }
    if (typeof payload.detail === 'string' && payload.detail) return payload.detail
  } catch {
    // Body is not JSON: fall through to the status text.
  }
  return response.statusText || `HTTP ${response.status}`
}

async function readSection<T>(
  fetcher: Fetcher,
  path: string,
  map: (body: unknown) => T
): Promise<SectionResult<T>> {
  const response = await fetcher(path, { credentials: 'include' })
  if (response.status === 404 || response.status === 501) {
    return { value: null, reason: 'ainda não disponível' }
  }
  if (!response.ok) {
    throw new TodayError(await readError(response), response.status)
  }
  return { value: map(await response.json()), reason: null }
}

/** Compose the four blocks of "Hoje" from their canonical routes. */
export async function loadToday(fetcher: Fetcher = apiFetch): Promise<TodaySnapshot> {
  const [queue, plan] = await Promise.all([
    readSection(fetcher, EXT_REVIEWS_DUE_PATH, (body) => mapReviewQueue(body as WireReviewQueue)),
    readSection(fetcher, EXT_PLAN_TODAY_PATH, (body) => mapPlanToday(body as WirePlanToday)),
  ])
  const unavailable: string[] = []
  if (!queue.value) unavailable.push(QUEUE_BLOCK)
  if (!plan.value) unavailable.push(PLAN_BLOCK)
  return {
    day: plan.value?.day ?? null,
    reviewQueue: queue.value,
    activities: plan.value?.activities ?? null,
    strands: plan.value?.strands ?? null,
    streak: plan.value?.streak ?? null,
    plan: plan.value?.plan ?? null,
    adherence: plan.value?.adherence ?? null,
    unavailable,
  }
}

/**
 * Complete one activity of the plan (T7.1 acceptance: the day is a to-do, not a
 * report). Real minutes are optional: when reported they feed the adherence
 * instead of the plan's estimate.
 */
export async function completeActivity(
  activityId: string,
  minutesSpent?: number,
  fetcher: Fetcher = apiFetch
): Promise<void> {
  const body = minutesSpent === undefined ? {} : { minutes_spent: minutesSpent }
  const response = await fetcher(EXT_ACTIVITY_COMPLETE_PATH(activityId), {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    throw new TodayError(await readError(response), response.status)
  }
}
