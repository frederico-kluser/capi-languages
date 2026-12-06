import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import ReviewQueue from '@/features/review/ReviewQueue'
import type {
  AudioContextLike,
  RecorderPorts,
} from '@/features/review/recorder'
import type { Rating, ReviewCue, ReviewLogged } from '@/features/review/queue'
import type { ReviewPorts } from '@/features/review/useReviewQueue'

/**
 * Component tests of the review queue (ROADMAP T4.3): the cue must be the only
 * thing on screen until the answer is submitted, the reveal must arrive after the
 * submission, the keyboard must drive the flow and "ajustar nota" must write an
 * override. Every side effect is injected; no microphone, no network.
 */

const CUE_A: ReviewCue = {
  cardId: 'card-a',
  kind: 'review',
  promptCue: 'Recuse o prazo do cliente sem parecer evasivo',
  dueAt: '2026-12-01T11:00:00Z',
}

const CUE_B: ReviewCue = {
  cardId: 'card-b',
  kind: 'new',
  promptCue: 'Negocie o escopo do sprint com o comprador',
  dueAt: null,
}

const TARGET = 'I would push back on that deadline, if I were you.'
const ANSWER = 'Um, I would push back in that deadline.'

const PROGRESS = {
  dueTotal: 2,
  newRemaining: 3,
  newLimit: 10,
  doneToday: 1,
  pageSize: 20,
}

function loggedFor(cardId: string, rating: Rating = 3): ReviewLogged {
  return {
    cardId,
    logId: 41,
    rating,
    suggestedRating: rating,
    isOverride: false,
    mode: 'active_drill',
    status: 'active',
    state: 'review',
    dueAt: '2026-12-08T12:00:00Z',
    intervalSeconds: 604800,
    matched: 'good',
    reasonPt: 'Estrutura-alvo presente; sentido preservado.',
    semantic: {
      targetStructurePresent: true,
      meaningOk: true,
      deviations: [
        {
          type: 'wrong_preposition',
          quote: 'push back in',
          expected: 'push back on',
        },
      ],
      modelRating: 3,
      reasonPt: 'A estrutura-alvo apareceu e o sentido se manteve.',
    },
    reveal: {
      targetSentence: TARGET,
      targetIpa: 'aɪ wʊd pʊʃ bæk',
      pbTrapTip: "push back on — não 'push back in'.",
      registers: {
        casual: "I'd push back on that deadline.",
        native: "I'd push back on the deadline, honestly.",
        formal: 'I would respectfully push back on that deadline.',
      },
      audio: [
        { speed: 0.75, url: 'https://minio.test/cards/a/target_0.75.mp3' },
        { speed: 1, url: 'https://minio.test/cards/a/target_1.mp3' },
      ],
      answerTranscript: ANSWER,
      answerAudioUrl: 'https://minio.test/takes/a/take.wav',
    },
  }
}

interface ProcessorHarness {
  onaudioprocess:
    | ((event: {
        inputBuffer: { getChannelData(channel: number): Float32Array }
      }) => void)
    | null
  connect: () => void
  disconnect: () => void
}

function recorderHarness() {
  const state = {
    clock: 0,
    processor: null as ProcessorHarness | null,
    stopped: 0,
  }
  const context: AudioContextLike = {
    sampleRate: 48_000,
    createMediaStreamSource: () => ({ connect: () => undefined }),
    createScriptProcessor: () => {
      const processor: ProcessorHarness = {
        onaudioprocess: null,
        connect: () => undefined,
        disconnect: () => undefined,
      }
      state.processor = processor
      return processor
    },
    destination: {},
    close: async () => undefined,
  }
  const ports: RecorderPorts = {
    getUserMedia: async () => ({
      getTracks: () => [{ stop: () => (state.stopped += 1) }],
    }),
    createContext: () => context,
    createWav: async () =>
      new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/wav' }),
    now: () => state.clock,
    onsetRms: 0.02,
  }
  return {
    ports,
    get clock() {
      return state.clock
    },
    advance(milliseconds: number) {
      state.clock += milliseconds
    },
    speak(level = 0.5) {
      state.processor?.onaudioprocess?.({
        inputBuffer: {
          getChannelData: () => Float32Array.from([level, level]),
        },
      })
    },
    silence() {
      this.speak(0)
    },
    get stoppedTracks() {
      return state.stopped
    },
  }
}

