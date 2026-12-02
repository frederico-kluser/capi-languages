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

/**
 * "Hoje" v2 (ROADMAP §7 T7.1) adds two blocks on top of v1, additively:
 *
 * * `plan` — the items of the day, in Four Strands order, each with its
 *   Portuguese "why in the plan" and its source (error node, activity, due cards,
 *   word bank or the §8 human-friction calendar);
 * * `adherence` — the weekly metric: real minutes per strand from the sessions
 *   already recorded, against the 25/25/25/25 target and the payload tolerance.
 *
 * When the backend has no plan yet both fields are absent and the screen renders
 * exactly the v1 blocks.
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

/** Label of the four strands for a wire value that may be unknown. */
export function strandLabel(value: string | null | undefined): string {
  if (!value) return ''
  return STRAND_LABEL[value as Strand] ?? value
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
  /** T7.1 daily plan; `null` when the backend has no plan for today. */
  plan: DailyPlanView | null
  /** T7.1 weekly adherence metric; `null` when the backend does not send it. */
  adherence: AdherenceView | null
  /** Blocks whose route did not answer (kept visible, never faked). */
  unavailable: string[]
}

// --------------------------------------------------------------------------- //
// "Hoje" v2 — the planned day and the weekly adherence (T7.1)
// --------------------------------------------------------------------------- //

/** How an item is practised: in the app, offline, or with a real human (§8). */
export type PlanMode = 'in_app' | 'offline' | 'human'

export const PLAN_MODE_LABEL: Record<PlanMode, string> = {
  in_app: 'no app',
  offline: 'fora do app',
  human: 'fricção humana',
}

/** Where the item came from, so the learner can follow the evidence link. */
export interface PlanSourceView {
  kind: string
  ref: string | null
  labelPt: string
}

export interface PlanItemView {
  id: string
  activityId: string | null
  activity: string
  strand: string
  key: string
  title: string
  whyPt: string
  minutes: number
  mode: PlanMode
  topic: string | null
  errorNodeId: string | null
  source: PlanSourceView
  /** `ep.activities.status` of the linked activity, when there is one. */
  status: string | null
}

export interface PlanBlockView {
  strand: Strand
  label: string
  minutes: number
  targetMinutes: number
  items: PlanItemView[]
}

export interface DailyPlanView {
  day: string | null
  minutes: number
  generatedAt: string | null
  /** `deterministic` (code only) or `llm` (Appendix A.5 chose/explained). */
  source: string
  tolerancePp: number | null
  /** Planned minutes per strand, in plan order. */
  budget: StrandMinutes
  targetMinutes: StrandMinutes
  items: PlanItemView[]
  /** The items grouped by strand, in protocol order, ready to render. */
  blocks: PlanBlockView[]
  inputs: {
    dueCards: number
    newCards: number
    dueWords: number
    newWords: number
    humanDay: boolean
  }
}

export interface AdherenceRowView {
  strand: Strand
  label: string
  minutes: number
  targetMinutes: number
  expectedMinutes: number
  actualPct: number
  targetPct: number
  onTarget: boolean
}

export interface AdherenceView {
  weekStart: string | null
  weekEnd: string | null
  totalMinutes: number
  targetMinutes: number
  expectedMinutes: number
  plannedMinutes: number
  tolerancePp: number | null
  daysElapsed: number
  onTarget: boolean
  /** Pace against the elapsed days (0–100), `null` when it cannot be computed. */
  adherencePct: number | null
  rows: AdherenceRowView[]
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
  plan_minutes?: number
  strands?: Partial<Record<Strand, WireStrand | number>> | null
  tolerance_pp?: number | null
  activities?: WireActivity[] | null
  streak?: WireStreak | number | null
  plan?: WirePlan | null
  adherence?: WireAdherence | null
}

export interface WirePlanSource {
  kind?: string
  ref?: string | null
  label_pt?: string
}

export interface WirePlanItem {
  id?: string
  slot_id?: string
  activity_id?: string | null
  type?: string
  activity?: string
  strand?: string
  key?: string
  title?: string
  why_pt?: string
  minutes?: number
  estimated_minutes?: number
  mode?: string
  topic?: string | null
  error_node_id?: string | null
  source?: WirePlanSource | null
  status?: string | null
}

export interface WirePlanBudget {
  minutes?: number
  share?: number
  target_minutes?: number
}

export interface WirePlan {
  day?: string
  minutes?: number
  total_minutes?: number
  generated_at?: string
  source?: string
  model?: string | null
  tolerance_pp?: number | null
  budget?: Partial<Record<Strand, WirePlanBudget>> | null
  items?: WirePlanItem[]
  inputs?: {
    due_cards?: number
    new_cards?: number
    due_words?: number
    new_words?: number
    human_day?: boolean
  } | null
}

export interface WireAdherenceStrand {
  minutes?: number
  target_minutes?: number
  expected_minutes?: number
  share?: number
  actual_pct?: number
  target_pct?: number
  on_target?: boolean
}

