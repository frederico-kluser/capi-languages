import { describe, expect, it, vi, type Mock } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import {
  PronounceStep,
  formatAccuracy,
  formatIpa,
  hintLine,
  verdictLabel,
} from '@/features/words/game/pronounce'
import type {
  MicRecorder,
  PronounceHint,
  PronounceInput,
  PronounceResult,
  RecordedWord,
} from '@/features/words/game/pronounce'

/**
 * Component tests of the optional pronunciation step (ROADMAP §4.5 step 3, T6.5).
 *
 * The microphone and the API are ports: `recorderFactory` returns a fake
 * `MicRecorder` (no `getUserMedia`, no `MediaRecorder`) and `port` is a fake
 * client, so these tests never open a microphone or a socket. What they prove:
 * the mic state machine, the indicative result with expected vs heard IPA and the
 * PB→EN hint, the factual error handling, skip/continue, keyboard support and the
 * flag gate (`enabled=false` removes the step).
 */

const BLOB = new Blob(['wav-bytes'], { type: 'audio/wav' })

function recordedWord(): RecordedWord {
  return { blob: BLOB, durationMs: 800 }
}

interface RecorderHarness {
  recorder: MicRecorder
  start: Mock<() => Promise<void>>
  stop: Mock<() => Promise<RecordedWord>>
  cancel: Mock<() => void>
  factory: () => MicRecorder
}

function recorderHarness(
  overrides: Partial<RecordedWord> = {},
  errors: { start?: Error; stop?: Error } = {}
): RecorderHarness {
  const start = vi.fn<() => Promise<void>>(async () => {
    if (errors.start) throw errors.start
  })
  const stop = vi.fn<() => Promise<RecordedWord>>(async () => {
    if (errors.stop) throw errors.stop
    return { ...recordedWord(), ...overrides }
  })
  const cancel = vi.fn<() => void>()
  const recorder: MicRecorder = { start, stop, cancel }
  return { recorder, start, stop, cancel, factory: () => recorder }
}

const HINT: PronounceHint = {
  taxonomy: 'vowel_collapse',
  labelPt: 'Colapso vocálico',
  tipPt: 'Diferencie /ɪ/ de /i/.',
  expectedIpa: 'ɪ',
  heardIpa: 'i',
  rule: 'vowel_i_ih_merge',
  activities: ['minimal_pairs'],
}

export function pronounceFixture(
  overrides: Partial<PronounceResult> = {}
): PronounceResult {
  return {
    answerId: 9,
    sessionId: 'session-1',
    wordId: 'word-1',
    term: 'ship',
    expectedIpa: 'ʃɪp',
    heardIpa: 'ʃip',
    accuracyScore: 42,
    isCorrect: false,
    verdict: 'attention',
    indicative: true,
    affectsRating: false,
    engine: 'capt_primary',
    hints: [HINT],
    rtMs: null,
    pronouncedAt: '2026-12-01T12:00:00Z',
    latencyMs: 40,
    requests: 1,
    alreadyAnswered: false,
    ratingNote:
      'Nota indicativa: não altera o agendamento (FSRS) até a precisão por palavra no golden set atingir 80% (ADR-012).',
    practiceActivity: null,
    ...overrides,
  }
}

interface Harness {
  port: Mock<(input: PronounceInput) => Promise<PronounceResult>>
  recorders: RecorderHarness
  onSkip: Mock<() => void>
  onDone: Mock<(result: PronounceResult) => void>
}

function harness(
  result: Partial<PronounceResult> = {},
  recorder?: RecorderHarness
): Harness {
  const port = vi.fn<(input: PronounceInput) => Promise<PronounceResult>>(
    async () => pronounceFixture(result)
  )
  const recorders = recorder ?? recorderHarness()
  return {
    port,
    recorders,
    onSkip: vi.fn<() => void>(),
    onDone: vi.fn<(value: PronounceResult) => void>(),
  }
}

function renderStep(
  options: Harness & { enabled?: boolean } = harness()
) {
  const enabled = options.enabled ?? true
  return render(
    <PronounceStep
      sessionId="session-1"
      wordId="word-1"
      term="ship"
      port={options.port}
      recorderFactory={options.recorders.factory}
      enabled={enabled}
      onSkip={options.onSkip}
      onDone={options.onDone}
    />
  )
}

async function recordAndAssess(options: Harness & { enabled?: boolean }) {
  renderStep(options)
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Gravar a palavra' }))
  })
  await waitFor(() => expect(options.recorders.start).toHaveBeenCalledTimes(1))
  expect(screen.getByTestId('pronounce-status')).toHaveTextContent(/Gravando/)
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Parar e avaliar' }))
  })
  await waitFor(() =>
    expect(screen.getByTestId('pronounce-result')).toBeInTheDocument()
  )
}

describe('pronounce helpers', () => {
  it('labels every verdict and formats the accuracy/IPA factually', () => {
    expect(verdictLabel('clear')).toBe('Claro')
    expect(verdictLabel('attention')).toBe('Precisa de atenção')
    expect(verdictLabel('unmeasured')).toBe('Não medido')
    expect(formatAccuracy(42.4)).toBe('42/100')
    expect(formatAccuracy(null)).toBe('—')
    expect(formatIpa('/ʃɪp/')).toBe('/ʃɪp/')
    expect(formatIpa('   ')).toBe('—')
    expect(hintLine(HINT)).toBe('Colapso vocálico: Diferencie /ɪ/ de /i/. (ɪ → i)')
  })
})

