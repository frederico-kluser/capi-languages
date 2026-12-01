/**
 * View model of the "Hoje" screen (ROADMAP §4.4, §7 T4.4).
 *
 * The screen shows four things: the review queue, the pending activities, the
 * weekly balance of the Four Strands (25/25/25/25) and the day streak. Each block
 * comes from a canonical route that belongs to another task, so every block is
 * optional: the loader tolerates a route that is not mounted yet (404/501) and the
 * screen says so instead of inventing numbers.
 *
 * * review queue → `GET /api/ext/reviews/due` (T3.2 · T4.3), cue-only by design;
 * * plan, strands, activities and streak → `GET /api/ext/plan/today` (T7.1).
 */

/** The four strands of §4.4, in plan order. */
export const STRANDS = ['input', 'study', 'fluency', 'output'] as const

export type Strand = (typeof STRANDS)[number]

export type StrandMinutes = Record<Strand, number>

export const STRAND_LABEL: Record<Strand, string> = {
  input: 'Entrada',
  study: 'Estudo',
  fluency: 'Fluência',
  output: 'Produção',
}

export interface QueueItem {
  id: string | null
  promptCue: string
  dueAt: string | null
}

export interface ReviewQueue {
  due: number
  items: QueueItem[]
  /** New cards the daily limit still allows, when the API reports it. */
  newAvailable: number | null
}

export interface TodayActivity {
  id: string | null
  type: string
  strand: string | null
  title: string
  whyPt: string
  estimatedMinutes: number
  status: string
}

export interface StrandWeek {
  /** Minutes actually spent per strand in the window the API reports. */
  minutes: StrandMinutes
  /** Target minutes per strand, as sent by the planner. */
  targets: StrandMinutes
  /** Allowed deviation of the weekly distribution, in percentage points. */
  tolerancePp: number | null
}

export interface DayStreak {
  currentDays: number
  bestDays: number | null
}

export interface TodaySnapshot {
  day: string | null
  reviewQueue: ReviewQueue | null
  activities: TodayActivity[] | null
  strands: StrandWeek | null
  streak: DayStreak | null
  /** Blocks whose route did not answer (kept visible, never faked). */
  unavailable: string[]
}

// --------------------------------------------------------------------------- //
// Wire shapes (see `backend/app/ext/api/plan.py` and `reviews.py`)
// --------------------------------------------------------------------------- //

export interface WireQueueItem {
  id?: string
  card_id?: string
  kind?: string
  prompt_cue?: string
  due_at?: string | null
}

export interface WireReviewQueue {
  items?: WireQueueItem[]
  cards?: WireQueueItem[]
  count?: number
  total?: number
  due?: number
  due_total?: number
  new_available?: number | null
  new_remaining?: number | null
}

export interface WireStrand {
  minutes?: number
  actual_minutes?: number
  target_minutes?: number
  share?: number
}

export interface WireActivity {
  id?: string
  activity_id?: string
  type?: string
  strand?: string | null
  title?: string
  why_pt?: string
  estimated_minutes?: number
  status?: string
}

export interface WireStreak {
  current_days?: number
  best_days?: number | null
}

export interface WirePlanToday {
  day?: string
  minutes?: number
  total_minutes?: number
  strands?: Partial<Record<Strand, WireStrand | number>> | null
  tolerance_pp?: number | null
  activities?: WireActivity[] | null
  streak?: WireStreak | number | null
}

// --------------------------------------------------------------------------- //
// Mappers
// --------------------------------------------------------------------------- //

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : []
}

function emptyStrands(): StrandMinutes {
  return { input: 0, study: 0, fluency: 0, output: 0 }
}

/**
 * `GET /reviews/due` (T4.3): the queue is cue-only, so `target_sentence` and
 * `reference_audio_url` never reach this screen. The counters come from
 * `due_total`/`new_remaining`; `count`/`total` are accepted as fallbacks so the
 * mapper keeps working if the queue header is simplified.
 */
export function mapReviewQueue(wire: WireReviewQueue | null | undefined): ReviewQueue {
  const items = asArray<WireQueueItem>(wire?.items ?? wire?.cards).map((item) => ({
    id: asString(item.id ?? item.card_id) || null,
    promptCue: asString(item.prompt_cue),
    dueAt: asString(item.due_at) || null,
  }))
  const candidates = [wire?.due_total, wire?.due, wire?.total, wire?.count]
  const due =
    candidates.find((value): value is number => typeof value === 'number') ?? items.length
  const newAvailable =
    typeof wire?.new_remaining === 'number'
      ? wire.new_remaining
      : typeof wire?.new_available === 'number'
        ? wire.new_available
        : null
  return {
    due,
    items,
    newAvailable,
  }
}

/**
 * `GET /plan/today`: preferences are taken from the payload, never hardcoded.
 * A strand may arrive as `{minutes, target_minutes}` or as a bare number.
 */