function makePorts(overrides: Partial<ReviewPorts> = {}) {
  const harness = recorderHarness()
  const fetchQueue = vi.fn(async () => ({
    items: [CUE_A, CUE_B],
    progress: PROGRESS,
  }))
  const transcribe = vi.fn(async () => ANSWER)
  const submitAnswer = vi.fn(async (cardId: string) => loggedFor(cardId, 3))
  const submitOverride = vi.fn(async (cardId: string, rating: Rating) => ({
    ...loggedFor(cardId, rating),
    rating,
    suggestedRating: null,
    isOverride: true,
    semantic: null,
    reasonPt: 'Nota ajustada manualmente por você.',
  }))
  const playAudio = vi.fn()
  const ports: ReviewPorts = {
    fetchQueue,
    transcribe,
    submitAnswer,
    submitOverride,
    playAudio,
    recorder: harness.ports,
    now: () => harness.clock,
    ...overrides,
  }
  return {
    ports,
    harness,
    fetchQueue,
    transcribe,
    submitAnswer,
    submitOverride,
    playAudio,
  }
}

async function recordAndSubmit(harness: ReturnType<typeof recorderHarness>) {
  fireEvent.click(screen.getByRole('button', { name: 'Gravar resposta' }))
  await waitFor(() => expect(screen.getByText(/Gravando/)).toBeInTheDocument())
  harness.advance(400)
  harness.speak()
  harness.advance(1200)
  fireEvent.click(screen.getByRole('button', { name: 'Parar gravação' }))
  await waitFor(() => expect(screen.getByText(/Gravado/)).toBeInTheDocument())
  fireEvent.click(screen.getByRole('button', { name: 'Avaliar' }))
  await waitFor(() => expect(screen.getByText(TARGET)).toBeInTheDocument())
}

describe('ReviewQueue — cue before the answer', () => {
  it('shows only the Portuguese situational cue', async () => {
    const { ports } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)

    expect(await screen.findByText(CUE_A.promptCue)).toBeInTheDocument()
    expect(screen.queryByText(TARGET)).toBeNull()
    expect(screen.queryByText(/I would push back/)).toBeNull()
    expect(screen.queryByText('Alvo')).toBeNull()
    expect(screen.queryByRole('button', { name: /Ouvir/ })).toBeNull()
    expect(screen.queryByText(/Casual/)).toBeNull()
    expect(screen.getByText(/O alvo aparece depois/)).toBeInTheDocument()
  })

  it('shows the queue progress and the new-card budget', async () => {
    const { ports } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)

    await screen.findByText(CUE_A.promptCue)
    expect(screen.getByRole('progressbar')).toHaveAttribute(
      'aria-valuenow',
      '0'
    )
    expect(screen.getByText('Restantes')).toBeInTheDocument()
    expect(screen.getByText('2')).toBeInTheDocument()
    expect(screen.getByText('Feitas hoje')).toBeInTheDocument()
    expect(screen.getByText('1')).toBeInTheDocument()
    expect(screen.getByText('3')).toBeInTheDocument()
    expect(screen.getByText('/10')).toBeInTheDocument()
  })

  it('measures the speech onset from the cue and sends the answer', async () => {
    const { ports, harness, transcribe, submitAnswer } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)
    fireEvent.click(screen.getByRole('button', { name: 'Gravar resposta' }))
    await waitFor(() =>
      expect(screen.getByText(/Gravando/)).toBeInTheDocument()
    )
    harness.advance(400)
    harness.speak()
    harness.advance(1200)
    fireEvent.click(screen.getByRole('button', { name: 'Parar gravação' }))
    await waitFor(() => expect(screen.getByText(/Gravado/)).toBeInTheDocument())

    expect(screen.getByText(/fala aos 0,4 s/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Avaliar' }))
    await waitFor(() => expect(screen.getByText(TARGET)).toBeInTheDocument())

    expect(transcribe).toHaveBeenCalledTimes(1)
    expect(submitAnswer).toHaveBeenCalledWith(
      'card-a',
      expect.objectContaining({ transcript: ANSWER, onsetLatencyMs: 400 })
    )
  })
})