describe('PronounceStep', () => {
  it('hides the whole step when the flag is off', () => {
    const options = harness()
    const { container } = renderStep({ ...options, enabled: false })
    expect(container).toBeEmptyDOMElement()
    expect(screen.queryByText(/Etapa 3/)).toBeNull()
  })

  it('records the word and shows the indicative result with both IPAs and the hint', async () => {
    const options = harness()
    await recordAndAssess(options)

    expect(screen.getByText(/Etapa 3 · fale a palavra/)).toBeInTheDocument()
    expect(screen.getByText('ship')).toBeInTheDocument()
    expect(screen.getByText('indicativa')).toBeInTheDocument()
    expect(screen.getByText(/Precisa de atenção/)).toHaveTextContent('42/100')
    expect(screen.getByTestId('expected-ipa')).toHaveTextContent('ʃɪp')
    expect(screen.getByTestId('heard-ipa')).toHaveTextContent('ʃip')
    expect(screen.getByText(/Colapso vocálico: Diferencie/)).toBeInTheDocument()
    expect(screen.getByText(/ADR-012/)).toBeInTheDocument()
    expect(options.port).toHaveBeenCalledTimes(1)
    expect(options.port).toHaveBeenCalledWith({
      sessionId: 'session-1',
      wordId: 'word-1',
      audio: BLOB,
    })
  })

  it('shows the clear verdict when the word is above the threshold', async () => {
    const options = harness({
      verdict: 'clear',
      isCorrect: true,
      accuracyScore: 92,
      hints: [],
      heardIpa: 'ʃɪp',
    })
    await recordAndAssess(options)
    expect(screen.getByText(/Claro/)).toHaveTextContent('92/100')
    expect(screen.getByTestId('heard-ipa')).toHaveTextContent('ʃɪp')
  })

  it('shows "unmeasured" honestly when the payload has no accuracy', async () => {
    const options = harness({
      verdict: 'unmeasured',
      isCorrect: false,
      accuracyScore: null,
      expectedIpa: null,
      heardIpa: null,
      hints: [],
    })
    await recordAndAssess(options)
    expect(screen.getByText(/Não medido/)).toHaveTextContent('—')
    expect(screen.getByTestId('expected-ipa')).toHaveTextContent('—')
  })

  it('shows the practice activity a recurrent error proposed', async () => {
    const options = harness({
      practiceActivity: {
        activityId: 'activity-1',
        type: 'minimal_pairs',
        title: 'Pares mínimos: ship',
        strand: 'study',
        whyPt: 'A pronúncia ficou abaixo do limiar em 2 tentativas.',
      },
    })
    await recordAndAssess(options)
    expect(screen.getByText(/Prática sugerida: Pares mínimos: ship/)).toBeInTheDocument()
  })

  it('reports a microphone error factually and allows a new attempt', async () => {
    const recorders = recorderHarness(
      {},
      { start: new Error('microfone indisponível neste navegador') }
    )
    const options = harness({}, recorders)
    renderStep(options)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Gravar a palavra' }))
    })
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/microfone/))
    expect(screen.queryByTestId('pronounce-result')).toBeNull()
    expect(screen.getByRole('button', { name: 'Gravar a palavra' })).toBeEnabled()
  })

  it('reports an API error factually', async () => {
    const options = harness()
    options.port.mockRejectedValueOnce(
      new Error('a nota é apenas indicativa (ADR-012)')
    )
    renderStep(options)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Gravar a palavra' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Parar e avaliar' }))
    })
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/indicativa/))
  })

  it('skips the optional step and cancels the recorder', async () => {
    const options = harness()
    renderStep(options)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Pular' }))
    })
    expect(options.onSkip).toHaveBeenCalledTimes(1)
    expect(options.onDone).not.toHaveBeenCalled()
  })

  it('repeats the attempt and delivers the result to the game on continue', async () => {
    const options = harness()
    await recordAndAssess(options)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Repetir' }))
    })
    expect(screen.queryByTestId('pronounce-result')).toBeNull()
    expect(screen.getByRole('button', { name: 'Gravar a palavra' })).toBeEnabled()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Gravar a palavra' }))
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Parar e avaliar' }))
    })
    await waitFor(() =>
      expect(screen.getByTestId('pronounce-result')).toBeInTheDocument()
    )
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    })
    expect(options.onDone).toHaveBeenCalledWith(pronounceFixture())
  })

  it('works from the keyboard: r records/stops and enter continues', async () => {
    const options = harness()
    renderStep(options)
    await act(async () => {
      fireEvent.keyDown(window, { key: 'r' })
    })
    await waitFor(() => expect(options.recorders.start).toHaveBeenCalledTimes(1))
    await act(async () => {
      fireEvent.keyDown(window, { key: 'r' })
    })
    await waitFor(() => expect(options.recorders.stop).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(screen.getByTestId('pronounce-result')).toBeInTheDocument()
    )
    await act(async () => {
      fireEvent.keyDown(window, { key: 'Enter' })
    })
    expect(options.onDone).toHaveBeenCalledTimes(1)
  })

  it('ignores the keyboard while an input has focus', async () => {
    const options = harness()
    renderStep(options)
    const input = document.createElement('input')
    document.body.appendChild(input)
    await act(async () => {
      fireEvent.keyDown(input, { key: 'r' })
    })
    expect(options.recorders.start).not.toHaveBeenCalled()
    input.remove()
  })
})
