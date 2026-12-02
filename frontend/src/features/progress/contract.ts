/**
 * View model of the evolution panel (ROADMAP §7 T8.2, §3.7 `GET /progress`).
 *
 * The screen is a **single read model**: the backend recomputes every series
 * from the `ep` evidence (weekly snapshots, review logs, planner minutes,
 * telemetry, word logs) and this module only maps the wire shape to camelCase
 * and derives presentation values. Nothing here fabricates a number: an absent
 * measurement stays `null` and the block says so.
 *
 * Sections (all of them visible, never a vanity dashboard):
 *
 * * weekly series — WPM, MLR, fillers/100, PB→EN interference and CEFR bands;
 * * what changed — improvements **and** regressions with the same weight;
 * * Confidence Trend — moving average of 5 sentences (EchoWise, MIT);
 * * FSRS load — due now, seven-day forecast and real vs target retention;
 * * word bank — mastery tiers over time, T4.6 records and the ranking link;
 * * baseline (H1) × re-recordings (H6) with audio and measured metrics;
 * * monthly multimodal audit — the fusion text stored in `fusion_audit_md`;
 * * recent sessions with their latest insights.
 */

/** One week of the backend series (`GET /progress`). */
export interface WireWeekPoint {
  week_start: string
  has_data: boolean
  source: string | null
  sessions: number
  spoken_words: number
  cefr: {
    pron: string | null
    fluency: string | null
    grammar: string | null
    vocab: string | null
    coherence: string | null
  }
  fluency: {
    wpm: number | null
    mean_length_run: number | null
    filler_rate_per_100w: number | null
  }
  interference_index: number | null
  fsrs: { reviews: number; retention: number | null; target: number | null }
  cost: {
    cost_usd: number
    cost_brl_per_hour: number | null
    speaking_minutes: number
  }
  pillars: Record<string, number>
}

export interface WireDelta {
  metric: string
  label_pt: string
  unit: string | null
  before: number | null
  after: number | null
  change: number | null
  direction: string
}

export interface WireChanges {
  from_week: string | null
  to_week: string | null
  improved: WireDelta[]
  worsened: WireDelta[]
  stable: WireDelta[]
  summary_pt: string[]
}

export interface WireConfidenceTrend {
  window: number
  available: boolean
  points: { at: string; value: number; sentences: number }[]
  note_pt: string
}

export interface WireFsrs {
  due_now_spoken: number
  due_now_words: number
  new_words: number
  reviews: number
  retention: number | null
  target_retention: number
  forecast: { day: string; spoken_cards: number; words: number }[]
}

export interface WireWords {
  counts: Record<string, number>
  history: {
    week_start: string
    mastered: number
    consolidating: number
    learning: number
    new: number
  }[]
  records: {
    sessions: number
    words_correct: number
    minutes_played: number
    words_per_minute: number | null
    best_streak: number
    median_rt_ms: number | null
  }
  ranking_href: string
  note_pt: string
}

export interface WireBaselineSample {
  label: string
  cycle: string
  session_id: string
  captured_at: string | null
  audio_url: string | null
  metrics: {
    words: number
    wpm: number | null
    mean_length_run: number | null
    filler_rate_per_100w: number | null
    long_pauses: number
    duration_seconds: number
  }
}

export interface WireBaseline {
  available: boolean
  samples: WireBaselineSample[]
  hint_pt: string
}

export interface WireAudit {
  available: boolean
  month: string | null
  snapshot_week_start: string | null
  fusion_audit_md: string | null
  hint_pt: string
}

export interface WireRecentSession {
  session_id: string
  kind: string
  scenario: string | null
  started_at: string | null
  ended_at: string | null
  learner_turns: number
  spoken_words: number
  wpm: number | null
  mean_length_run: number | null
  filler_rate_per_100w: number | null
  insights_summary_pt: string | null
  next_session_focus: string[]
}