export interface WireAdherence {
  week_start?: string
  week_end?: string
  total_minutes?: number
  target_minutes?: number
  expected_minutes?: number
  planned_minutes?: number
  tolerance_pp?: number
  days_elapsed?: number
  on_target?: boolean
  adherence_pct?: number | null
  by_strand?: Partial<Record<Strand, WireAdherenceStrand>> | null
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
  plan: DailyPlanView | null
  adherence: AdherenceView | null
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
    plan: mapDailyPlan(wire?.plan ?? null),
    adherence: mapAdherence(wire?.adherence ?? null),
  }
}

/** `GET /plan/today` → the plan items grouped by strand, ready to render. */
export function mapDailyPlan(wire: WirePlan | null | undefined): DailyPlanView | null {
  if (!wire || !Array.isArray(wire.items)) return null
  const items = asArray<WirePlanItem>(wire.items).map((raw) => ({
    id: asString(raw.slot_id ?? raw.id),
    activityId: asString(raw.activity_id) || null,
    activity: asString(raw.activity ?? raw.type),
    strand: asString(raw.strand),
    key: asString(raw.key),
    title: asString(raw.title),
    whyPt: asString(raw.why_pt),
    minutes: asNumber(raw.minutes ?? raw.estimated_minutes, 5),
    mode: (asString(raw.mode, 'in_app') || 'in_app') as PlanMode,
    topic: asString(raw.topic) || null,
    errorNodeId: asString(raw.error_node_id) || null,
    source: {
      kind: asString(raw.source?.kind),
      ref: asString(raw.source?.ref) || null,
      labelPt: asString(raw.source?.label_pt),
    },
    status: asString(raw.status) || null,
  }))
  const budget = emptyStrands()
  const targets = emptyStrands()
  for (const strand of STRANDS) {
    const raw = wire.budget ? wire.budget[strand] : undefined
    if (!raw) continue
    budget[strand] = asNumber(raw.minutes)
    targets[strand] = asNumber(raw.target_minutes)
  }
  const blocks: PlanBlockView[] = STRANDS.map((strand) => {
    const strandItems = items.filter((item) => item.strand === strand)
    return {
      strand,
      label: STRAND_LABEL[strand],
      minutes: strandItems.reduce((sum, item) => sum + item.minutes, 0),
      targetMinutes: targets[strand] || budget[strand],
      items: strandItems,
    }
  })
  return {
    day: asString(wire.day) || null,
    minutes: asNumber(wire.minutes ?? wire.total_minutes, 0),
    generatedAt: asString(wire.generated_at) || null,
    source: asString(wire.source, 'deterministic'),
    tolerancePp: typeof wire.tolerance_pp === 'number' ? wire.tolerance_pp : null,
    budget,
    targetMinutes: targets,
    items,
    blocks,
    inputs: {
      dueCards: asNumber(wire.inputs?.due_cards),
      newCards: asNumber(wire.inputs?.new_cards),
      dueWords: asNumber(wire.inputs?.due_words),
      newWords: asNumber(wire.inputs?.new_words),
      humanDay: Boolean(wire.inputs?.human_day),
    },
  }
}

/** `GET /plan/today`.adherence → the weekly Four Strands metric, ready to render. */
export function mapAdherence(
  wire: WireAdherence | null | undefined
): AdherenceView | null {
  if (!wire || !wire.by_strand) return null
  const rows: AdherenceRowView[] = STRANDS.map((strand) => {
    const raw = wire.by_strand?.[strand]
    return {
      strand,
      label: STRAND_LABEL[strand],
      minutes: asNumber(raw?.minutes),
      targetMinutes: asNumber(raw?.target_minutes),
      expectedMinutes: asNumber(raw?.expected_minutes),
      actualPct: asNumber(raw?.actual_pct, 100 / STRANDS.length),
      targetPct: asNumber(raw?.target_pct, 100 / STRANDS.length),
      onTarget: raw?.on_target !== false,
    }
  })
  return {
    weekStart: asString(wire.week_start) || null,
    weekEnd: asString(wire.week_end) || null,
    totalMinutes: asNumber(wire.total_minutes),
    targetMinutes: asNumber(wire.target_minutes),
    expectedMinutes: asNumber(wire.expected_minutes),
    plannedMinutes: asNumber(wire.planned_minutes),
    tolerancePp: typeof wire.tolerance_pp === 'number' ? wire.tolerance_pp : null,
    daysElapsed: asNumber(wire.days_elapsed),
    onTarget: wire.on_target !== false,
    adherencePct:
      typeof wire.adherence_pct === 'number' ? wire.adherence_pct : null,
    rows,
  }
}

/** Activity ids that already belong to the plan (they are not "extra" pending). */
export function planActivityIds(plan: DailyPlanView | null): Set<string> {
  if (!plan) return new Set()
  return new Set(
    plan.items
      .map((item) => item.activityId)
      .filter((value): value is string => Boolean(value))
  )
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
