/**
 * Wire contract of the 4/3/2 screen (ROADMAP §7 T5.3, §3.7).
 *
 * The per-round metrics are computed by the voice-engine flow from the verbatim
 * of each recorded delivery (the canonical definitions of T4.2) and reach the
 * browser on the room data channel, topic `ep.432`. The payloads are snake_case
 * (they cross the Python boundary); `mapRound` and `compareRounds` turn them into
 * the view model the table renders, so the component never reads wire fields.
 */

import type { ProtocolMode, RoundNumber } from './protocol'

/** One round as the voice-engine publishes it (`event: "round"`). */
export interface WireRoundMetrics {
  round: number
  seconds?: number
  angle?: string
  listener_pt?: string
  turn_index?: number | null
  verbatim_pending?: boolean
  metrics?: {
    wpm?: number | null
    mean_length_run?: number | null
    fillers_per_100_words?: number | null
    long_pause_count?: number | null
    words?: number | null
    articulation_rate?: number | null
  }
}

/** One correction of the between-rounds feedback (`event: "corrections"`). */
export interface WireCorrection {
  quote?: string
  question?: string
  taxonomy?: string
}

export interface WireCorrections {
  event?: string
  corrections?: WireCorrection[]
  skipped?: boolean
}

/** The summary the flow publishes at the end (`event: "summary"`). */
export interface WireFlowSummary {
  kind?: string
  mode?: ProtocolMode
  topic?: string
  angles?: string[]
  chunks?: string[]
  rounds?: WireRoundMetrics[]
  corrections?: WireCorrection[]
  self_assessment?: { scores?: Record<string, number>; mean?: number } | null
  engine?: string
  engine_reason?: string
}

/** Any message of the room data topic `ep.432`. */
export interface WireFlowMessage {
  event?: string
  kind?: string
  session_id?: string
  round?: number
  metrics?: WireRoundMetrics['metrics']
  verbatim_pending?: boolean
  turn_index?: number | null
  corrections?: WireCorrection[]
  skipped?: boolean
  timer?: {
    round?: number
    total_s?: number
    elapsed_s?: number
    remaining_s?: number
    progress?: number
  } | null
  self_assessment?: { scores?: Record<string, number>; mean?: number } | null
}

export interface RoundMetrics {
  round: RoundNumber
  seconds: number
  angle: string
  listenerPt: string
  turnIndex: number | null
  pending: boolean
  words: number
  wpm: number | null
  meanLengthRun: number | null
  fillersPer100Words: number | null
  longPauseCount: number | null
}

export interface CorrectionView {
  quote: string
  question: string
  taxonomy: string
}

export interface MetricRow {
  key: 'wpm' | 'meanLengthRun' | 'fillersPer100Words' | 'longPauses'
  label: string
  value: number | null
  format: (value: number) => string
}

export interface ComparisonRow {
  key: MetricRow['key']
  label: string
  first: number | null
  last: number | null
  delta: number | null
  higherIsBetter: boolean
  /** `true` = the last delivery is better, `false` = worse, `null` = no data. */
  improved: boolean | null
  format: (value: number) => string
}

/** Table order and labels of the per-round metrics (§7 T5.3). */
export const METRIC_ROWS: readonly {
  key: MetricRow['key']
  label: string
  decimals: number
}[] = [
  { key: 'wpm', label: 'Palavras por minuto (WPM)', decimals: 1 },
  { key: 'meanLengthRun', label: 'MLR (palavras por fala)', decimals: 2 },
  { key: 'fillersPer100Words', label: 'Fillers por 100 palavras', decimals: 1 },
  { key: 'longPauses', label: 'Pausas longas (> 1 s)', decimals: 0 },
]

/** Metrics that get better when they go down (the comparison must know it). */
const LOWER_IS_BETTER: Readonly<Record<MetricRow['key'], boolean>> = {
  wpm: false,
  meanLengthRun: false,
  fillersPer100Words: true,
  longPauses: true,
}

export function formatMetric(value: number | null, decimals: number): string {
  if (value === null || !Number.isFinite(value)) return '—'
  return value.toFixed(decimals)
}

function asNumber(value: unknown): number | null {
  const number = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(number) ? number : null
}