export interface WireStrandAdherence {
  minutes: number
  target_minutes: number
  expected_minutes: number
  share: number
  actual_pct: number
  target_pct: number
  on_target: boolean
}

export interface WireAdherence {
  week_start: string
  week_end: string
  total_minutes: number
  target_minutes: number
  expected_minutes: number
  planned_minutes: number
  tolerance_pp: number
  days_elapsed: number
  on_target: boolean
  adherence_pct: number | null
  by_strand: Record<string, WireStrandAdherence>
}

export interface WireProgress {
  generated_at: string
  window: {
    weeks: number
    from_week: string
    to_week: string
    confidence_window: number
  }
  weeks: WireWeekPoint[]
  latest_week: WireWeekPoint | null
  changes: WireChanges
  confidence_trend: WireConfidenceTrend
  fsrs: WireFsrs
  words: WireWords
  baseline: WireBaseline
  audit: WireAudit
  recent_sessions: WireRecentSession[]
  adherence: WireAdherence | null
  totals: {
    weeks: number
    sessions: number
    spoken_words: number
    reviews: number
    cost_usd: number
    cost_brl_per_hour: number | null
    practice_minutes: number
  }
  unavailable: string[]
}

// --------------------------------------------------------------------------- //
// View model
// --------------------------------------------------------------------------- //
export const STRANDS = ['input', 'study', 'fluency', 'output'] as const
export type Strand = (typeof STRANDS)[number]

export const STRAND_LABEL: Record<Strand, string> = {
  input: 'Entrada',
  study: 'Estudo',
  fluency: 'Fluência',
  output: 'Produção',
}

export const CEFR_CRITERIA = [
  ['pron', 'Pronúncia'],
  ['fluency', 'Fluência'],
  ['grammar', 'Gramática'],
  ['vocab', 'Vocabulário'],
  ['coherence', 'Coerência'],
] as const

export type CefrCriterion = (typeof CEFR_CRITERIA)[number][0]

export interface CefrBands {
  pron: string | null
  fluency: string | null
  grammar: string | null
  vocab: string | null
  coherence: string | null
}

export interface WeekPoint {
  weekStart: string
  hasData: boolean
  source: string | null
  sessions: number
  spokenWords: number
  cefr: CefrBands
  wpm: number | null
  mlr: number | null
  fillerRate: number | null
  interferenceIndex: number | null
  reviews: number
  retention: number | null
  retentionTarget: number | null
  costUsd: number
  costBrlPerHour: number | null
  speakingMinutes: number
  pillars: Record<Strand, number>
}

export interface Delta {
  metric: string
  labelPt: string
  unit: string | null
  before: number | null
  after: number | null
  change: number | null
  direction: 'improved' | 'worsened' | 'stable' | 'unknown'
}

export interface Changes {
  fromWeek: string | null
  toWeek: string | null
  improved: Delta[]
  worsened: Delta[]
  stable: Delta[]
  summaryPt: string[]
}

export interface ConfidencePoint {
  at: string
  value: number
  sentences: number
}

export interface ConfidenceTrend {
  window: number
  available: boolean
  points: ConfidencePoint[]
  notePt: string
}

export interface ForecastDay {
  day: string
  spokenCards: number
  words: number
}

export interface FsrsLoad {
  dueNowSpoken: number
  dueNowWords: number
  newWords: number
  reviews: number
  retention: number | null
  targetRetention: number
  forecast: ForecastDay[]
}

export interface WordTierPoint {
  weekStart: string
  mastered: number
  consolidating: number
  learning: number
  new: number
}

export interface WordRecords {
  sessions: number
  wordsCorrect: number
  minutesPlayed: number
  wordsPerMinute: number | null
  bestStreak: number
  medianRtMs: number | null
}

export interface Words {
  counts: Record<string, number>
  history: WordTierPoint[]
  records: WordRecords
  rankingHref: string
  notePt: string
}

export interface BaselineSample {
  label: string
  cycle: 'baseline' | 'recheck'
  sessionId: string
  capturedAt: string | null
  audioUrl: string | null
  words: number
  wpm: number | null
  mlr: number | null
  fillerRate: number | null
  longPauses: number
  durationSeconds: number
}

