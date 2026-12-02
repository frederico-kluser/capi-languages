/**
 * Dependency-free chart helpers of the evolution panel (ROADMAP §7 T8.2).
 *
 * The task allows SVG/CSS charts only: no chart library is installed and the
 * panel must stay dependency-free. These functions are pure so the geometry is
 * unit-tested without a DOM, and `blocks.tsx` only renders the result.
 */

/** A measured point of a series: `value === null` means "no data this week". */
export interface SeriesPoint {
  label: string
  value: number | null
}

export interface Extent {
  min: number
  max: number
}

/** Min/max of the finite values (a flat series gets a non-zero span). */
export function valueExtent(values: (number | null)[]): Extent {
  const finite = values.filter(
    (value): value is number => typeof value === 'number' && Number.isFinite(value)
  )
  if (finite.length === 0) return { min: 0, max: 1 }
  const min = Math.min(...finite)
  const max = Math.max(...finite)
  if (min === max) {
    const padding = Math.abs(min) * 0.1 || 1
    return { min: min - padding, max: max + padding }
  }
  return { min, max }
}

/** Scale one value into `[0, size]` (lower values at the bottom by default). */
export function scaleY(
  value: number,
  extent: Extent,
  height: number,
  { top = 0, bottom = 0, invert = true }: { top?: number; bottom?: number; invert?: boolean } = {}
): number {
  const usable = Math.max(1, height - top - bottom)
  const span = extent.max - extent.min || 1
  const ratio = (value - extent.min) / span
  const clamped = Math.min(1, Math.max(0, ratio))
  return invert ? top + usable * (1 - clamped) : top + usable * clamped
}

/** Evenly spaced x positions of `count` points inside `[0, width]`. */
export function xPositions(
  count: number,
  width: number,
  { left = 0, right = 0 }: { left?: number; right?: number } = {}
): number[] {
  if (count <= 0) return []
  const usable = Math.max(1, width - left - right)
  if (count === 1) return [left + usable / 2]
  return Array.from({ length: count }, (_, index) => left + (usable * index) / (count - 1))
}

/** SVG polyline `points` attribute; gaps (`null`) break the line into segments. */
export function lineSegments(
  values: (number | null)[],
  width: number,
  height: number,
  { top = 8, bottom = 8, left = 0, right = 0 }: { top?: number; bottom?: number; left?: number; right?: number } = {}
): string[] {
  const extent = valueExtent(values)
  const xs = xPositions(values.length, width, { left, right })
  const segments: string[] = []
  let current: string[] = []
  values.forEach((value, index) => {
    if (value === null || !Number.isFinite(value)) {
      if (current.length > 0) segments.push(current.join(' '))
      current = []
      return
    }
    const x = xs[index] ?? left
    const y = scaleY(value, extent, height, { top, bottom })
    current.push(`${round(x)},${round(y)}`)
  })
  if (current.length > 0) segments.push(current.join(' '))
  return segments
}

/** SVG path (`M/L`) of a series; nulls open a new sub-path. */
export function linePath(
  values: (number | null)[],
  width: number,
  height: number,
  options: { top?: number; bottom?: number; left?: number; right?: number } = {}
): string {
  const segments = lineSegments(values, width, height, options)
  return segments
    .map((segment, index) => {
      const [first, ...rest] = segment.split(' ')
      if (!first) return ''
      const commands = [`M${first}`]
      for (const point of rest) commands.push(`L${point}`)
      return index === 0 ? commands.join(' ') : commands.join(' ')
    })
    .join(' ')
}

/** SVG path of the filled area below a series (charts with one series only). */
export function areaPath(
  values: (number | null)[],
  width: number,
  height: number,
  options: { top?: number; bottom?: number; left?: number; right?: number } = {}
): string {
  const extent = valueExtent(values)
  const xs = xPositions(values.length, width, options)
  const baselineY = height - (options.bottom ?? 8)
  const points = values
    .map((value, index) => {
      if (value === null || !Number.isFinite(value)) return null
      return `${round(xs[index] ?? 0)},${round(
        scaleY(value, extent, height, { top: options.top, bottom: options.bottom })
      )}`
    })
    .filter((point): point is string => point !== null)
  if (points.length === 0) return ''
  const [firstX] = (points[0] ?? '').split(',')
  const [lastX] = (points[points.length - 1] ?? '').split(',')
  return `M${firstX},${round(baselineY)} L${points.join(' L')} L${lastX},${round(baselineY)} Z`
}

/** Width of one bar in a shared space (`gap` in px between bars). */
export function barWidth(count: number, width: number, gap = 2): number {
  if (count <= 0) return 0
  return Math.max(1, (width - gap * Math.max(0, count - 1)) / count)
}

/** Simple moving average over the last `window` values (used for the trend). */
export function movingAverage(values: number[], window: number): number[] {
  const size = Math.max(1, Math.floor(window))
  return values.map((_value, index) => {
    const slice = values.slice(Math.max(0, index - size + 1), index + 1)
    return slice.reduce((sum, value) => sum + value, 0) / slice.length
  })
}

/** Bands of a CEFR level on a 0..6 axis (the table shows a progress hint). */
export const CEFR_LEVELS = ['A0', 'A1', 'A2', 'B1', 'B2', 'C1', 'C2'] as const

export function cefrIndex(band: string | null | undefined): number | null {
  if (!band) return null
  const index = CEFR_LEVELS.indexOf(band.toUpperCase() as (typeof CEFR_LEVELS)[number])
  return index < 0 ? null : index
}

/** Chart title with the latest and previous reading (for the accessible label). */
export function seriesSummary(
  label: string,
  values: (number | null)[],
  unit: string | null,
  format: (value: number) => string
): string {
  const measured = values.filter((value): value is number => value !== null)
  if (measured.length === 0) return `${label}: sem medição na janela.`
  const latest = measured[measured.length - 1] as number
  const suffix = unit ? ` ${unit}` : ''
  return `${label}: último valor ${format(latest)}${suffix}, ${measured.length} semana(s) medidas.`
}

function round(value: number): number {
  return Math.round(value * 100) / 100
}
