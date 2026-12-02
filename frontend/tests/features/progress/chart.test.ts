import { describe, expect, it } from 'vitest'
import {
  barWidth,
  cefrIndex,
  linePath,
  lineSegments,
  movingAverage,
  scaleY,
  seriesSummary,
  valueExtent,
  xPositions,
} from '@/features/progress/chart'

/** Unit tests of the dependency-free chart helpers (ROADMAP §7 T8.2). */

describe('valueExtent', () => {
  it('returns the min/max of the finite values', () => {
    expect(valueExtent([1, null, 4, 2])).toEqual({ min: 1, max: 4 })
  })

  it('pads a flat series and an empty series', () => {
    expect(valueExtent([5, 5])).toEqual({ min: 4.5, max: 5.5 })
    expect(valueExtent([])).toEqual({ min: 0, max: 1 })
    expect(valueExtent([null, null])).toEqual({ min: 0, max: 1 })
  })
})

describe('scaleY', () => {
  it('inverts the axis by default and respects the padding', () => {
    const extent = { min: 0, max: 100 }
    expect(scaleY(0, extent, 100, { top: 10, bottom: 10 })).toBe(90)
    expect(scaleY(100, extent, 100, { top: 10, bottom: 10 })).toBe(10)
    expect(scaleY(50, extent, 100, { top: 10, bottom: 10 })).toBe(50)
  })

  it('clamps values outside the extent and can be inverted back', () => {
    const extent = { min: 0, max: 10 }
    expect(scaleY(-5, extent, 100)).toBe(100)
    expect(scaleY(20, extent, 100)).toBe(0)
    expect(scaleY(10, extent, 100, { invert: false })).toBe(100)
  })
})

describe('xPositions', () => {
  it('spreads the points and centres a single point', () => {
    expect(xPositions(3, 100)).toEqual([0, 50, 100])
    expect(xPositions(1, 100)).toEqual([50])
    expect(xPositions(0, 100)).toEqual([])
  })
})

describe('lineSegments', () => {
  it('builds one polyline for a series without gaps', () => {
    const segments = lineSegments([0, 50, 100], 100, 100, { top: 0, bottom: 0 })
    expect(segments).toHaveLength(1)
    expect(segments[0]).toBe('0,100 50,50 100,0')
  })

  it('breaks the line on missing measurements', () => {
    const segments = lineSegments([10, null, 30], 100, 100, { top: 0, bottom: 0 })
    expect(segments).toHaveLength(2)
    expect(segments[0]?.split(' ')).toHaveLength(1)
    expect(segments[1]?.split(' ')).toHaveLength(1)
  })

  it('returns nothing when every measurement is absent', () => {
    expect(lineSegments([null, null], 100, 100)).toEqual([])
  })
})

describe('linePath', () => {
  it('renders the SVG path of the series', () => {
    const path = linePath([0, 50, 100], 100, 100, { top: 0, bottom: 0 })
    expect(path).toContain('M0,100')
    expect(path).toContain('L100,0')
    expect(path.startsWith('M')).toBe(true)
  })

  it('renders an empty path without measurements', () => {
    expect(linePath([null], 100, 100)).toBe('')
  })
})

describe('barWidth', () => {
  it('shares the space between the bars', () => {
    expect(barWidth(4, 100, 2)).toBe(23.5)
    expect(barWidth(0, 100)).toBe(0)
  })
})

describe('movingAverage', () => {
  it('averages the last N values', () => {
    expect(movingAverage([1, 2, 3, 4, 5, 6], 3)).toEqual([1, 1.5, 2, 3, 4, 5])
    expect(movingAverage([0.5, 0.7], 5)).toEqual([0.5, 0.6])
    expect(movingAverage([], 5)).toEqual([])
  })
})

describe('CEFR helpers', () => {
  it('maps the canonical bands to their index', () => {
    expect(cefrIndex('A0')).toBe(0)
    expect(cefrIndex('B2')).toBe(4)
    expect(cefrIndex('c1')).toBe(5)
    expect(cefrIndex(null)).toBeNull()
    expect(cefrIndex('Z9')).toBeNull()
  })
})

describe('seriesSummary', () => {
  it('summarises the latest measured value for the accessible label', () => {
    expect(seriesSummary('WPM', [110, null, 132.5], 'palavras/min', (value) => value.toFixed(1))).toBe(
      'WPM: último valor 132.5 palavras/min, 2 semana(s) medidas.'
    )
    expect(seriesSummary('WPM', [null], null, String)).toBe('WPM: sem medição na janela.')
  })
})