export interface Baseline {
  available: boolean
  samples: BaselineSample[]
  hintPt: string
}

export interface MonthlyAudit {
  available: boolean
  month: string | null
  snapshotWeekStart: string | null
  fusionAuditMd: string | null
  hintPt: string
}

export interface RecentSession {
  sessionId: string
  kind: string
  scenario: string | null
  startedAt: string | null
  endedAt: string | null
  learnerTurns: number
  spokenWords: number
  wpm: number | null
  mlr: number | null
  fillerRate: number | null
  insightsSummaryPt: string | null
  nextSessionFocus: string[]
}

export interface StrandAdherence {
  minutes: number
  targetMinutes: number
  expectedMinutes: number
  share: number
  actualPct: number
  targetPct: number
  onTarget: boolean
}

export interface Adherence {
  weekStart: string
  weekEnd: string
  totalMinutes: number
  targetMinutes: number
  expectedMinutes: number
  tolerancePp: number
  daysElapsed: number
  onTarget: boolean
  adherencePct: number | null
  byStrand: Record<string, StrandAdherence>
}

export interface ProgressTotals {
  weeks: number
  sessions: number
  spokenWords: number
  reviews: number
  costUsd: number
  costBrlPerHour: number | null
  practiceMinutes: number
}

export interface ProgressView {
  generatedAt: string
  window: {
    weeks: number
    fromWeek: string
    toWeek: string
    confidenceWindow: number
  }
  weeks: WeekPoint[]
  latestWeek: WeekPoint | null
  changes: Changes
  confidenceTrend: ConfidenceTrend
  fsrs: FsrsLoad
  words: Words
  baseline: Baseline
  audit: MonthlyAudit
  recentSessions: RecentSession[]
  adherence: Adherence | null
  totals: ProgressTotals
  unavailable: string[]
}