export function mapPlanToday(wire: WirePlanToday | null | undefined): {
  day: string | null
  strands: StrandWeek | null
  activities: TodayActivity[] | null
  streak: DayStreak | null
} {
  const planMinutes = asNumber(wire?.minutes ?? wire?.total_minutes, 0)
  const rawStrands = wire?.strands ?? null
  const minutes = emptyStrands()
  const targets = emptyStrands()
  let hasStrands = false
  for (const strand of STRANDS) {
    const raw = rawStrands ? rawStrands[strand] : undefined
    if (typeof raw === 'number') {
      hasStrands = true
      minutes[strand] = asNumber(raw)
      continue
    }
    if (!raw) continue
    hasStrands = true
    minutes[strand] = asNumber(raw.minutes ?? raw.actual_minutes)
    const share = typeof raw.share === 'number' ? raw.share : null
    targets[strand] =
      typeof raw.target_minutes === 'number'
        ? raw.target_minutes
        : share !== null
          ? share * planMinutes
          : 0
  }
  const strands: StrandWeek | null = hasStrands
    ? {
        minutes,
        targets: normaliseTargets(targets, planMinutes),
        tolerancePp: typeof wire?.tolerance_pp === 'number' ? wire.tolerance_pp : null,
      }
    : null

  const activities = Array.isArray(wire?.activities)
    ? asArray<WireActivity>(wire?.activities).map((activity) => ({
        id: asString(activity.id ?? activity.activity_id) || null,
        type: asString(activity.type),
        strand: asString(activity.strand ?? '') || null,
        title: asString(activity.title),
        whyPt: asString(activity.why_pt),
        estimatedMinutes: asNumber(activity.estimated_minutes, 5),
        status: asString(activity.status, 'pending'),
      }))
    : null

  const rawStreak = wire?.streak
  const streak: DayStreak | null =
    typeof rawStreak === 'number'
      ? { currentDays: rawStreak, bestDays: null }
      : rawStreak
        ? {
            currentDays: asNumber(rawStreak.current_days),
            bestDays:
              typeof rawStreak.best_days === 'number' ? rawStreak.best_days : null,
          }
        : null

  return {
    day: asString(wire?.day) || null,
    strands,
    activities,
    streak,
  }
}

/**
 * Fill the missing targets: the planner's numbers win; with none at all, the equal
 * split of the Four Strands (§4.4) scaled to the planned minutes — an equal weight is
 * the only assumption this screen makes, and it is not a hidden threshold.
 */
function normaliseTargets(targets: StrandMinutes, planMinutes: number): StrandMinutes {
  const filled = { ...targets }
  const total = STRANDS.reduce((sum, strand) => sum + Math.max(0, filled[strand]), 0)
  if (total > 0) return filled
  const equal = planMinutes > 0 ? planMinutes / STRANDS.length : 1
  for (const strand of STRANDS) filled[strand] = equal
  return filled
}

export interface StrandBalanceRow {
  strand: Strand
  label: string
  minutes: number
  targetMinutes: number
  /** Share of the week actually spent on the strand (0–100). */
  actualPct: number
  /** Share the plan asks for (0–100); 25 for each strand when balanced (§4.4). */
  targetPct: number
  /** `null` when the API did not report a tolerance. */
  onTarget: boolean | null
}

function sharePct(values: StrandMinutes, total: number, strand: Strand): number {
  if (total <= 0) return 100 / STRANDS.length
  return (values[strand] / total) * 100
}

/** Weekly balance of the Four Strands, ready to render. */
export function strandBalance(week: StrandWeek): StrandBalanceRow[] {
  const actualTotal = STRANDS.reduce((sum, strand) => sum + Math.max(0, week.minutes[strand]), 0)
  const targetTotal = STRANDS.reduce((sum, strand) => sum + Math.max(0, week.targets[strand]), 0)
  return STRANDS.map((strand) => {
    const actualPct = sharePct(week.minutes, actualTotal, strand)
    const targetPct = sharePct(week.targets, targetTotal, strand)
    return {
      strand,
      label: STRAND_LABEL[strand],
      minutes: Math.max(0, week.minutes[strand]),
      targetMinutes: Math.max(0, week.targets[strand]),
      actualPct,
      targetPct,
      onTarget:
        week.tolerancePp === null ? null : Math.abs(actualPct - targetPct) <= week.tolerancePp,
    }
  })
}

/** True when at least one block carries data. */
export function hasTodayData(snapshot: TodaySnapshot): boolean {
  return Boolean(
    snapshot.reviewQueue ||
      snapshot.strands ||
      snapshot.streak ||
      (snapshot.activities && snapshot.activities.length > 0)
  )
}

/** Pending activities only: the screen is a to-do, not a history. */
export function pendingActivities(snapshot: TodaySnapshot): TodayActivity[] {
  return (snapshot.activities ?? []).filter((activity) => activity.status === 'pending')
}

/** `YYYY-MM-DD…` → `dd/mm/aaaa` without a timezone (deterministic in tests). */
export function formatDay(value: string | null | undefined): string | null {
  if (!value) return null
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  return match ? `${match[3]}/${match[2]}/${match[1]}` : null
}

/** One decimal with the Portuguese separator; integers stay integers. */
export function formatNumber(value: number): string {
  if (!Number.isFinite(value)) return '—'
  if (Number.isInteger(value)) return String(value)
  return value.toFixed(1).replace('.', ',')
}
