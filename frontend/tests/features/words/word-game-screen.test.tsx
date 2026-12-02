import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import { WordGameScreen } from '@/features/words/WordGameScreen'
import type {
  AnswerInput,
  Clip,
  Feedback,
  GameSession,
  MicRecorder,
  PronounceResult,
  Round,
  SessionSummary,
  WordGamePorts,
} from '@/features/words'

/**
 * Component tests of the game screen (ROADMAP §4.5, T4.6).
 *
 * The audio is **mocked**: `playAudio` is a fake port that resolves at once, and
 * the clock comes from an injected `now`, so the reaction time and the always
 * visible timer are asserted without a real `<audio>` element or a real clock.
 */

const SESSION: GameSession = {
  sessionId: '11111111-1111-1111-1111-111111111111',
  mode: 'endless',
  startedAt: '2026-12-01T12:00:00Z',
  endedAt: null,
  durationS: null,
  stats: { wordsSeen: 0, wordsCorrect: 0, bestStreak: 0, medianRtMs: null },
}

const CLIP: Clip = {
  voice: 'v-us-1',
  accent: 'us',
  url: 'https://audio.test/ship.mp3',
  speed: 1,
}

const SLOW_CLIP: Clip = {
  voice: 'v-us-1',
  accent: 'us',
  url: 'https://audio.test/ship-slow.mp3',
  speed: 0.75,
}

const ROUND: Round = {
  wordId: '22222222-2222-2222-2222-222222222222',
  position: 0,
  queue: 'new',
  audio: CLIP,
  slow: SLOW_CLIP,
  slowSpeed: 0.75,
  steps: [
    { step: 'listen', options: ['ship', 'sheep', 'shed', 'shin'] },
    { step: 'translate', options: ['navio', 'ovelha', 'galpão', 'canela'] },
  ],
  pronunciation: { enabled: false, availableIn: 'T6.5', affectsRating: false },
}

const WORD = {
  term: 'ship',
  ipa: '/ʃɪp/',
  pos: 'noun',
  translationMain: 'navio',
  translationsAccepted: [],
  exampleEn: 'The ship left the harbour.',
  examplePt: 'O navio deixou o porto.',
  falseFriendNote: null,
}

const SUMMARY: SessionSummary = {
  sessionId: SESSION.sessionId,
  endedAt: '2026-12-01T12:05:00Z',
  alreadyEnded: false,
  stats: { wordsSeen: 3, wordsCorrect: 2, bestStreak: 2, medianRtMs: 1100 },
}

function feedbackFor(
  input: AnswerInput,
  overrides: Partial<Feedback> = {}
): Feedback {
  const finished = input.step === 'translate'
  return {
    answerId: 1,
    wordId: input.wordId,
    step: input.step,
    isCorrect: true,
    chosen: input.chosen,
    correctOption: input.step === 'listen' ? 'ship' : 'navio',
    roundFinished: finished,
    nextStep: finished ? null : 'translate',
    requeueAfter: null,
    review: finished
      ? {
          wordId: input.wordId,
          logId: 9,
          entry: 'good',
          rating: 3,
          mode: 'game_new',
          wasNew: true,
          state: 'learning',
          dueAt: '2026-12-02T12:00:00Z',
          intervalSeconds: 86400,
          stability: 2.5,
          difficulty: 5.1,
        }
      : null,
    word: WORD,
    stats: {
      wordsSeen: 1,
      wordsCorrect: finished ? 1 : 0,
      bestStreak: finished ? 1 : 0,
      medianRtMs: 1100,
    },
    ...overrides,
  }
}

interface Harness {
  ports: WordGamePorts
  clock: () => number
  advanceClock: (milliseconds: number) => void
  playAudio: ReturnType<typeof vi.fn>
}

function harness(overrides: Partial<WordGamePorts> = {}): Harness {
  let current = 0
  const playAudio = vi.fn(async () => undefined)
  const ports: WordGamePorts = {
    startSession: vi.fn(async () => SESSION),
    nextWord: vi.fn(async () => ROUND),
    answer: vi.fn(async (input: AnswerInput) => feedbackFor(input)),
    endSession: vi.fn(async () => SUMMARY),
    reportAmbiguous: vi.fn(async () => ({
      wordId: ROUND.wordId,
      step: 'listen' as const,
      optionText: 'sheep',
      reportedAmbiguous: 1,
      removed: false,
    })),
    playAudio,
    now: () => current,
    ...overrides,
  }
  return {
    ports,
    clock: () => current,
    advanceClock: (milliseconds: number) => {
      current += milliseconds
    },
    playAudio,
  }
}

async function startMatch(ports: WordGamePorts, mode = 'Infinito') {
  render(<WordGameScreen ports={ports} />)
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: mode }))
  })
}