// --------------------------------------------------------------------------- //
// Mappers
// --------------------------------------------------------------------------- //
function toNumber(value: number | null | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function toDirection(value: string | undefined): Delta['direction'] {
  return value === 'improved' || value === 'worsened' || value === 'stable'
    ? value
    : 'unknown'
}

function mapWeek(point: WireWeekPoint): WeekPoint {
  const pillars = { input: 0, study: 0, fluency: 0, output: 0 }
  for (const strand of STRANDS) {
    pillars[strand] = toNumber(point.pillars?.[strand]) ?? 0
  }
  return {
    weekStart: point.week_start,
    hasData: Boolean(point.has_data),
    source: point.source,
    sessions: Number(point.sessions ?? 0),
    spokenWords: Number(point.spoken_words ?? 0),
    cefr: {
      pron: point.cefr?.pron ?? null,
      fluency: point.cefr?.fluency ?? null,
      grammar: point.cefr?.grammar ?? null,
      vocab: point.cefr?.vocab ?? null,
      coherence: point.cefr?.coherence ?? null,
    },
    wpm: toNumber(point.fluency?.wpm),
    mlr: toNumber(point.fluency?.mean_length_run),
    fillerRate: toNumber(point.fluency?.filler_rate_per_100w),
    interferenceIndex: toNumber(point.interference_index),
    reviews: Number(point.fsrs?.reviews ?? 0),
    retention: toNumber(point.fsrs?.retention),
    retentionTarget: toNumber(point.fsrs?.target),
    costUsd: Number(point.cost?.cost_usd ?? 0),
    costBrlPerHour: toNumber(point.cost?.cost_brl_per_hour),
    speakingMinutes: Number(point.cost?.speaking_minutes ?? 0),
    pillars,
  }
}

function mapDelta(delta: WireDelta): Delta {
  return {
    metric: delta.metric,
    labelPt: delta.label_pt,
    unit: delta.unit,
    before: toNumber(delta.before),
    after: toNumber(delta.after),
    change: toNumber(delta.change),
    direction: toDirection(delta.direction),
  }
}

function mapAdherence(wire: WireAdherence | null): Adherence | null {
  if (!wire) return null
  const byStrand: Record<string, StrandAdherence> = {}
  for (const [strand, value] of Object.entries(wire.by_strand ?? {})) {
    byStrand[strand] = {
      minutes: Number(value.minutes ?? 0),
      targetMinutes: Number(value.target_minutes ?? 0),
      expectedMinutes: Number(value.expected_minutes ?? 0),
      share: Number(value.share ?? 0),
      actualPct: Number(value.actual_pct ?? 0),
      targetPct: Number(value.target_pct ?? 0),
      onTarget: Boolean(value.on_target),
    }
  }
  return {
    weekStart: wire.week_start,
    weekEnd: wire.week_end,
    totalMinutes: Number(wire.total_minutes ?? 0),
    targetMinutes: Number(wire.target_minutes ?? 0),
    expectedMinutes: Number(wire.expected_minutes ?? 0),
    tolerancePp: Number(wire.tolerance_pp ?? 0),
    daysElapsed: Number(wire.days_elapsed ?? 0),
    onTarget: Boolean(wire.on_target),
    adherencePct: toNumber(wire.adherence_pct),
    byStrand,
  }
}

/** Map the wire payload of `GET /progress` to the view model. */
export function mapProgress(wire: WireProgress): ProgressView {
  return {
    generatedAt: wire.generated_at,
    window: {
      weeks: Number(wire.window?.weeks ?? 0),
      fromWeek: wire.window?.from_week ?? '',
      toWeek: wire.window?.to_week ?? '',
      confidenceWindow: Number(wire.window?.confidence_window ?? 5),
    },
    weeks: (wire.weeks ?? []).map(mapWeek),
    latestWeek: wire.latest_week ? mapWeek(wire.latest_week) : null,
    changes: {
      fromWeek: wire.changes?.from_week ?? null,
      toWeek: wire.changes?.to_week ?? null,
      improved: (wire.changes?.improved ?? []).map(mapDelta),
      worsened: (wire.changes?.worsened ?? []).map(mapDelta),
      stable: (wire.changes?.stable ?? []).map(mapDelta),
      summaryPt: [...(wire.changes?.summary_pt ?? [])],
    },
    confidenceTrend: {
      window: Number(wire.confidence_trend?.window ?? 5),
      available: Boolean(wire.confidence_trend?.available),
      points: (wire.confidence_trend?.points ?? []).map((point) => ({
        at: point.at,
        value: Number(point.value ?? 0),
        sentences: Number(point.sentences ?? 0),
      })),
      notePt: wire.confidence_trend?.note_pt ?? '',
    },
    fsrs: {
      dueNowSpoken: Number(wire.fsrs?.due_now_spoken ?? 0),
      dueNowWords: Number(wire.fsrs?.due_now_words ?? 0),
      newWords: Number(wire.fsrs?.new_words ?? 0),
      reviews: Number(wire.fsrs?.reviews ?? 0),
      retention: toNumber(wire.fsrs?.retention),
      targetRetention: Number(wire.fsrs?.target_retention ?? 0.9),
      forecast: (wire.fsrs?.forecast ?? []).map((day) => ({
        day: day.day,
        spokenCards: Number(day.spoken_cards ?? 0),
        words: Number(day.words ?? 0),
      })),
    },
    words: {
      counts: { ...(wire.words?.counts ?? {}) },
      history: (wire.words?.history ?? []).map((point) => ({
        weekStart: point.week_start,
        mastered: Number(point.mastered ?? 0),
        consolidating: Number(point.consolidating ?? 0),
        learning: Number(point.learning ?? 0),
        new: Number(point.new ?? 0),
      })),
      records: {
        sessions: Number(wire.words?.records?.sessions ?? 0),
        wordsCorrect: Number(wire.words?.records?.words_correct ?? 0),
        minutesPlayed: Number(wire.words?.records?.minutes_played ?? 0),
        wordsPerMinute: toNumber(wire.words?.records?.words_per_minute),
        bestStreak: Number(wire.words?.records?.best_streak ?? 0),
        medianRtMs: toNumber(wire.words?.records?.median_rt_ms),
      },
      rankingHref: wire.words?.ranking_href ?? '/words/ranking',
      notePt: wire.words?.note_pt ?? '',
    },
    baseline: {
      available: Boolean(wire.baseline?.available),
      samples: (wire.baseline?.samples ?? []).map((sample) => ({
        label: sample.label,
        cycle: sample.cycle === 'recheck' ? 'recheck' : 'baseline',
        sessionId: sample.session_id,
        capturedAt: sample.captured_at,
        audioUrl: sample.audio_url,
        words: Number(sample.metrics?.words ?? 0),
        wpm: toNumber(sample.metrics?.wpm),
        mlr: toNumber(sample.metrics?.mean_length_run),
        fillerRate: toNumber(sample.metrics?.filler_rate_per_100w),
        longPauses: Number(sample.metrics?.long_pauses ?? 0),
        durationSeconds: Number(sample.metrics?.duration_seconds ?? 0),
      })),
      hintPt: wire.baseline?.hint_pt ?? '',
    },
    audit: {
      available: Boolean(wire.audit?.available),
      month: wire.audit?.month ?? null,
      snapshotWeekStart: wire.audit?.snapshot_week_start ?? null,
      fusionAuditMd: wire.audit?.fusion_audit_md ?? null,
      hintPt: wire.audit?.hint_pt ?? '',
    },
    recentSessions: (wire.recent_sessions ?? []).map((session) => ({
      sessionId: session.session_id,
      kind: session.kind,
      scenario: session.scenario,
      startedAt: session.started_at,
      endedAt: session.ended_at,
      learnerTurns: Number(session.learner_turns ?? 0),
      spokenWords: Number(session.spoken_words ?? 0),
      wpm: toNumber(session.wpm),
      mlr: toNumber(session.mean_length_run),
      fillerRate: toNumber(session.filler_rate_per_100w),
      insightsSummaryPt: session.insights_summary_pt ?? null,
      nextSessionFocus: [...(session.next_session_focus ?? [])],
    })),
    adherence: mapAdherence(wire.adherence),
    totals: {
      weeks: Number(wire.totals?.weeks ?? 0),
      sessions: Number(wire.totals?.sessions ?? 0),
      spokenWords: Number(wire.totals?.spoken_words ?? 0),
      reviews: Number(wire.totals?.reviews ?? 0),
      costUsd: Number(wire.totals?.cost_usd ?? 0),
      costBrlPerHour: toNumber(wire.totals?.cost_brl_per_hour),
      practiceMinutes: Number(wire.totals?.practice_minutes ?? 0),
    },
    unavailable: [...(wire.unavailable ?? [])],
  }
}

/** True when at least one block has evidence (the screen's empty-state gate). */
export function hasProgressData(view: ProgressView | null): boolean {
  if (!view) return false
  return Boolean(
    view.latestWeek ||
      view.confidenceTrend.available ||
      view.baseline.available ||
      view.audit.available ||
      view.recentSessions.length > 0 ||
      view.words.history.length > 0 ||
      Object.values(view.words.counts).some((count) => count > 0)
  )
}

// --------------------------------------------------------------------------- //
// Presentation helpers (pure, unit-tested)
// --------------------------------------------------------------------------- //
export function formatNumberPt(value: number | null | undefined, digits = 0): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return value.toLocaleString('pt-BR', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

export function formatPercentPt(value: number | null | undefined, digits = 0): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return `${formatNumberPt(value * 100, digits)}%`
}

export function formatUsd(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return `US$ ${value.toFixed(2)}`
}

export function formatBrl(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return `R$ ${value.toFixed(2)}`
}

export function formatWeek(iso: string | null | undefined): string {
  if (!iso) return '—'
  const [year, month, day] = iso.split('-')
  if (!year || !month || !day) return iso
  return `${day}/${month}/${year.slice(2)}`
}

export function formatDateTimePt(iso: string | null | undefined): string {
  if (!iso) return '—'
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return iso
  return parsed.toLocaleString('pt-BR', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function formatSecondsPt(seconds: number | null | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds)) return '—'
  if (seconds < 60) return `${formatNumberPt(seconds, 1)} s`
  const minutes = Math.floor(seconds / 60)
  const rest = Math.round(seconds % 60)
  return `${minutes} min ${rest} s`
}

export function cycleLabel(cycle: BaselineSample['cycle']): string {
  return cycle === 'baseline' ? 'H1 · baseline' : 'H6 · re-gravação'
}

export function directionLabel(direction: Delta['direction']): string {
  switch (direction) {
    case 'improved':
      return 'melhorou'
    case 'worsened':
      return 'piorou'
    case 'stable':
      return 'estável'
    default:
      return 'sem dado'
  }
}

export function deltaChangeText(delta: Delta): string {
  if (delta.change === null) return 'sem dado comparável'
  const before = formatNumberPt(delta.before, 1)
  const after = formatNumberPt(delta.after, 1)
  const change = formatNumberPt(delta.change, 1)
  const sign = delta.change > 0 ? '+' : ''
  return `${before} → ${after} (${sign}${change})`
}

/** Series of one measured metric, ready for the SVG chart (null = no data). */
export function metricSeries(
  weeks: WeekPoint[],
  pick: (week: WeekPoint) => number | null
): { weekStart: string; value: number | null }[] {
  return weeks.map((week) => ({ weekStart: week.weekStart, value: pick(week) }))
}

/** The latest week with data (the charts show it as the current reading). */
export function latestMeasured(
  weeks: WeekPoint[],
  pick: (week: WeekPoint) => number | null
): number | null {
  for (let index = weeks.length - 1; index >= 0; index -= 1) {
    const week = weeks[index]
    if (!week || !week.hasData) continue
    const value = pick(week)
    if (value !== null) return value
  }
  return null
}

/** Latest value plus the value of the previous week that has it (chart hint). */
export function previousMeasured(
  weeks: WeekPoint[],
  pick: (week: WeekPoint) => number | null
): number | null {
  let seen = false
  for (let index = weeks.length - 1; index >= 0; index -= 1) {
    const week = weeks[index]
    if (!week || !week.hasData) continue
    const value = pick(week)
    if (value === null) continue
    if (seen) return value
    seen = true
  }
  return null
}

/** Share of a strand in the week (0 when the week has no minutes). */
export function pillarShare(pillars: Record<Strand, number>, strand: Strand): number {
  const total = STRANDS.reduce((sum, key) => sum + (pillars[key] ?? 0), 0)
  if (total <= 0) return 0
  return (pillars[strand] ?? 0) / total
}

/** The word tiers of one week as an ordered list (Dominada first, §4.5). */
export function tierEntries(point: WordTierPoint): { tier: string; label: string; count: number }[] {
  return [
    { tier: 'mastered', label: 'Dominada', count: point.mastered },
    { tier: 'consolidating', label: 'Consolidando', count: point.consolidating },
    { tier: 'learning', label: 'Aprendendo', count: point.learning },
    { tier: 'new', label: 'Nova', count: point.new },
  ]
}

/** Sorted tier counters of the current bank (contract order, zeros kept). */
export function tierCounts(counts: Record<string, number>): { tier: string; label: string; count: number }[] {
  const labels: Record<string, string> = {
    mastered: 'Dominada',
    consolidating: 'Consolidando',
    learning: 'Aprendendo',
    new: 'Nova',
  }
  return ['mastered', 'consolidating', 'learning', 'new'].map((tier) => ({
    tier,
    label: labels[tier] ?? tier,
    count: Number(counts[tier] ?? 0),
  }))
}
