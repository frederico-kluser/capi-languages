import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import { StudioApiError } from '@/features/studio/api'
import { TakeStudio } from '@/features/studio/TakeStudio'
import type { TakeStudioPorts } from '@/features/studio/useTakeStudio'
import type {
  HistoryTake,
  Progression,
  StudioOpen,
  Take,
  TakeAudit,
  TakeEvaluation,
} from '@/features/studio/types'
import type { RecorderPorts } from '@/features/_shared/audio'

/**
 * Component tests of the Take Studio (ROADMAP T6.1): the audited sentence with the
 * amber/red bands and the IPA tooltip, the three registers, the guide audio at
 * three speeds, "Gravar novo take" with the synchronous re-evaluation, the history
 * with the best score, the 0,75x → 1,0x progression, the 5–8 repetition cap with
 * the fatigue warning and the Again/Hard seam. Every side effect is injected: no
 * microphone, no network.
 */

const CARD_ID = 'card-a'
const ATTEMPT = 'attempt-a'
const KEY = 'key-1'

const AUDIT: TakeAudit = {
  sentence: 'The ship left.',
  words: [
    {
      index: 0,
      token: 'The',
      word: 'the',
      score: 100,
      mark: 'none',
      expectedIpa: 'ðə',
      heardIpa: 'ðə',
      taxonomy: null,
      rule: null,
      pbHint: null,
    },
    {
      index: 1,
      token: 'ship',
      word: 'ship',
      score: 74,
      mark: 'amber',
      expectedIpa: 'ʃɪp',
      heardIpa: 'ʃip',
      taxonomy: 'vowel_collapse',
      rule: 'vowel_i_ih_merge',
      pbHint: 'Tensa é longa e espalhada; frouxa é curta.',
    },
    {
      index: 2,
      token: 'left.',
      word: 'left',
      score: 42,
      mark: 'red',
      expectedIpa: 'lɛft',
      heardIpa: 'lɛftʃ',
      taxonomy: 'pb_palatalization',
      rule: 'palatalization_final_t',
      pbHint: 'O /t/ final não vira /tʃ/.',
    },
  ],
  deviations: [
    {
      taxonomy: 'vowel_collapse',
      word: 'ship',
      expectedIpa: 'ɪ',
      heardIpa: 'i',
      score: 40,
      rule: 'vowel_i_ih_merge',
      pbHint: 'Tensa é longa e espalhada; frouxa é curta.',
    },
  ],
  tips: ['Tensa é longa e espalhada; frouxa é curta.'],
  overall: {
    accuracyScore: 58,
    fluencyScore: 88,
    completenessScore: 100,
    prosodyScore: 81,
    pronScore: null,
  },
}

const HISTORY_ROW: HistoryTake = {
  takeId: 'take-1',
  score: 58,
  register: 'casual',
  guideSpeed: 0.75,
  createdAt: '2026-12-01T18:00:00Z',
  latencyMs: 820,
  isBest: true,
}

function progression(overrides: Partial<Progression> = {}): Progression {
  return {
    guideSpeeds: [0.75, 1, 1.15],
    targetScore: 80,
    nextSpeed: 0.75,
    minReps: 5,
    maxReps: 8,
    reps: 1,
    fatigue: false,
    suggestOtherPassage: false,
    canTakeMore: true,
    targetReached: false,
    ...overrides,
  }
}

function take(overrides: Partial<Take> = {}): Take {
  return {
    takeId: 'take-1',
    cardId: CARD_ID,
    attemptId: ATTEMPT,
    register: 'casual',
    guideSpeed: 0.75,
    score: 58,
    bestScore: 58,
    isBest: true,
    targetReached: false,
    createdAt: '2026-12-01T18:00:00Z',
    latencyMs: 820,
    requests: 2,
    audioUrl: 'https://minio.test/takes/a/take.wav',
    audit: AUDIT,
    ...overrides,
  }
}

