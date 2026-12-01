import { describe, expect, it } from 'vitest'
import {
  CHUNKS_MAX,
  CHUNKS_MIN,
  CORRECTIONS_MAX,
  CORRECTIONS_TARGET,
  MODE_LABEL_PT,
  ROUNDS,
  ROUND_SECONDS,
  RUBRIC_CRITERIA,
  SIGNAL_SECONDS,
  formatSignal,
  formatTimer,
  roundSeconds,
  signalsBetween,
  timerProgress,
  validateAssessment,
  validatePlan,
} from '@/features/fluency-432/protocol'

/**
 * The protocol data of the screen (ROADMAP T5.3).
 *
 * The canonical source is `content/protocols/four_three_two.yaml`; these tests
 * pin the four numbers of the acceptance criteria (4→3→2 and 3→2→1, 3–5 chunks,
 * 2–3 corrections, four rubric criteria) and the timer's pure helpers.
 */

describe('protocol data', () => {
  it('is the 4/3/2 of the canonical YAML', () => {
    expect(ROUND_SECONDS.full).toEqual([240, 180, 120])
    expect(ROUNDS.full.map((round) => round.minutes)).toEqual([4, 3, 2])
    expect(ROUND_SECONDS.short).toEqual([180, 120, 60])
    expect(ROUNDS.short.map((round) => round.minutes)).toEqual([3, 2, 1])
    expect(roundSeconds('full', 3)).toBe(120)
    expect(roundSeconds('short', 1)).toBe(180)
    expect(MODE_LABEL_PT.full).toContain('4/3/2')
    expect(MODE_LABEL_PT.short).toContain('3/2/1')
  })

  it('keeps the 3–5 chunks and the 2–3 corrections of the protocol', () => {
    expect(CHUNKS_MIN).toBe(3)
    expect(CHUNKS_MAX).toBe(5)
    expect(CORRECTIONS_TARGET).toBe(2)
    expect(CORRECTIONS_MAX).toBe(3)
    expect(SIGNAL_SECONDS).toEqual([60, 30, 10])
  })

  it('shows the four canonical rubric criteria', () => {
    expect(RUBRIC_CRITERIA.map((criterion) => criterion.id)).toEqual([
      'pauses_mid_clause',
      'speech_rate',
      'repair_fillers',
      'target_chunks',
    ])
    for (const criterion of RUBRIC_CRITERIA) {
      expect(criterion.labelPt.length).toBeGreaterThan(0)
      expect(criterion.anchorLowPt.startsWith('1 —')).toBe(true)
      expect(criterion.anchorHighPt.startsWith('4 —')).toBe(true)
    }
  })
})

describe('timer helpers', () => {
  it('formats the remaining time and the overrun', () => {
    expect(formatTimer(240)).toBe('4:00')
    expect(formatTimer(239.4)).toBe('3:59')
    expect(formatTimer(0)).toBe('0:00')
    expect(formatTimer(-12)).toBe('+0:12')
    expect(formatTimer(Number.NaN)).toBe('0:00')
    expect(timerProgress(120, 240)).toBe(0.5)
    expect(timerProgress(300, 240)).toBe(1)
  })

  it('returns the time signals crossed between two instants only', () => {
    expect(signalsBetween(0, 179.9, 240)).toEqual([])
    expect(signalsBetween(0, 180, 240)).toEqual([60])
    expect(signalsBetween(170, 215, 240)).toEqual([60, 30])
    expect(signalsBetween(200, 240, 240)).toEqual([30, 10])
    expect(signalsBetween(180, 180, 240)).toEqual([])
    expect(formatSignal(60)).toBe('1 minuto restante')
    expect(formatSignal(30)).toBe('30 segundos restantes')
  })
})

describe('plan validation', () => {
  const base = {
    topic: 'negociação de prazo',
    angles: ['escopo', 'risco', 'recomendação'],
    chunks: ['the trade-off is', 'my recommendation is', 'what we are optimising for'],
  }

  it('accepts the canonical setup', () => {
    expect(validatePlan(base)).toBeNull()
  })

  it('asks for a topic and exactly three different angles', () => {
    expect(validatePlan({ ...base, topic: '  ' })).toContain('tema')
    expect(validatePlan({ ...base, angles: ['escopo', 'risco', ''] })).toContain('três recortes')
    expect(validatePlan({ ...base, angles: ['escopo', 'risco', 'Escopo'] })).toContain(
      'diferentes'
    )
  })

  it('asks for 3 to 5 different chunks', () => {
    expect(validatePlan({ ...base, chunks: ['a', 'b'] })).toContain('3 a 5')
    expect(validatePlan({ ...base, chunks: ['a', 'b', 'c', 'd', 'e', 'f'] })).toContain('3 a 5')
    expect(validatePlan({ ...base, chunks: ['a', 'a', 'b'] })).toContain('diferentes')
    expect(validatePlan({ ...base, chunks: ['a', 'b', 'c', 'd', 'e'] })).toBeNull()
  })
})

describe('rubric validation', () => {
  it('requires all four criteria between 1 and 4', () => {
    const allThree = Object.fromEntries(RUBRIC_CRITERIA.map((criterion) => [criterion.id, 3]))
    expect(validateAssessment(allThree)).toBeNull()
    expect(validateAssessment({})).toContain('critérios')
    expect(validateAssessment({ ...allThree, speech_rate: 5 })).toContain('critérios')
    expect(validateAssessment({ ...allThree, speech_rate: 2.5 })).toContain('critérios')
  })
})
