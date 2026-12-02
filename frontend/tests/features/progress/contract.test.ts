import { describe, expect, it } from 'vitest'
import {
  cycleLabel,
  deltaChangeText,
  formatBrl,
  formatDateTimePt,
  formatNumberPt,
  formatPercentPt,
  formatSecondsPt,
  formatUsd,
  formatWeek,
  hasProgressData,
  latestMeasured,
  mapProgress,
  metricSeries,
  pillarShare,
  previousMeasured,
  tierCounts,
  tierEntries,
} from '@/features/progress'
import { WIRE_PROGRESS, weekWire } from './fixtures'

/** Unit tests of the view model of the evolution panel (ROADMAP §7 T8.2). */

describe('mapProgress', () => {
  it('maps the wire payload to the view model', () => {
    const view = mapProgress(WIRE_PROGRESS)
    expect(view.window.weeks).toBe(2)
    expect(view.window.confidenceWindow).toBe(5)
    expect(view.weeks).toHaveLength(2)
    expect(view.latestWeek?.weekStart).toBe('2026-11-30')
    expect(view.latestWeek?.cefr.pron).toBe('C1')
    expect(view.latestWeek?.wpm).toBe(132.5)
    expect(view.latestWeek?.fillerRate).toBe(5.9)
    expect(view.latestWeek?.pillars).toEqual({ input: 15, study: 10, fluency: 15, output: 20 })
    expect(view.fsrs.dueNowSpoken).toBe(3)
    expect(view.fsrs.forecast).toHaveLength(2)
    expect(view.words.records.medianRtMs).toBe(1450)
    expect(view.baseline.samples[0]?.cycle).toBe('baseline')
    expect(view.baseline.samples[1]?.cycle).toBe('recheck')
    expect(view.audit.month).toBe('2026-11')
    expect(view.recentSessions[0]?.nextSessionFocus).toEqual(['Use "it" como sujeito expletivo.'])
    expect(view.adherence?.byStrand.input?.onTarget).toBe(true)
    expect(view.totals.costBrlPerHour).toBe(3.9)
    expect(view.unavailable).toEqual(['Confidence Trend do minigame'])
  })

  it('treats missing measurements as null instead of zero', () => {
    const wire = {
      ...WIRE_PROGRESS,
      weeks: [
        weekWire({
          week_start: '2026-11-23',
          fluency: { wpm: null, mean_length_run: null, filler_rate_per_100w: null },
          fsrs: { reviews: 0, retention: null, target: null },
        }),
      ],
      latest_week: null,
      adherence: null,
    }
    const view = mapProgress(wire)
    expect(view.weeks[0]?.wpm).toBeNull()
    expect(view.weeks[0]?.retention).toBeNull()
    expect(view.latestWeek).toBeNull()
    expect(view.adherence).toBeNull()
  })

  it('normalises unknown directions and unknown cycles', () => {
    const wire = {
      ...WIRE_PROGRESS,
      changes: {
        ...WIRE_PROGRESS.changes,
        improved: [{ ...WIRE_PROGRESS.changes.improved[0]!, direction: 'sideways' }],
      },
      baseline: {
        ...WIRE_PROGRESS.baseline,
        samples: [{ ...WIRE_PROGRESS.baseline.samples[0]!, cycle: 'other' }],
      },
    }
    const view = mapProgress(wire as typeof WIRE_PROGRESS)
    expect(view.changes.improved[0]?.direction).toBe('unknown')
    expect(view.baseline.samples[0]?.cycle).toBe('baseline')
  })
})