function studio(overrides: Partial<StudioOpen> = {}): StudioOpen {
  return {
    card: {
      cardId: CARD_ID,
      status: 'active',
      promptCue: 'Peça o prazo revisado sem parecer evasivo',
      targetSentence: 'The ship left.',
      targetIpa: 'ðə ʃɪp lɛft',
      pbTrapTip: "'ship' — não 'sheep'.",
    },
    variants: [
      {
        register: 'target',
        text: 'The ship left.',
        audio: [{ speed: 1, url: 'https://minio.test/cards/a/target_1.mp3' }],
      },
      {
        register: 'casual',
        text: 'The ship took off.',
        audio: [
          { speed: 0.75, url: 'https://minio.test/cards/a/casual_0.75.mp3' },
          { speed: 1, url: 'https://minio.test/cards/a/casual_1.mp3' },
          { speed: 1.15, url: 'https://minio.test/cards/a/casual_1.15.mp3' },
        ],
      },
      {
        register: 'native',
        text: 'The ship has left.',
        audio: [{ speed: 1, url: 'https://minio.test/cards/a/native_1.mp3' }],
      },
    ],
    attemptId: ATTEMPT,
    history: {
      takes: [HISTORY_ROW],
      count: 1,
      bestScore: 58,
      bestTakeId: 'take-1',
    },
    progression: progression(),
    latest: take(),
    ...overrides,
  }
}

function evaluation(overrides: Partial<TakeEvaluation> = {}): TakeEvaluation {
  return {
    take: take({
      takeId: 'take-2',
      score: 88,
      bestScore: 88,
      isBest: true,
      register: 'native',
      guideSpeed: 0.75,
      targetReached: true,
      audit: { ...AUDIT, overall: { ...AUDIT.overall, accuracyScore: 88 } },
    }),
    history: {
      takes: [
        {
          ...HISTORY_ROW,
          takeId: 'take-2',
          score: 88,
          isBest: true,
          register: 'native',
        },
        { ...HISTORY_ROW, isBest: false },
      ],
      count: 2,
      bestScore: 88,
      bestTakeId: 'take-2',
    },
    progression: progression({
      reps: 2,
      nextSpeed: 1,
      targetReached: true,
      canTakeMore: true,
    }),
    evidence: {},
    idempotentReplay: false,
    ...overrides,
  }
}

function recorderHarness() {
  const state = {
    clock: 0,
    processor: null as {
      onaudioprocess:
        | ((event: {
            inputBuffer: { getChannelData(channel: number): Float32Array }
          }) => void)
        | null
      connect: () => void
      disconnect: () => void
    } | null,
    microphones: 0,
  }
  const ports: RecorderPorts = {
    getUserMedia: async () => {
      state.microphones += 1
      return { getTracks: () => [{ stop: () => undefined }] }
    },
    createContext: () => ({
      sampleRate: 48_000,
      createMediaStreamSource: () => ({ connect: () => undefined }),
      createScriptProcessor: () => {
        const processor = {
          onaudioprocess: null as
            | ((event: {
                inputBuffer: { getChannelData(channel: number): Float32Array }
              }) => void)
            | null,
          connect: () => undefined,
          disconnect: () => undefined,
        }
        state.processor = processor
        return processor
      },
      destination: {},
      close: async () => undefined,
    }),
    createWav: async () =>
      new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/wav' }),
    now: () => state.clock,
  }
  return {
    ports,
    get microphones() {
      return state.microphones
    },
    speak(level = 0.5) {
      state.clock += 500
      state.processor?.onaudioprocess?.({
        inputBuffer: {
          getChannelData: () => Float32Array.from([level, level]),
        },
      })
    },
  }
}

function playerHarness() {
  const played: string[] = []
  return {
    played,
    ports: {
      createAudio: (url: string) => ({
        play: async () => {
          played.push(url)
        },
        pause: () => undefined,
      }),
      onError: () => undefined,
    },
  }
}

const BASE_STUDIO = studio()

function renderStudio(
  ports: TakeStudioPorts,
  props: Record<string, unknown> = {}
) {
  return render(<TakeStudio cardId={CARD_ID} ports={ports} {...props} />)
}

async function waitForReady() {
  await screen.findByText('Estúdio de Takes')
  await screen.findByText('Peça o prazo revisado sem parecer evasivo')
}

