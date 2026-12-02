import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  HumanFeatureError,
  HumanScreen,
  mapDossier,
  mapHumanSession,
  type HumanUploadInput,
} from '@/features/human'
import {
  HUMAN_FAILED_WIRE,
  HUMAN_PROCESSING_WIRE,
  HUMAN_QUEUED_WIRE,
  HUMAN_READY_WIRE,
} from './fixtures'

/**
 * Component tests of the human-conversation upload (ROADMAP §7 T7.5).
 *
 * The form is exercised through the real controller: local validation, the mandatory
 * consent, the three modes, the pipeline progress fed by the status route and the
 * error/failed states.  No test touches a real fetch or a provider.
 */

function dossierPorts() {
  return {
    load: vi.fn(async () => mapDossier({})),
    download: vi.fn(async () => {}),
  }
}

function uploadPorts(overrides: Partial<ReturnType<typeof basePorts>> = {}) {
  return { ...basePorts(), ...overrides }
}

function basePorts() {
  return {
    create: vi.fn(async (input: HumanUploadInput) => {
      void input
      return mapHumanSession(HUMAN_QUEUED_WIRE)
    }),
    loadStatus: vi.fn(async () => mapHumanSession(HUMAN_READY_WIRE)),
    pollMs: 0,
  }
}

function renderScreen(ports = uploadPorts()) {
  render(<HumanScreen dossierPorts={dossierPorts()} uploadPorts={ports} />)
  return ports
}

function acceptConsent() {
  fireEvent.click(screen.getByRole('checkbox', { name: /Confirmo que todos/ }))
}

describe('HumanUploadForm', () => {
  it('keeps the submit disabled until consent is given', async () => {
    renderScreen()
    const submit = screen.getByRole('button', { name: 'Enviar para o ciclo' })
    expect(submit).toBeDisabled()
    acceptConsent()
    expect(submit).toBeEnabled()
  })

  it('submits the post-session form and follows the pipeline to ready', async () => {
    const ports = renderScreen()
    acceptConsent()
    fireEvent.change(screen.getByLabelText(/O que travou/), {
      target: { value: 'Não consegui recusar o prazo.' },
    })
    fireEvent.change(screen.getByLabelText(/Correções recebidas/), {
      target: { value: 'Use push back on.' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    await waitFor(() => expect(ports.create).toHaveBeenCalledTimes(1))
    const input = ports.create.mock.calls[0][0]
    expect(input.mode).toBe('form')
    expect(input.notes?.blocked).toBe('Não consegui recusar o prazo.')
    expect(input.notes?.corrections).toBe('Use push back on.')

    expect(
      await screen.findByText(/Concluído: a conversa entrou no ciclo/)
    ).toBeInTheDocument()
    expect(screen.getByText(/insights gerados/)).toBeInTheDocument()
    expect(ports.loadStatus).toHaveBeenCalledWith('human-session-1')
  })

  it('shows the pipeline steps while the conversation is processed', async () => {
    const ports = renderScreen(
      uploadPorts({
        create: vi.fn(async () => mapHumanSession(HUMAN_PROCESSING_WIRE)),
        loadStatus: vi.fn(() => new Promise(() => {})),
      })
    )
    acceptConsent()
    fireEvent.change(screen.getByLabelText(/O que travou/), {
      target: { value: 'travei' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    expect(
      (await screen.findAllByText(/Transcrevendo os turnos/)).length
    ).toBeGreaterThan(0)
    expect(screen.getByText(/2 turno\(s\) seu\(s\)/)).toBeInTheDocument()
    expect(ports.create).toHaveBeenCalledTimes(1)
  })

  it('submits the pasted transcript with its prefixed turns', async () => {
    const ports = renderScreen()
    fireEvent.click(screen.getByText('Transcrição colada'))
    acceptConsent()
    fireEvent.change(
      screen.getByLabelText(/Transcrição \(uma fala por linha/),
      {
        target: {
          value:
            'eu: is very important to align\noutro: Sure, let us align it.',
        },
      }
    )
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    await waitFor(() => expect(ports.create).toHaveBeenCalledTimes(1))
    expect(ports.create.mock.calls[0][0].turns).toEqual([
      { speaker: 'learner', text: 'is very important to align' },
      { speaker: 'other', text: 'Sure, let us align it.' },
    ])
  })

  it('explains an invalid transcript locally', async () => {
    const ports = renderScreen()
    fireEvent.click(screen.getByText('Transcrição colada'))
    acceptConsent()
    fireEvent.change(
      screen.getByLabelText(/Transcrição \(uma fala por linha/),
      {
        target: { value: 'outro: só o parceiro falou' },
      }
    )
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    expect(
      await screen.findByText(/pelo menos uma fala sua/)
    ).toBeInTheDocument()
    expect(ports.create).not.toHaveBeenCalled()
  })

  it('submits a recording with its filename', async () => {
    const ports = renderScreen()
    fireEvent.click(screen.getByText('Gravação da conversa'))
    acceptConsent()
    const file = new File([new Uint8Array([1, 2, 3])], 'call.wav', {
      type: 'audio/wav',
    })
    const input = screen.getByLabelText(/Gravação \(WAV/) as HTMLInputElement
    fireEvent.change(input, { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    await waitFor(() => expect(ports.create).toHaveBeenCalledTimes(1))
    expect(ports.create.mock.calls[0][0].mode).toBe('audio')
    expect((ports.create.mock.calls[0][0].file as File).name).toBe('call.wav')
  })

  it('shows a failed ingestion with its reason and allows a retry', async () => {
    renderScreen(
      uploadPorts({
        create: vi.fn(async () => mapHumanSession(HUMAN_FAILED_WIRE)),
      })
    )
    acceptConsent()
    fireEvent.change(screen.getByLabelText(/O que travou/), {
      target: { value: 'travei' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'the diarisation produced no learner segment'
    )
    fireEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))
    await waitFor(() =>
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    )
  })

  it('shows an upload error from the backend', async () => {
    renderScreen(
      uploadPorts({
        create: vi.fn(async () => {
          throw new HumanFeatureError('the uploaded recording is empty', 422)
        }),
      })
    )
    acceptConsent()
    fireEvent.change(screen.getByLabelText(/O que travou/), {
      target: { value: 'travei' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'the uploaded recording is empty'
    )
  })

  it('validates the empty form before spending a request', async () => {
    const ports = renderScreen()
    acceptConsent()
    fireEvent.click(screen.getByRole('button', { name: 'Enviar para o ciclo' }))

    expect(await screen.findByText(/Escreva o que travou/)).toBeInTheDocument()
    expect(ports.create).not.toHaveBeenCalled()
  })
})