describe('WordGameScreen', () => {
  it('starts a match and plays the drawn voice of the first step', async () => {
    const { ports, playAudio } = harness()
    await startMatch(ports)

    expect(ports.startSession).toHaveBeenCalledWith('endless')
    expect(ports.nextWord).toHaveBeenCalledWith(SESSION.sessionId)
    expect(playAudio).toHaveBeenCalledWith(CLIP)
    expect(
      screen.getByText(/Etapa 1 · ouça e escolha a palavra/)
    ).toBeInTheDocument()
    for (const option of ROUND.steps[0].options) {
      expect(screen.getByRole('button', { name: option })).toBeEnabled()
    }
    expect(screen.getByText(/voz us/)).toBeInTheDocument()
  })

  it('advances listen → translate and grades the appearance at the end', async () => {
    const { ports, advanceClock } = harness()
    await startMatch(ports)

    advanceClock(1200)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'ship' }))
    })

    expect(ports.answer).toHaveBeenCalledWith(
      expect.objectContaining({
        step: 'listen',
        chosen: 'ship',
        rtMs: 1200,
        replays: 0,
      })
    )
    expect(screen.getByText(/Certo/)).toBeInTheDocument()
    expect(screen.getByTestId('reaction-time')).toHaveTextContent('1,20 s')

    advanceClock(800)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })

    expect(screen.getByText(/Etapa 2 · tradução/)).toBeInTheDocument()
    expect(screen.getByText('ship')).toBeInTheDocument()
    for (const option of ROUND.steps[1].options) {
      expect(screen.getByRole('button', { name: option })).toBeEnabled()
    }

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'navio' }))
    })
    expect(ports.answer).toHaveBeenLastCalledWith(
      expect.objectContaining({ step: 'translate', chosen: 'navio' })
    )
    expect(screen.getByText(/nota good/)).toBeInTheDocument()
  })

  it('shows the factual feedback of a wrong answer with the right option and the requeue', async () => {
    const { ports } = harness({
      answer: vi.fn(async (input: AnswerInput) =>
        feedbackFor(input, {
          isCorrect: false,
          roundFinished: true,
          nextStep: null,
          requeueAfter: 4,
          review: null,
          correctOption: 'ship',
        })
      ),
    })
    await startMatch(ports)

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'sheep' }))
    })

    expect(screen.getByText(/Errado/)).toBeInTheDocument()
    expect(screen.getByText('Resposta certa: ship')).toBeInTheDocument()
    expect(screen.getByText(/ʃɪp/)).toBeInTheDocument()
    expect(screen.getByText(/O navio deixou o porto/)).toBeInTheDocument()
    expect(screen.getByText(/volta depois de 4 outras/)).toBeInTheDocument()
  })

  it('answers with the keyboard: 1–4 picks, space replays and enter continues', async () => {
    const { ports, playAudio } = harness()
    await startMatch(ports)

    await act(async () => {
      fireEvent.keyDown(window, { key: ' ' })
    })
    await waitFor(() => expect(playAudio).toHaveBeenCalledTimes(2))
    expect(screen.getByText(/repetições 1/)).toBeInTheDocument()

    await act(async () => {
      fireEvent.keyDown(window, { key: '1' })
    })
    expect(ports.answer).toHaveBeenCalledWith(
      expect.objectContaining({ chosen: 'ship', replays: 1 })
    )

    await act(async () => {
      fireEvent.keyDown(window, { key: 'Enter' })
    })
    expect(screen.getByText(/Etapa 2 · tradução/)).toBeInTheDocument()
  })

  it('replays the 0.75x clip from its own control', async () => {
    const { ports, playAudio } = harness()
    await startMatch(ports)

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Ouvir em 0,75x' }))
    })
    await waitFor(() => expect(playAudio).toHaveBeenLastCalledWith(SLOW_CLIP))
  })

  it('reports an ambiguous option', async () => {
    const { ports } = harness()
    await startMatch(ports)

    await act(async () => {
      fireEvent.click(
        screen.getByRole('button', { name: 'Opção ambígua: sheep' })
      )
    })

    expect(ports.reportAmbiguous).toHaveBeenCalledWith({
      wordId: ROUND.wordId,
      step: 'listen',
      option: 'sheep',
    })
    expect(screen.getByText(/Reporte registrado/)).toBeInTheDocument()
  })

  it('always shows the clock and counts down in time attack', async () => {
    vi.useFakeTimers()
    try {
      const { ports, advanceClock } = harness()
      render(<WordGameScreen ports={ports} />)
      await act(async () => {
        fireEvent.click(
          screen.getByRole('button', { name: 'Contra o relógio · 60 s' })
        )
      })
      await act(async () => {
        vi.advanceTimersByTime(250)
      })
      expect(screen.getByLabelText('Restante')).toHaveTextContent('01:00')

      advanceClock(3000)
      await act(async () => {
        vi.advanceTimersByTime(250)
      })
      expect(screen.getByLabelText('Restante')).toHaveTextContent('00:57')
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps the clock visible in endless mode', async () => {
    vi.useFakeTimers()
    try {
      const { ports, advanceClock } = harness()
      render(<WordGameScreen ports={ports} />)
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: 'Infinito' }))
      })
      expect(screen.getByLabelText('Cronômetro')).toHaveTextContent('00:00')

      advanceClock(4000)
      await act(async () => {
        vi.advanceTimersByTime(250)
      })
      expect(screen.getByLabelText('Cronômetro')).toHaveTextContent('00:04')
    } finally {
      vi.useRealTimers()
    }
  })

  it('ends the match when the bank is exhausted', async () => {
    const { ports } = harness({
      nextWord: vi
        .fn()
        .mockResolvedValueOnce(ROUND)
        .mockResolvedValueOnce(null),
    })
    await startMatch(ports)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'ship' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'navio' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })
    expect(ports.endSession).toHaveBeenCalledWith(SESSION.sessionId)
    expect(screen.getByText(/Partida encerrada/)).toBeInTheDocument()
    expect(screen.getByText(/Nenhuma palavra jogável/)).toBeInTheDocument()
  })

  it('closes the match from the stop button', async () => {
    const { ports } = harness()
    await startMatch(ports)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Encerrar' }))
    })
    expect(ports.endSession).toHaveBeenCalledWith(SESSION.sessionId)
    expect(screen.getByText(/Partida encerrada/)).toBeInTheDocument()
  })

  it('shows the factual error returned by the backend', async () => {
    const { ports } = harness({
      answer: vi.fn(async () => {
        throw new Error('word 2222: no valid listen set')
      }),
    })
    await startMatch(ports)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'ship' }))
    })
    expect(screen.getByRole('alert')).toHaveTextContent('no valid listen set')
  })

  it('keeps the pronunciation step hidden when the T6.5 flag is off', async () => {
    const { ports } = harness()
    const { unmount } = render(<WordGameScreen ports={ports} />)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Infinito' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'ship' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'navio' }))
    })
    expect(screen.queryByText(/Etapa 3/)).toBeNull()
    expect(
      screen.getByRole('button', { name: 'Continuar' })
    ).toBeInTheDocument()
    unmount()
  })

  it('shows the optional pronunciation step after the translation when the flag is on', async () => {
    const flaggedRound: Round = {
      ...ROUND,
      pronunciation: { enabled: true, availableIn: 'T6.5', affectsRating: false },
    }
    const { ports } = harness({
      nextWord: vi.fn(async () => flaggedRound),
    })
    const start = vi.fn(async () => undefined)
    const stop = vi.fn(async () => ({
      blob: new Blob(['wav'], { type: 'audio/wav' }),
      durationMs: 700,
    }))
    const recorder: MicRecorder = { start, stop, cancel: vi.fn() }
    const pronouncePort = vi.fn(
      async (): Promise<PronounceResult> => ({
        answerId: 3,
        sessionId: SESSION.sessionId,
        wordId: ROUND.wordId,
        term: 'ship',
        expectedIpa: 'ʃɪp',
        heardIpa: 'ʃip',
        accuracyScore: 42,
        isCorrect: false,
        verdict: 'attention',
        indicative: true,
        affectsRating: false,
        engine: 'capt_primary',
        hints: [],
        rtMs: null,
        pronouncedAt: '2026-12-01T12:00:00Z',
        latencyMs: 30,
        requests: 1,
        alreadyAnswered: false,
        ratingNote: 'Nota indicativa (ADR-012).',
        practiceActivity: null,
      })
    )
    render(
      <WordGameScreen
        ports={ports}
        pronunciationEnabled
        pronouncePort={pronouncePort}
        recorderFactory={() => recorder}
      />
    )
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Infinito' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'ship' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })
    expect(screen.queryByText(/Etapa 3/)).toBeNull()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'navio' }))
    })
    expect(screen.getByText(/Etapa 3 · fale a palavra/)).toBeInTheDocument()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Gravar a palavra' }))
    })
    expect(start).toHaveBeenCalledTimes(1)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Parar e avaliar' }))
    })
    await waitFor(() => expect(pronouncePort).toHaveBeenCalledTimes(1))
    expect(pronouncePort).toHaveBeenCalledWith(
      expect.objectContaining({
        sessionId: SESSION.sessionId,
        wordId: ROUND.wordId,
      })
    )
    expect(screen.getByTestId('expected-ipa')).toHaveTextContent('ʃɪp')
    expect(screen.getByText(/Precisa de atenção/)).toBeInTheDocument()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })
    await waitFor(() => expect(ports.nextWord).toHaveBeenCalledTimes(2))
  })

  it('skips the optional pronunciation step and moves to the next word', async () => {
    const flaggedRound: Round = {
      ...ROUND,
      pronunciation: { enabled: true, availableIn: 'T6.5', affectsRating: false },
    }
    const { ports } = harness({
      nextWord: vi.fn(async () => flaggedRound),
    })
    render(<WordGameScreen ports={ports} pronunciationEnabled />)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Infinito' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'ship' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'navio' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Pular' }))
    })
    await waitFor(() => expect(ports.nextWord).toHaveBeenCalledTimes(2))
  })
})