describe('hasProgressData', () => {
  it('is false without evidence and true with any measured block', () => {
    expect(hasProgressData(null)).toBe(false)
    const empty = mapProgress({
      ...WIRE_PROGRESS,
      weeks: [],
      latest_week: null,
      confidence_trend: { ...WIRE_PROGRESS.confidence_trend, available: false, points: [] },
      baseline: { available: false, samples: [], hint_pt: '' },
      audit: {
        available: false,
        month: null,
        snapshot_week_start: null,
        fusion_audit_md: null,
        hint_pt: '',
      },
      recent_sessions: [],
      words: { ...WIRE_PROGRESS.words, counts: {}, history: [] },
    })
    expect(hasProgressData(empty)).toBe(false)
    expect(hasProgressData(mapProgress(WIRE_PROGRESS))).toBe(true)
  })

  it('counts a bank with words as data even before the first snapshot', () => {
    const view = mapProgress({
      ...WIRE_PROGRESS,
      weeks: [],
      latest_week: null,
      confidence_trend: { ...WIRE_PROGRESS.confidence_trend, available: false, points: [] },
      baseline: { available: false, samples: [], hint_pt: '' },
      audit: {
        available: false,
        month: null,
        snapshot_week_start: null,
        fusion_audit_md: null,
        hint_pt: '',
      },
      recent_sessions: [],
      words: { ...WIRE_PROGRESS.words, history: [], counts: { new: 3 } },
    })
    expect(hasProgressData(view)).toBe(true)
  })
})

describe('presentation helpers', () => {
  it('formats numbers, money, dates and durations the PT way', () => {
    expect(formatNumberPt(1234.5, 1)).toBe('1.234,5')
    expect(formatNumberPt(null)).toBe('—')
    expect(formatPercentPt(0.834)).toBe('83%')
    expect(formatUsd(0.4)).toBe('US$ 0.40')
    expect(formatBrl(3.9)).toBe('R$ 3.90')
    expect(formatWeek('2026-11-30')).toBe('30/11/26')
    expect(formatSecondsPt(75)).toBe('1 min 15 s')
    expect(formatDateTimePt('2026-12-02T10:00:00Z')).toContain('02/12/2026')
  })

  it('labels the baseline cycles and the delta directions', () => {
    expect(cycleLabel('baseline')).toBe('H1 · baseline')
    expect(cycleLabel('recheck')).toBe('H6 · re-gravação')
  })

  it('describes a delta with before, after and change', () => {
    expect(
      deltaChangeText({
        metric: 'wpm',
        labelPt: 'WPM',
        unit: null,
        before: 110,
        after: 132.5,
        change: 22.5,
        direction: 'improved',
      })
    ).toBe('110,0 → 132,5 (+22,5)')
    expect(
      deltaChangeText({
        metric: 'filler_rate_per_100w',
        labelPt: 'Muletas',
        unit: null,
        before: null,
        after: 5.9,
        change: null,
        direction: 'unknown',
      })
    ).toBe('sem dado comparável')
  })

  it('derives metric series, latest and previous measured values', () => {
    const view = mapProgress(WIRE_PROGRESS)
    const series = metricSeries(view.weeks, (week) => week.wpm)
    expect(series).toEqual([
      { weekStart: '2026-11-16', value: 110.0 },
      { weekStart: '2026-11-30', value: 132.5 },
    ])
    expect(latestMeasured(view.weeks, (week) => week.wpm)).toBe(132.5)
    expect(previousMeasured(view.weeks, (week) => week.wpm)).toBe(110.0)
    expect(latestMeasured(view.weeks, () => null)).toBeNull()
  })

  it('shares the pillars and orders the word tiers', () => {
    const pillars = { input: 10, study: 10, fluency: 20, output: 0 }
    expect(pillarShare(pillars, 'fluency')).toBe(0.5)
    expect(pillarShare({ input: 0, study: 0, fluency: 0, output: 0 }, 'input')).toBe(0)
    expect(tierEntries({ weekStart: '2026-11-30', mastered: 2, consolidating: 1, learning: 1, new: 1 }).map((tier) => tier.label)).toEqual([
      'Dominada',
      'Consolidando',
      'Aprendendo',
      'Nova',
    ])
    expect(tierCounts({ mastered: 2 }).map((tier) => tier.label)).toEqual([
      'Dominada',
      'Consolidando',
      'Aprendendo',
      'Nova',
    ])
  })
})
