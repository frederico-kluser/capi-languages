import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { Fluency432Screen } from '@/features/fluency-432'
import type { FluencySession } from '@/features/fluency-432/api'
import { RUBRIC_CRITERIA } from '@/features/fluency-432/protocol'
import type { WireFlowMessage } from '@/features/fluency-432/contract'

/**
 * The guided 4/3/2 screen (ROADMAP §7 T5.3).
 *
 * The protocol is timed, so the suite drives it with fake timers: the visible
 * timer, the time signal while the tutor is silent, the 4 → 3 → 2 rounds, the
 * 2–3 corrections and the rubric. Metrics arrive through the room data port and a
 * round without evidence stays "aguardando verbatim" — no fabricated numbers.
 */

const SESSION: FluencySession = {
  sessionId: 's-1',
  room: 'ep-s-1',
  identity: 'user-7',
  livekitUrl: 'wss://livekit.invalid',
  token: 'token-not-used',
  engine: 'cascade',
  expiresAt: '2026-12-01T21:00:00Z',
  dispatched: true,
  dispatchNote: null,
}

function fillPlan() {
  fireEvent.change(screen.getByLabelText('Tema profissional'), {
    target: { value: 'negociação de prazo com o cliente' },
  })
  fireEvent.change(screen.getByLabelText('Recorte A'), { target: { value: 'escopo' } })
  fireEvent.change(screen.getByLabelText('Recorte B'), { target: { value: 'risco' } })
  fireEvent.change(screen.getByLabelText('Recorte C'), { target: { value: 'recomendação' } })
  const chunks = ['the trade-off is', 'my recommendation is', 'what we are optimising for']
  chunks.forEach((chunk, index) => {
    fireEvent.change(screen.getByLabelText(`Chunk ${index + 1}`), { target: { value: chunk } })
  })
}

async function start(engine: 'cascade' | 'realtime' = 'cascade') {
  if (engine === 'realtime') {
    fireEvent.change(screen.getByLabelText('Motor da sessão'), { target: { value: 'realtime' } })
  }
  fillPlan()
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Começar rodada 1' }))
  })
}

function advance(milliseconds: number) {
  act(() => {
    vi.advanceTimersByTime(milliseconds)
  })
}