function asRound(value: number): RoundNumber {
  if (value === 2) return 2
  if (value === 3) return 3
  return 1
}

/** Map one `event: "round"` payload into the table row of that delivery. */
export function mapRound(
  wire: WireRoundMetrics | null | undefined,
  fallback: { round?: RoundNumber; seconds?: number; angle?: string } = {}
): RoundMetrics {
  const metrics = wire?.metrics ?? {}
  const round = asRound(Number(wire?.round ?? fallback.round ?? 1))
  return {
    round,
    seconds: asNumber(wire?.seconds) ?? fallback.seconds ?? 0,
    angle: String(wire?.angle ?? fallback.angle ?? ''),
    listenerPt: String(wire?.listener_pt ?? ''),
    turnIndex: asNumber(wire?.turn_index ?? null),
    pending: Boolean(wire?.verbatim_pending),
    words: asNumber(metrics.words) ?? 0,
    wpm: asNumber(metrics.wpm),
    meanLengthRun: asNumber(metrics.mean_length_run),
    fillersPer100Words: asNumber(metrics.fillers_per_100_words),
    longPauseCount: asNumber(metrics.long_pause_count),
  }
}

/** Map one `event: "corrections"` payload (the 2–3 self-repair prompts). */
export function mapCorrections(
  wire: WireCorrections | null | undefined
): CorrectionView[] {
  const list = Array.isArray(wire?.corrections) ? wire.corrections : []
  return list.slice(0, 3).map((correction) => ({
    quote: String(correction.quote ?? ''),
    question: String(correction.question ?? ''),
    taxonomy: String(correction.taxonomy ?? ''),
  }))
}

/** The rows of the per-round metrics table (WPM, MLR, fillers/100, pauses). */
export function metricRows(round: RoundMetrics): MetricRow[] {
  return METRIC_ROWS.map((row) => ({
    key: row.key,
    label: row.label,
    value:
      row.key === 'longPauses'
        ? round.longPauseCount
        : row.key === 'wpm'
          ? round.wpm
          : row.key === 'meanLengthRun'
            ? round.meanLengthRun
            : round.fillersPer100Words,
    format: (value: number) => formatMetric(value, row.decimals),
  }))
}

/**
 * `4 → 3 → 2` comparison: the first delivery against the last one available.
 *
 * A round without a verbatim contributes nothing (a missing metric is `null`, not
 * zero) and the row is marked `improved: null` — the screen never claims progress
 * it did not measure.
 */
export function compareRounds(rounds: readonly RoundMetrics[]): ComparisonRow[] {
  if (rounds.length < 2) return []
  const ordered = [...rounds].sort((left, right) => left.round - right.round)
  const first = ordered[0]
  const last = ordered[ordered.length - 1]
  return METRIC_ROWS.map((row) => {
    const firstValue =
      row.key === 'longPauses'
        ? first.longPauseCount
        : row.key === 'wpm'
          ? first.wpm
          : row.key === 'meanLengthRun'
            ? first.meanLengthRun
            : first.fillersPer100Words
    const lastValue =
      row.key === 'longPauses'
        ? last.longPauseCount
        : row.key === 'wpm'
          ? last.wpm
          : row.key === 'meanLengthRun'
            ? last.meanLengthRun
            : last.fillersPer100Words
    const higherIsBetter = !LOWER_IS_BETTER[row.key]
    const delta =
      firstValue === null || lastValue === null
        ? null
        : Number((lastValue - firstValue).toFixed(2))
    const improved =
      delta === null || delta === 0 ? (delta === 0 ? false : null) : higherIsBetter ? delta > 0 : delta < 0
    return {
      key: row.key,
      label: row.label,
      first: firstValue,
      last: lastValue,
      delta,
      higherIsBetter,
      improved,
      format: (value: number) => formatMetric(value, row.decimals),
    }
  })
}

/** The rubric mean of the four marks (1–4), or `null` while incomplete. */
export function rubricMean(scores: Readonly<Record<string, number>>): number | null {
  const values = Object.values(scores).filter(
    (value) => Number.isInteger(value) && value >= 1 && value <= 4
  )
  if (values.length === 0) return null
  return Number((values.reduce((total, value) => total + value, 0) / values.length).toFixed(2))
}