async function recordTake(harness: ReturnType<typeof recorderHarness>) {
  fireEvent.click(screen.getByRole('button', { name: 'Gravar novo take' }))
  await screen.findByRole('button', { name: 'Parar e avaliar' })
  harness.speak()
  fireEvent.click(screen.getByRole('button', { name: 'Parar e avaliar' }))
}

describe('TakeStudio', () => {
  it('opens with the audited sentence, the registers and the guide clips', async () => {
    renderStudio({ load: async () => BASE_STUDIO })
    await waitForReady()

    expect(screen.getByRole('radio', { name: 'Casual' })).toHaveAttribute(
      'aria-checked',
      'true'
    )
    expect(screen.getByRole('radio', { name: 'Nativo' })).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Ouvir o áudio-guia em 0,75x' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Ouvir o áudio-guia em 1,0x' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Ouvir o áudio-guia em 1,15x' })
    ).toBeInTheDocument()
    expect(screen.getByText("'ship' — não 'sheep'.")).toBeInTheDocument()
    expect(screen.getByText('Histórico')).toBeInTheDocument()
    expect(screen.getByText(/melhor nota 58,0/)).toBeInTheDocument()
  })

  it('renders amber and red marks with the expected vs heard IPA tooltip', async () => {
    renderStudio({ load: async () => BASE_STUDIO })
    await waitForReady()

    const amber = screen.getByRole('button', { name: /^ship: 74,0/ })
    expect(amber.getAttribute('aria-label')).toContain('esperado /ʃɪp/')
    expect(amber.getAttribute('aria-label')).toContain('ouvido /ʃip/')
    const red = screen.getByRole('button', { name: /^left.: 42,0/ })

    fireEvent.click(red)

    const tooltip = await screen.findByRole('tooltip')
    expect(tooltip).toHaveTextContent('/lɛft/')
    expect(tooltip).toHaveTextContent('/lɛftʃ/')
    expect(tooltip).toHaveTextContent('O /t/ final não vira /tʃ/.')
    expect(tooltip).toHaveTextContent('Abaixo de 70')

    fireEvent.click(screen.getByRole('button', { name: 'Fechar dica' }))
    await waitFor(() => {
      expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    })

    fireEvent.click(amber)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Entre 70 e 79'
    )
  })

  it('plays the guide audio of the chosen speed', async () => {
    const player = playerHarness()
    renderStudio({ load: async () => BASE_STUDIO, player: player.ports })
    await waitForReady()

    fireEvent.click(
      screen.getByRole('button', { name: 'Ouvir o áudio-guia em 1,0x' })
    )

    await waitFor(() => {
      expect(player.played).toEqual(['https://minio.test/cards/a/casual_1.mp3'])
    })
    expect(
      screen.getByRole('button', { name: 'Ouvir o áudio-guia em 1,0x' })
    ).toHaveTextContent('tocando')
  })

  it('records a take against the selected register and shows the fast result', async () => {
    const harness = recorderHarness()
    const submit = vi.fn(async () => evaluation())
    renderStudio({
      load: async () => BASE_STUDIO,
      submit,
      recorder: harness.ports,
      newIdempotencyKey: () => KEY,
    })
    await waitForReady()

    fireEvent.click(screen.getByRole('radio', { name: 'Nativo' }))
    expect(screen.getByRole('radio', { name: 'Nativo' })).toHaveAttribute(
      'aria-checked',
      'true'
    )
    await recordTake(harness)

    await waitFor(() => expect(submit).toHaveBeenCalledTimes(1))
    const input = (
      submit.mock.calls[0] as unknown as [string, Record<string, unknown>]
    )[1]
    expect(input.register).toBe('native')
    expect(input.attemptId).toBe(ATTEMPT)
    // Nativo has only the 1,0x clip, so the take is recorded at that speed.
    expect(input.guideSpeed).toBe(1)
    expect(input.idempotencyKey).toBe(KEY)
    expect(harness.microphones).toBe(1)

    expect((await screen.findAllByText('88,0')).length).toBeGreaterThan(0)
    expect(screen.getByText(/Alvo atingido/)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Ouvir o áudio-guia em 1,0x' })
    ).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText(/melhor nota 88,0/)).toBeInTheDocument()
  })

  it('does not submit a take that was never recorded', async () => {
    const harness = recorderHarness()
    const submit = vi.fn(async () => evaluation())
    renderStudio({
      load: async () => BASE_STUDIO,
      submit,
      recorder: harness.ports,
    })
    await waitForReady()

    fireEvent.click(screen.getByRole('button', { name: 'Gravar novo take' }))
    await screen.findByRole('button', { name: 'Parar e avaliar' })
    fireEvent.click(screen.getByRole('button', { name: 'Parar e avaliar' }))

    expect(await screen.findByText(/Nada foi gravado/)).toBeInTheDocument()
    expect(submit).not.toHaveBeenCalled()
  })

  it('keeps the best score of the history visible', async () => {
    const history = {
      takes: [
        {
          ...HISTORY_ROW,
          takeId: 'take-2',
          score: 88,
          isBest: true,
          register: 'native',
        },
        { ...HISTORY_ROW, takeId: 'take-1', score: 58, isBest: false },
      ],
      count: 2,
      bestScore: 88,
      bestTakeId: 'take-2',
    } satisfies StudioOpen['history']
    renderStudio({ load: async () => studio({ history, latest: take() }) })
    await waitForReady()

    expect(screen.getByText(/melhor nota 88,0/)).toBeInTheDocument()
    expect(screen.getByText('88,0')).toBeInTheDocument()
    expect(screen.getAllByText('58,0').length).toBeGreaterThan(0)
    expect(screen.getAllByText('melhor').length).toBeGreaterThan(0)
  })

  it('warns about fatigue and refuses a new take at the repetition cap', async () => {
    const capped = studio({
      progression: progression({
        reps: 8,
        fatigue: true,
        suggestOtherPassage: true,
        canTakeMore: false,
      }),
    })
    renderStudio({ load: async () => capped })
    await waitForReady()

    expect(screen.getByText(/Troque de trecho/)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Gravar novo take' })
    ).toBeDisabled()
    expect(screen.getByText(/8\/8 repetições/)).toBeInTheDocument()
  })

  it('retries the same take with the same idempotency key', async () => {
    const harness = recorderHarness()
    const submit = vi
      .fn()
      .mockRejectedValueOnce(new StudioApiError('CAPT indisponível', 502))
      .mockResolvedValueOnce(evaluation())
    renderStudio({
      load: async () => BASE_STUDIO,
      submit,
      recorder: harness.ports,
      newIdempotencyKey: () => KEY,
    })
    await waitForReady()

    await recordTake(harness)

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'CAPT indisponível'
    )
    fireEvent.click(
      screen.getByRole('button', { name: 'Reavaliar o mesmo take' })
    )

    await waitFor(() => expect(submit).toHaveBeenCalledTimes(2))
    const first = (
      submit.mock.calls[0] as unknown as [string, Record<string, unknown>]
    )[1]
    const second = (
      submit.mock.calls[1] as unknown as [string, Record<string, unknown>]
    )[1]
    expect(second.idempotencyKey).toBe(first.idempotencyKey)
    expect(second.audio).toBeInstanceOf(Blob)
    expect(harness.microphones).toBe(1)
  })

  it('shows an opening error and retries the load', async () => {
    const load = vi
      .fn()
      .mockRejectedValueOnce(new StudioApiError('estúdio indisponível', 503))
      .mockResolvedValueOnce(BASE_STUDIO)
    renderStudio({ load })
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('estúdio indisponível')

    fireEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))

    await waitForReady()
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('does not borrow the marks of another register', async () => {
    renderStudio({ load: async () => BASE_STUDIO })
    await waitForReady()

    fireEvent.click(screen.getByRole('radio', { name: 'Nativo' }))

    expect(
      screen.getByText(/Grave um take neste registro para ver a frase auditada/)
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /^ship: 74,0/ })
    ).not.toBeInTheDocument()
  })
})
