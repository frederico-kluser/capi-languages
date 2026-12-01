import { describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MetricsTable } from '@/features/fluency-432/MetricsTable'
import { compareRounds, mapRound, metricRows, rubricMean } from '@/features/fluency-432/contract'

/**
 * Per-round metrics and the 4 → 3 → 2 comparison of ROADMAP §7 T5.3.
 *
 * The rows are the four canonical fluency metrics (WPM, MLR, fillers/100, long
 * pauses) and the comparison knows which direction is better for each one. A
 * round without verbatim is "—", never a zero.
 */

const ROUND_ONE = mapRound({
  round: 1,
  seconds: 240,
  metrics: {
    wpm: 100,
    mean_length_run: 4.5,
    fillers_per_100_words: 8.3,
    long_pause_count: 3,
    words: 400,
  },
})

const ROUND_TWO = mapRound({
  round: 2,
  seconds: 180,
  metrics: {
    wpm: 120,
    mean_length_run: 5.2,
    fillers_per_100_words: 7.1,
    long_pause_count: 2,
    words: 360,
  },
})

const ROUND_THREE = mapRound({
  round: 3,
  seconds: 120,
  metrics: {
    wpm: 150,
    mean_length_run: 6,
    fillers_per_100_words: 5,
    long_pause_count: 1,
    words: 300,
  },
})

const PENDING = mapRound({ round: 2, verbatim_pending: true })

describe('metricRows', () => {
  it('maps the four canonical metrics in display order', () => {
    const rows = metricRows(ROUND_ONE)
    expect(rows.map((row) => row.key)).toEqual([
      'wpm',
      'meanLengthRun',
      'fillersPer100Words',
      'longPauses',
    ])
    expect(rows[0].format(100)).toBe('100.0')
    expect(rows[1].format(4.5)).toBe('4.50')
    expect(rows[3].format(3)).toBe('3')
  })
})

describe('compareRounds', () => {
  it('compares the first delivery with the last one', () => {
    const rows = compareRounds([ROUND_ONE, ROUND_TWO, ROUND_THREE])
    const byKey = Object.fromEntries(rows.map((row) => [row.key, row]))

    expect(byKey.wpm.first).toBe(100)
    expect(byKey.wpm.last).toBe(150)
    expect(byKey.wpm.delta).toBe(50)
    expect(byKey.wpm.improved).toBe(true)
    expect(byKey.fillersPer100Words.delta).toBe(-3.3)
    expect(byKey.fillersPer100Words.improved).toBe(true)
    expect(byKey.longPauses.delta).toBe(-2)
    expect(byKey.longPauses.improved).toBe(true)
  })

  it('does not claim progress without two measured rounds', () => {
    expect(compareRounds([ROUND_ONE])).toEqual([])
    const rows = compareRounds([ROUND_ONE, PENDING])
    expect(rows[0].first).toBe(100)
    expect(rows[0].last).toBeNull()
    expect(rows[0].delta).toBeNull()
    expect(rows[0].improved).toBeNull()
  })

  it('computes the rubric mean only from complete 1–4 marks', () => {
    expect(rubricMean({ pauses_mid_clause: 3, speech_rate: 3 })).toBe(3)
    expect(rubricMean({})).toBeNull()
  })
})

describe('MetricsTable', () => {
  it('renders one column per round with the four metrics and the word count', () => {
    render(<MetricsTable rounds={[ROUND_ONE, ROUND_TWO, ROUND_THREE]} mode="full" />)

    expect(screen.getByRole('heading', { name: 'Métricas por rodada' })).toBeInTheDocument()
    const wpmRow = screen.getByRole('row', { name: /WPM/ })
    const cells = within(wpmRow).getAllByRole('cell').map((cell) => cell.textContent)
    expect(cells).toEqual(['100.0', '120.0', '150.0'])

    const fillersRow = screen.getByRole('row', { name: /Fillers por 100/ })
    expect(within(fillersRow).getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
      '8.3',
      '7.1',
      '5.0',
    ])

    const wordsRow = screen.getByRole('row', { name: /^Palavras 400/ })
    expect(within(wordsRow).getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
      '400',
      '360',
      '300',
    ])
  })

  it('shows the 4 → 3 → 2 comparison with the direction of each metric', () => {
    render(<MetricsTable rounds={[ROUND_ONE, ROUND_TWO, ROUND_THREE]} mode="full" />)

    expect(screen.getByRole('heading', { name: 'Comparação 4 → 3 → 2' })).toBeInTheDocument()
    expect(screen.getByText(/100\.0 → 150\.0/)).toBeInTheDocument()
    expect(screen.getAllByText(/melhor/)).toHaveLength(4)
    expect(screen.queryByText(/pior/)).toBeNull()
  })

  it('shows the short variant as 3 → 2 → 1', () => {
    render(<MetricsTable rounds={[ROUND_ONE, ROUND_THREE]} mode="short" />)
    expect(screen.getByRole('heading', { name: 'Comparação 3 → 2 → 1' })).toBeInTheDocument()
  })

  it('renders a pending round with dashes instead of invented numbers', () => {
    render(<MetricsTable rounds={[PENDING]} mode="full" />)

    const wpmRow = screen.getByRole('row', { name: /WPM/ })
    expect(within(wpmRow).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['—'])
    expect(screen.getByText(/Aguardando verbatim/)).toBeInTheDocument()
  })

  it('explains that no metrics arrived yet', () => {
    render(<MetricsTable rounds={[]} mode="full" />)
    expect(screen.getByText(/Sem métricas recebidas ainda/)).toBeInTheDocument()
  })
})
