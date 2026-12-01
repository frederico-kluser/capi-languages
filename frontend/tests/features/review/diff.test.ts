import { describe, expect, it } from 'vitest'
import {
  decisionLabel,
  diffRows,
  formatInterval,
  formatSeconds,
} from '@/features/review/diff'

describe('diffRows', () => {
  it('labels every deviation type in Portuguese', () => {
    const rows = diffRows([
      {
        type: 'wrong_preposition',
        quote: 'push back in',
        expected: 'push back on',
      },
      {
        type: 'missing_subject',
        quote: 'would push',
        expected: 'I would push',
      },
      {
        type: 'literal_translation',
        quote: 'depend of',
        expected: 'depend on',
      },
    ])

    expect(rows.map((row) => row.label)).toEqual([
      'preposição',
      'sujeito ausente',
      'tradução literal',
    ])
    expect(rows[0]).toEqual({
      type: 'wrong_preposition',
      label: 'preposição',
      quote: 'push back in',
      expected: 'push back on',
    })
  })

  it('returns nothing for a clean answer', () => {
    expect(diffRows([])).toEqual([])
  })
})

describe('formatSeconds', () => {
  it('uses the Portuguese decimal comma', () => {
    expect(formatSeconds(1200)).toBe('1,2 s')
    expect(formatSeconds(0)).toBe('0,0 s')
    expect(formatSeconds(-50)).toBe('0,0 s')
    expect(formatSeconds(6001)).toBe('6,0 s')
  })
})

describe('formatInterval', () => {
  it('speaks the next interval in minutes, hours, days, weeks and months', () => {
    expect(formatInterval(600)).toBe('10 min')
    expect(formatInterval(30)).toBe('1 min')
    expect(formatInterval(3 * 3600)).toBe('3 h')
    expect(formatInterval(24 * 3600)).toBe('1 dia')
    expect(formatInterval(2 * 24 * 3600)).toBe('2 dias')
    expect(formatInterval(7 * 24 * 3600)).toBe('7 dias')
    expect(formatInterval(14 * 24 * 3600)).toBe('2 semanas')
    expect(formatInterval(21 * 24 * 3600)).toBe('3 semanas')
    expect(formatInterval(90 * 24 * 3600)).toBe('3 meses')
  })
})

describe('decisionLabel', () => {
  it('names the rubric rule that fired, never praise', () => {
    expect(decisionLabel('again')).toBe('rubrica: De novo')
    expect(decisionLabel('good')).toBe('rubrica: Bom')
    expect(decisionLabel('default')).toBe('rubrica: nota padrão')
    expect(decisionLabel(null)).toBeNull()
    expect(decisionLabel('unknown')).toBeNull()
  })
})