function scoreRubric(value: number) {
  for (const criterion of RUBRIC_CRITERIA) {
    const group = screen.getByRole('group', { name: criterion.labelPt })
    fireEvent.click(within(group).getByRole('radio', { name: String(value) }))
  }
}

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('Fluency432Screen', () => {
  it('runs the full 4/3/2 protocol with the visible timer and the time signals', async () => {
    const createSession = vi.fn(async () => SESSION)
    const endSession = vi.fn(async () => undefined)
    render(<Fluency432Screen ports={{ createSession, endSession }} />)

    expect(screen.getByRole('heading', { name: '4/3/2 modificado' })).toBeInTheDocument()
    await start()
    expect(createSession).toHaveBeenCalledWith('cascade')
    expect(screen.getByRole('timer')).toHaveTextContent('4:00')
    expect(screen.getByText(/O tutor está em silêncio nesta rodada/)).toBeInTheDocument()

    // 1:00 left: the first time signal of the silent delivery.
    advance(180_000)
    expect(screen.getByRole('timer')).toHaveTextContent('1:00')
    expect(screen.getByRole('status')).toHaveTextContent('1 minuto restante')

    // The 4 minutes are over: the between-rounds feedback, never mid-round.
    advance(60_000)
    expect(screen.getByRole('heading', { name: 'Feedback entre a rodada 1 e a 2' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Começar rodada 2' }))
    expect(screen.getByRole('timer')).toHaveTextContent('3:00')
    advance(180_000)
    expect(screen.getByRole('heading', { name: 'Rodada 2 concluída' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Começar rodada 3' }))
    expect(screen.getByRole('timer')).toHaveTextContent('2:00')
    advance(120_000)
    expect(screen.getByRole('heading', { name: 'Autoavaliação' })).toBeInTheDocument()

    scoreRubric(3)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Encerrar a sessão' }))
    })

    expect(screen.getByRole('heading', { name: 'Resumo' })).toBeInTheDocument()
    expect(screen.getByText(/Rubrica \(média 3\)/)).toBeInTheDocument()
    expect(endSession).toHaveBeenCalledWith('s-1')
    expect(screen.getByText(/atividades de acompanhamento/)).toBeInTheDocument()
    expect(screen.getByText(/Aguardando verbatim/)).toBeInTheDocument()
  })

  it('runs the 3/2/1 variant on a short day', async () => {
    render(<Fluency432Screen ports={{ createSession: async () => SESSION }} />)

    fireEvent.click(screen.getByRole('button', { name: 'Modo curto 3/2/1' }))
    await start()
    expect(screen.getByRole('timer')).toHaveTextContent('3:00')
    advance(180_000)
    expect(screen.getByRole('heading', { name: 'Feedback entre a rodada 1 e a 2' })).toBeInTheDocument()
  })

  it('shows the metrics received from the voice engine and the corrections of the verbatim', async () => {
    let deliver: ((message: WireFlowMessage) => void) | null = null
    const subscribeRounds = vi.fn((sessionId: string, listener: (message: WireFlowMessage) => void) => {
      expect(sessionId).toBe('s-1')
      deliver = listener
      return () => undefined
    })
    const createSession = vi.fn(async () => SESSION)
    render(<Fluency432Screen ports={{ createSession, subscribeRounds }} />)

    await start()
    expect(subscribeRounds).toHaveBeenCalledTimes(1)

    act(() => {
      deliver?.({
        event: 'round',
        round: 1,
        verbatim_pending: false,
        metrics: {
          wpm: 120,
          mean_length_run: 5,
          fillers_per_100_words: 6,
          long_pause_count: 2,
          words: 480,
        },
      })
    })

    const wpmRow = screen.getByRole('row', { name: /WPM/ })
    expect(within(wpmRow).getAllByRole('cell').map((cell) => cell.textContent)).toContain('120.0')

    fireEvent.click(screen.getByRole('button', { name: 'Encerrar rodada agora' }))
    act(() => {
      deliver?.({
        event: 'corrections',
        corrections: [
          { quote: 'I was thinking the scope', question: "Which tense follows 'was'?" },
          { quote: 'maybe too big', question: "What is the comparative of 'big'?" },
        ],
      })
    })
    expect(screen.getByText('“I was thinking the scope”')).toBeInTheDocument()
    expect(screen.getByText("Which tense follows 'was'?")).toBeInTheDocument()
  })

  it('asks for the realtime engine when the learner selects Mode B', async () => {
    const createSession = vi.fn(async () => SESSION)
    render(<Fluency432Screen ports={{ createSession }} />)

    await start('realtime')
    expect(createSession).toHaveBeenCalledWith('realtime')
  })

  it('keeps the guided protocol when the voice room is unavailable', async () => {
    const createSession = vi.fn(async () => {
      throw new Error('LiveKit is not configured')
    })
    render(<Fluency432Screen ports={{ createSession }} />)

    await start()
    expect(
      screen.getByText(/Sessão de voz indisponível: LiveKit is not configured/)
    ).toBeInTheDocument()
    expect(screen.getByRole('timer')).toHaveTextContent('4:00')
    advance(240_000)
    expect(screen.getByRole('heading', { name: 'Feedback entre a rodada 1 e a 2' })).toBeInTheDocument()
  })

  it('shows the 4 → 3 → 2 comparison and the rubric in the summary', async () => {
    const rounds = [1, 2, 3].map((round) => {
      const seconds = [240, 180, 120][round - 1]
      const wpm = round * 100
      return {
        round: round as 1 | 2 | 3,
        seconds,
        angle: ['escopo', 'risco', 'recomendação'][round - 1],
        listenerPt: '',
        turnIndex: round - 1,
        pending: false,
        words: 300,
        wpm,
        meanLengthRun: 4 + round,
        fillersPer100Words: 9 - round,
        longPauseCount: 4 - round,
      }
    })
    render(<Fluency432Screen ports={{ createSession: async () => SESSION }} initialRounds={rounds} />)

    await start()
    fireEvent.click(screen.getByRole('button', { name: 'Encerrar rodada agora' }))
    fireEvent.click(screen.getByRole('button', { name: 'Começar rodada 2' }))
    fireEvent.click(screen.getByRole('button', { name: 'Encerrar rodada agora' }))
    fireEvent.click(screen.getByRole('button', { name: 'Começar rodada 3' }))
    fireEvent.click(screen.getByRole('button', { name: 'Encerrar rodada agora' }))
    scoreRubric(4)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Encerrar a sessão' }))
    })

    expect(screen.getByRole('heading', { name: 'Comparação 4 → 3 → 2' })).toBeInTheDocument()
    expect(screen.getByText(/100\.0 → 300\.0/)).toBeInTheDocument()
    expect(screen.getAllByText(/melhor/).length).toBeGreaterThan(0)
    expect(screen.getByText(/Rubrica \(média 4\)/)).toBeInTheDocument()
  })
})
