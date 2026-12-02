import { describe, expect, it, vi, afterEach } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import {
  MinimalPairsScreen,
  type MinimalPairsPorts,
} from '@/features/drills'
import {
  fakeRecorder,
  pageFixture,
  productionFixture,
} from './fixtures'

/** Minimal-pairs screen: ABX perception then production (ROADMAP §7 T6.4). */

function setup(ports: MinimalPairsPorts = {}) {
  return render(
    <MinimalPairsScreen
      sessionMinutes={[10, 15]}
      initialPage={pageFixture()}
      ports={ports}
    />
  )
}

function randomSequence(...values: number[]) {
  const generator = vi.fn()
  values.forEach((value) => generator.mockReturnValueOnce(value))
  generator.mockReturnValue(0)
  return generator
}

afterEach(() => {
  vi.useRealTimers()
})

describe('MinimalPairsScreen', () => {
  it('shows the pair, the families and the ≥ 4-voice HVPT rule', () => {
    setup()
    expect(screen.getByText(/cada palavra tem ≥ 4 vozes\/sotaques/)).toBeInTheDocument()
    expect(screen.getByTestId('abx-answer-a')).toHaveTextContent('A: ship')
    expect(screen.getByTestId('abx-answer-b')).toHaveTextContent('B: sheep')
    expect(screen.getByText(/priorizados pela família mais fraca/)).toBeInTheDocument()
  })

  it('plays X from one of the voices and grades a wrong answer factually', () => {
    const play = vi.fn()
    setup({ play, random: randomSequence(0.2, 0) })

    fireEvent.click(screen.getByTestId('abx-play'))
    expect(play).toHaveBeenCalledWith('https://cdn.test/ship-us.mp3')
    expect(screen.getByTestId('abx-played')).toHaveTextContent('v-us')

    fireEvent.click(screen.getByTestId('abx-answer-b'))
    const feedback = screen.getByTestId('abx-feedback')
    expect(feedback).toHaveTextContent('Incorreto · X era A: ship')
    expect(feedback).toHaveTextContent('Tempo de reação:')
    expect(feedback).toHaveTextContent(
      'O /ɪ/ frouxo de ship sai como o /iː/ longo de sheep.'
    )
    expect(feedback).toHaveTextContent('A ship /ʃɪp/')
    expect(feedback).toHaveTextContent('B sheep /ʃiːp/')
  })

  it('grades a correct ABX answer', () => {
    const play = vi.fn()
    setup({ play, random: randomSequence(0.9, 0) })
    fireEvent.click(screen.getByTestId('abx-play'))
    expect(play).toHaveBeenCalledWith('https://cdn.test/sheep-us.mp3')
    fireEvent.click(screen.getByTestId('abx-answer-b'))
    expect(screen.getByTestId('abx-feedback')).toHaveTextContent(
      'Correto · X era B: sheep'
    )
  })

  it('never reveals the answer before the learner answers', () => {
    setup({ play: vi.fn(), random: randomSequence(0.2, 0) })
    fireEvent.click(screen.getByTestId('abx-play'))
    expect(screen.queryByTestId('abx-feedback')).not.toBeInTheDocument()
    expect(screen.getByTestId('abx-answer-a')).toBeEnabled()
    expect(screen.getByTestId('abx-answer-b')).toBeEnabled()
  })

  it('records the production and shows the indicative CAPT grade', async () => {
    const production = vi.fn(async () => productionFixture())
    setup({
      play: vi.fn(),
      random: randomSequence(0.2, 0),
      recorder: fakeRecorder,
      production,
    })
    fireEvent.click(screen.getByTestId('abx-play'))
    fireEvent.click(screen.getByTestId('abx-answer-a'))

    fireEvent.click(screen.getByTestId('production-record'))
    fireEvent.click(await screen.findByTestId('production-stop'))

    expect(await screen.findByTestId('production-feedback')).toBeInTheDocument()
    expect(screen.getByText('42')).toBeInTheDocument()
    expect(screen.getByText('/ʃɪp/')).toBeInTheDocument()
    expect(screen.getByText('/ðʃiplɛft/')).toBeInTheDocument()
    expect(screen.getByText(/vowel_collapse: ʃɪp → ʃip/)).toBeInTheDocument()
    expect(screen.getByText(/Nota indicativa do CAPT/)).toBeInTheDocument()
    expect(screen.getByText(/não entra no placar global de erros/)).toBeInTheDocument()
    expect(production).toHaveBeenCalledWith('mp_i_01', expect.any(Blob))
  })

  it('moves to the next pair and resets the ABX state', () => {
    setup({ play: vi.fn(), random: randomSequence(0.2, 0) })
    fireEvent.click(screen.getByTestId('abx-play'))
    fireEvent.click(screen.getByTestId('abx-answer-a'))
    fireEvent.click(screen.getByRole('button', { name: 'Próximo par' }))
    expect(screen.getByTestId('abx-answer-a')).toHaveTextContent('A: bad')
    expect(screen.queryByTestId('abx-feedback')).not.toBeInTheDocument()
  })

  it('does not run ABX without the four voices and keeps production', () => {
    const page = pageFixture()
    page.items = [page.items[0], { ...page.items[1], audioReady: false }]
    page.count = 2
    render(
      <MinimalPairsScreen
        sessionMinutes={[10, 15]}
        initialPage={page}
        ports={{ play: vi.fn() }}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: 'Próximo par' }))
    expect(screen.getByText(/Áudio HVPT insuficiente/)).toBeInTheDocument()
    expect(screen.getByTestId('production-record')).toBeInTheDocument()
  })

  it('warns at 10 minutes of session', () => {
    vi.useFakeTimers()
    let current = 1_000_000
    setup({ play: vi.fn(), random: randomSequence(0.2, 0), now: () => current })
    fireEvent.click(screen.getByTestId('abx-play'))
    current += 10 * 60_000
    act(() => {
      vi.advanceTimersByTime(1_000)
    })
    expect(screen.getByTestId('drill-session-warning')).toHaveTextContent(
      'sessão em 10:00'
    )
  })

  it('shows the HVPT notice reported by the backend', () => {
    const page = pageFixture()
    page.noticePt = 'Áudio HVPT indisponível para: ship'
    render(
      <MinimalPairsScreen
        sessionMinutes={[10, 15]}
        initialPage={page}
        ports={{ play: vi.fn(), random: randomSequence(0.2, 0) }}
      />
    )
    expect(screen.getByRole('status')).toHaveTextContent(
      'Áudio HVPT indisponível para: ship'
    )
  })
})
