import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import SessionPanel from '@/features/session/SessionPanel'
import type { PersonaOption, ScenarioOption } from '@/features/session/content'
import type { RoomLike, VoiceSessionToken } from '@/features/session/livekit'
import type { VoiceSessionPorts } from '@/features/session/useLiveKitSession'

const PERSONAS: PersonaOption[] = [
  {
    id: 'sceptical_director',
    name: 'Sceptical senior director',
    rolePt: 'Diretor sênior que desconfia de número sem fonte.',
    register: 'formal',
  },
  {
    id: 'busy_client',
    name: 'Busy client',
    rolePt: 'Cliente com agenda apertada.',
    register: 'neutral',
  },
]

const SCENARIOS: ScenarioOption[] = [
  {
    id: 'prag_refuse_01',
    title: 'Cliente quer a entrega na sexta',
    speechAct: 'refuse_deadline',
    persona: 'busy_client',
    situationPt: 'O cliente pede a entrega na sexta e o time precisa de duas semanas.',
  },
  {
    id: 'prag_scope_01',
    title: 'Negociar escopo do sprint',
    speechAct: 'negotiate_scope',
    persona: 'procurement_lead',
    situationPt: 'O comprador pede desconto sem contrapartida.',
  },
]

const TOKEN: VoiceSessionToken = {
  sessionId: '11111111-2222-3333-4444-555555555555',
  kind: 'roleplay',
  engine: 'cascade',
  persona: 'sceptical_director',
  scenario: 'prag_refuse_01',
  room: 'ep-11111111-2222-3333-4444-555555555555',
  identity: 'user-7',
  livekitUrl: 'wss://ep-test.livekit.cloud',
  token: 'header.claims.signature',
  expiresAt: '2026-12-01T19:00:00Z',
  dispatched: true,
  dispatchId: 'AD_1',
  dispatchNote: null,
}

function fakeRoom(): RoomLike {
  return {
    connect: vi.fn(async () => undefined),
    disconnect: vi.fn(async () => undefined),
    setMicrophoneEnabled: vi.fn(async () => undefined),
    on: vi.fn(function (this: RoomLike) {
      return this
    }),
  } as unknown as RoomLike
}

function ports(overrides: Partial<VoiceSessionPorts> = {}): VoiceSessionPorts {
  return {
    createSession: vi.fn(async () => TOKEN),
    endSession: vi.fn(async () => undefined),
    roomFactory: async () => fakeRoom(),
    playRemoteAudio: vi.fn(),
    ...overrides,
  }
}

describe('SessionPanel', () => {
  it('lists every persona and scenario from the content files', () => {
    render(<SessionPanel personas={PERSONAS} scenarios={SCENARIOS} ports={ports()} />)

    const persona = screen.getByLabelText('Persona')
    const scenario = screen.getByLabelText('Cenário')
    expect(persona.querySelectorAll('option')).toHaveLength(2)
    expect(scenario.querySelectorAll('option')).toHaveLength(2)
    expect(screen.getByRole('option', { name: 'Sceptical senior director' })).toBeInTheDocument()
    expect(
      screen.getByRole('option', { name: 'Cliente quer a entrega na sexta' })
    ).toBeInTheDocument()
    expect(screen.getByText(/Diretor sênior/)).toBeInTheDocument()
    expect(screen.getByText(/O cliente pede a entrega na sexta/)).toBeInTheDocument()
  })

  it('starts a cascade session with the chosen persona and scenario', async () => {
    const injected = ports()
    render(<SessionPanel personas={PERSONAS} scenarios={SCENARIOS} ports={injected} />)

    fireEvent.change(screen.getByLabelText('Persona'), {
      target: { value: 'busy_client' },
    })
    fireEvent.change(screen.getByLabelText('Cenário'), {
      target: { value: 'prag_scope_01' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Iniciar' }))

    await waitFor(() => expect(screen.getByText('Ao vivo')).toBeInTheDocument())
    expect(injected.createSession).toHaveBeenCalledWith({
      persona: 'busy_client',
      scenario: 'prag_scope_01',
      engine: 'cascade',
    })
    expect(screen.getByText(/ep-11111111/)).toBeInTheDocument()
    expect(screen.getByText(/agente despachado/)).toBeInTheDocument()
  })

  it('ends the session from the panel', async () => {
    const injected = ports()
    const onEnded = vi.fn()
    render(
      <SessionPanel personas={PERSONAS} scenarios={SCENARIOS} ports={injected} onEnded={onEnded} />
    )

    fireEvent.click(screen.getByRole('button', { name: 'Iniciar' }))
    await waitFor(() => expect(screen.getByText('Ao vivo')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: 'Encerrar' }))

    await waitFor(() => expect(screen.getByText('Encerrada')).toBeInTheDocument())
    expect(injected.endSession).toHaveBeenCalledWith(TOKEN.sessionId)
    expect(onEnded).toHaveBeenCalled()
  })

  it('shows the Mode B stub notice and keeps the cascade engine', async () => {
    const injected = ports()
    render(<SessionPanel personas={PERSONAS} scenarios={SCENARIOS} ports={injected} />)

    fireEvent.click(screen.getByRole('radio', { name: /full-duplex/ }))

    expect(await screen.findByRole('status')).toHaveTextContent('T4.1')
    expect(screen.getByRole('radio', { name: /full-duplex/ })).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: 'Iniciar' }))
    await waitFor(() => expect(injected.createSession).toHaveBeenCalled())
    expect(injected.createSession).toHaveBeenCalledWith(
      expect.objectContaining({ engine: 'realtime' })
    )
  })

  it('keeps the microphone and interrupt buttons disabled until live', async () => {
    render(<SessionPanel personas={PERSONAS} scenarios={SCENARIOS} ports={ports()} />)

    expect(screen.getByRole('button', { name: 'Microfone desligado' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Interromper' })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Iniciar' }))
    await waitFor(() => expect(screen.getByText('Ao vivo')).toBeInTheDocument())

    expect(screen.getByRole('button', { name: 'Microfone ligado' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Interromper' })).toBeEnabled()
  })

  it('renders the error returned by the backend', async () => {
    const failing = vi.fn(async () => {
      throw new Error('LiveKit is not configured: set LIVEKIT_URL')
    })
    render(
      <SessionPanel
        personas={PERSONAS}
        scenarios={SCENARIOS}
        ports={ports({ createSession: failing })}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: 'Iniciar' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('LiveKit is not configured')
    expect(screen.getByText('Erro')).toBeInTheDocument()
  })

  it('renders nothing selectable when the content is empty', () => {
    render(<SessionPanel personas={[]} scenarios={[]} ports={ports()} />)

    expect(screen.getByLabelText('Persona').querySelectorAll('option')).toHaveLength(0)
    expect(screen.getByRole('button', { name: 'Iniciar' })).toBeDisabled()
  })
})