describe('ReviewQueue — reveal after the submission', () => {
  it('reveals the target, the registers, both audio speeds and the diff', async () => {
    const { ports, harness } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)
    await recordAndSubmit(harness)

    expect(screen.getByText(TARGET)).toBeInTheDocument()
    expect(screen.getByText(/aɪ wʊd pʊʃ bæk/)).toBeInTheDocument()
    expect(
      screen.getByText("I'd push back on that deadline.")
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Ouvir 0,75x' })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ouvir 1x' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Sua gravação' })).toHaveAttribute(
      'href',
      'https://minio.test/takes/a/take.wav'
    )

    // The diff: typed label, what was said, what the target expects.
    expect(screen.getByText('preposição')).toBeInTheDocument()
    expect(screen.getByText('push back in')).toBeInTheDocument()
    expect(screen.getByText('push back on')).toBeInTheDocument()
    expect(screen.getByTestId('review-reason')).toHaveTextContent(
      'Estrutura-alvo presente; sentido preservado.'
    )
    expect(screen.getByText('Sugestão: Bom')).toBeInTheDocument()
    expect(screen.queryByText(CUE_A.promptCue)).toBeNull()
  })

  it('updates the counters after the answer', async () => {
    const { ports, harness } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)
    await recordAndSubmit(harness)

    expect(screen.getByRole('progressbar')).toHaveAttribute(
      'aria-valuenow',
      '1'
    )
    expect(screen.getByText('Feitas hoje')).toBeInTheDocument()
    expect(screen.getByText('2')).toBeInTheDocument()
  })

  it('keeps the recording when the transcription fails and allows a retry', async () => {
    const failing = vi.fn(async () => {
      throw new Error('STT error 502')
    })
    const { ports, harness } = makePorts({ transcribe: failing })

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)
    fireEvent.click(screen.getByRole('button', { name: 'Gravar resposta' }))
    await waitFor(() =>
      expect(screen.getByText(/Gravando/)).toBeInTheDocument()
    )
    harness.advance(400)
    harness.speak()
    fireEvent.click(screen.getByRole('button', { name: 'Parar gravação' }))
    await waitFor(() => expect(screen.getByText(/Gravado/)).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: 'Avaliar' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('STT error 502')
    expect(screen.getByRole('button', { name: 'Avaliar' })).toBeEnabled()
    expect(screen.queryByText(TARGET)).toBeNull()

    // The learner can record again instead of being stuck with the clip.
    fireEvent.click(screen.getByRole('button', { name: 'Gravar resposta' }))
    await waitFor(() =>
      expect(screen.getByText(/Gravando/)).toBeInTheDocument()
    )
  })
})

describe('ReviewQueue — keyboard', () => {
  it('drives record, submit, replay and the rating override', async () => {
    const { ports, harness, playAudio, submitOverride } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)

    fireEvent.keyDown(window, { key: ' ' })
    await waitFor(() =>
      expect(screen.getByText(/Gravando/)).toBeInTheDocument(),
      { timeout: 5000 },
    )
    harness.advance(2000)
    harness.speak()
    harness.advance(500)
    fireEvent.keyDown(window, { key: ' ' })
    await waitFor(() => expect(screen.getByText(/Gravado/)).toBeInTheDocument(), {
      timeout: 5000,
    })

    fireEvent.keyDown(window, { key: 'Enter' })
    await waitFor(() => expect(screen.getByText(TARGET)).toBeInTheDocument(), {
      timeout: 5000,
    })

    fireEvent.keyDown(window, { key: 'r' })
    expect(playAudio).toHaveBeenCalledWith(
      'https://minio.test/cards/a/target_1.mp3'
    )

    fireEvent.keyDown(window, { key: '1' })
    await waitFor(() =>
      expect(submitOverride).toHaveBeenCalledWith('card-a', 1),
      { timeout: 5000 },
    )
  })

  it('advances to the next card with Enter and finishes the queue', async () => {
    const { ports, harness } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)
    await recordAndSubmit(harness)

    fireEvent.keyDown(window, { key: 'Enter' })
    expect(await screen.findByText(CUE_B.promptCue)).toBeInTheDocument()
    expect(screen.queryByText(TARGET)).toBeNull()

    await recordAndSubmit(harness)
    fireEvent.keyDown(window, { key: 'Enter' })
    expect(await screen.findByText('Fila concluída.')).toBeInTheDocument()
  })

  it('ignores Space while a button has focus', async () => {
    const { ports, harness } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    const record = await screen.findByRole('button', {
      name: 'Gravar resposta',
    })

    fireEvent.keyDown(record, { key: ' ' })

    expect(screen.queryByText(/Gravando/)).toBeNull()
    expect(harness.stoppedTracks).toBe(0)
  })
})

describe('ReviewQueue — ajustar nota', () => {
  it('writes an override and marks the final rating', async () => {
    const { ports, harness, submitOverride } = makePorts()

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)
    await recordAndSubmit(harness)

    fireEvent.click(screen.getByRole('button', { name: /1 · De novo/ }))

    await waitFor(() =>
      expect(submitOverride).toHaveBeenCalledWith('card-a', 1)
    )
    expect(
      await screen.findByText(/final: De novo \(ajustada\)/)
    ).toBeInTheDocument()
    expect(screen.getByText('Nota ajustada para 1.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /1 · De novo/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    )
    // The reveal survives the override: same target, same answer.
    expect(screen.getByText(TARGET)).toBeInTheDocument()
  })

  it('reports an override failure without losing the reveal', async () => {
    const failing = vi.fn(async () => {
      throw new Error('override falhou')
    })
    const { ports, harness } = makePorts({ submitOverride: failing })

    render(<ReviewQueue studyPlanId={1} ports={ports} />)
    await screen.findByText(CUE_A.promptCue)
    await recordAndSubmit(harness)

    fireEvent.click(screen.getByRole('button', { name: /2 · Difícil/ }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'override falhou'
    )
    expect(screen.getByText(TARGET)).toBeInTheDocument()
  })
})
