import { describe, expect, it, vi, afterEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { DrillsError, ShadowingScreen, type ShadowingPorts } from '@/features/drills'
import {
  audioFixture,
  evaluationFixture,
  excerptsFixture,
  fakeRecorder,
  menuFixture,
} from './fixtures'

/** Shadowing screen (ROADMAP §7 T6.4, content/protocols/shadowing.yaml). */

function protocol() {
  return menuFixture().shadowing
}

function setup(
  ports: ShadowingPorts = {},
  options: { now?: () => number } = {}
) {
  return render(
    <ShadowingScreen
      protocol={protocol()}
      initialExcerpts={excerptsFixture()}
      initialAudio={audioFixture()}
      ports={ports}
      now={options.now}
    />
  )
}

afterEach(() => {
  vi.useRealTimers()
})

describe('ShadowingScreen', () => {
  it('shows the excerpt captions and the protocol facts', () => {
    setup()
    expect(
      screen.getByRole('heading', { name: 'Standup de segunda' })
    ).toBeInTheDocument()
    expect(screen.getByText('Let us start with the numbers.')).toBeInTheDocument()
    expect(screen.getByText('We shipped the fix on Thursday.')).toBeInTheDocument()
    expect(screen.getByTestId('shadowing-repetitions')).toHaveTextContent(
      'Repetição 0 de 8'
    )
    expect(screen.getByTestId('guide-speed-0.75')).toBeInTheDocument()
    expect(screen.getByTestId('guide-speed-1')).toBeInTheDocument()
    expect(screen.getByTestId('guide-speed-1.15')).toBeInTheDocument()
  })

  it('switches the guide audio between the three speeds', () => {
    setup()
    const reference = screen.getByTestId('shadowing-reference')
    expect(reference).toHaveAttribute('src', 'https://cdn.test/guide-100.mp3')
    fireEvent.click(screen.getByTestId('guide-speed-0.75'))
    expect(screen.getByTestId('shadowing-reference')).toHaveAttribute(
      'src',
      'https://cdn.test/guide-075.mp3'
    )
  })

  it('counts repetitions and stops auto-repeating at the protocol cap', () => {
    setup()
    fireEvent.click(screen.getByTestId('shadowing-play'))
    expect(screen.getByTestId('shadowing-repetitions')).toHaveTextContent(
      'Repetição 1 de 8'
    )
    const reference = screen.getByTestId('shadowing-reference')
    for (let index = 0; index < 10; index += 1) {
      fireEvent.ended(reference)
    }
    expect(screen.getByTestId('shadowing-repetitions')).toHaveTextContent(
      'Repetição 8 de 8'
    )
    expect(screen.getByTestId('shadowing-repetition-cap')).toHaveTextContent(
      'Teto de 8 repetições atingido'
    )
    expect(screen.getByTestId('shadowing-play')).toBeDisabled()
  })

  it('records the last take and shows the prosody comparison', async () => {
    const evaluate = vi.fn(async () => evaluationFixture())
    setup({ recorder: fakeRecorder, evaluate })

    fireEvent.click(screen.getByTestId('shadowing-record'))
    expect(await screen.findByTestId('shadowing-stop')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('shadowing-stop'))

    expect(await screen.findByTestId('shadowing-evaluation')).toBeInTheDocument()
    expect(screen.getByText('72')).toBeInTheDocument()
    expect(screen.getByTestId('contour-numbers')).toHaveTextContent('numbers · 64')
    expect(screen.getByText('Faltou pausa prevista.')).toBeInTheDocument()
    expect(screen.getByText(/não entra no placar global de erros/)).toBeInTheDocument()
    expect(evaluate).toHaveBeenCalledTimes(1)
    const [input] = evaluate.mock.calls[0] as unknown as [
      { takes: number; excerptId?: string },
    ]
    expect(input.takes).toBe(1)
    expect(input.excerptId).toBe('excerpt_standup')
  })

  it('warns at 10 minutes and ends the session at 15', () => {
    vi.useFakeTimers()
    let current = 1_000_000
    setup({}, { now: () => current })
    fireEvent.click(screen.getByTestId('shadowing-play'))

    current += 10 * 60_000
    act(() => {
      vi.advanceTimersByTime(1_000)
    })
    expect(screen.getByTestId('drill-session-warning')).toHaveTextContent(
      'sessão em 10:00'
    )

    current += 5 * 60_000
    act(() => {
      vi.advanceTimersByTime(1_000)
    })
    expect(screen.getByTestId('drill-session-ended')).toBeInTheDocument()
    expect(screen.getByTestId('shadowing-play')).toBeDisabled()
    expect(screen.getByTestId('shadowing-record')).toBeDisabled()
  })

  it('prepares an imported excerpt through the typed request', async () => {
    const audio = vi.fn(async () => audioFixture())
    setup({ audio })
    fireEvent.click(screen.getByRole('button', { name: /Importar um trecho/ }))
    fireEvent.change(screen.getByPlaceholderText(/Cole o transcrito/), {
      target: { value: 'A long enough imported passage to shadow.' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Preparar trecho importado' }))
    await waitFor(() => expect(audio).toHaveBeenCalledTimes(1))
    expect(audio).toHaveBeenCalledWith({
      text: 'A long enough imported passage to shadow.',
    })
  })

  it('shows the backend validation message when the excerpt is rejected', async () => {
    const audio = vi.fn(async () => {
      throw new DrillsError('o trecho é estimado em 12.0 s; o protocolo pede 60–90 s', 422)
    })
    setup({ audio })
    fireEvent.click(screen.getByTestId('shadowing-play'))
    fireEvent.click(screen.getByRole('button', { name: 'Carregar áudio-guia' }))
    expect(
      await screen.findByText(
        'o trecho é estimado em 12.0 s; o protocolo pede 60–90 s'
      )
    ).toBeInTheDocument()
  })
})
