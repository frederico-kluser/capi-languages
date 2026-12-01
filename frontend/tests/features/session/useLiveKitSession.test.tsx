import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useLiveKitSession, type VoiceSessionPorts } from '@/features/session/useLiveKitSession'
import type { RoomLike, VoiceSessionToken } from '@/features/session/livekit'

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

interface RoomHarness {
  room: RoomLike
  connect: ReturnType<typeof vi.fn>
  disconnect: ReturnType<typeof vi.fn>
  setMicrophoneEnabled: ReturnType<typeof vi.fn>
  emit(event: string, ...args: unknown[]): void
}

function fakeRoom(): RoomHarness {
  const handlers: Record<string, Array<(...args: unknown[]) => void>> = {}
  const connect = vi.fn(async () => undefined)
  const disconnect = vi.fn(async () => undefined)
  const setMicrophoneEnabled = vi.fn(async () => undefined)
  const room: RoomLike = {
    connect,
    disconnect,
    setMicrophoneEnabled,
    on: (event: string, handler: (...args: unknown[]) => void) => {
      handlers[event] = [...(handlers[event] ?? []), handler]
      return room
    },
  }
  return {
    room,
    connect,
    disconnect,
    setMicrophoneEnabled,
    emit: (event: string, ...args: unknown[]) => {
      for (const handler of handlers[event] ?? []) handler(...args)
    },
  }
}

function ports(overrides: Partial<VoiceSessionPorts> = {}): VoiceSessionPorts {
  return {
    createSession: vi.fn(async () => TOKEN),
    endSession: vi.fn(async () => undefined),
    roomFactory: async () => fakeRoom().room,
    playRemoteAudio: vi.fn(),
    ...overrides,
  }
}

describe('useLiveKitSession', () => {
  it('creates the session, joins the room and publishes the microphone', async () => {
    const harness = fakeRoom()
    const injected = ports({ roomFactory: async () => harness.room })
    const { result } = renderHook(() => useLiveKitSession(injected))

    await act(async () => {
      await result.current.start({ persona: 'sceptical_director', scenario: 'prag_refuse_01' })
    })

    expect(injected.createSession).toHaveBeenCalledWith({
      persona: 'sceptical_director',
      scenario: 'prag_refuse_01',
      engine: 'cascade',
    })
    expect(harness.connect).toHaveBeenCalledWith(TOKEN.livekitUrl, TOKEN.token)
    expect(harness.setMicrophoneEnabled).toHaveBeenCalledWith(true)
    expect(result.current.state.status).toBe('live')
    expect(result.current.state.microphone).toBe(true)
    expect(result.current.state.session?.room).toBe(TOKEN.room)
  })

  it('plays the tutor audio and lets the learner interrupt it', async () => {
    const harness = fakeRoom()
    const playRemoteAudio = vi.fn()
    const { result } = renderHook(() =>
      useLiveKitSession(ports({ roomFactory: async () => harness.room, playRemoteAudio }))
    )

    await act(async () => {
      await result.current.start()
    })
    act(() => harness.emit('trackSubscribed', { kind: 'audio' }))

    expect(playRemoteAudio).toHaveBeenCalledTimes(1)
    expect(result.current.state.agentAudio).toBe('playing')

    act(() => result.current.interrupt())
    expect(result.current.state.agentAudio).toBe('interrupted')
  })

  it('ends the session through the backend and disconnects the room', async () => {
    const harness = fakeRoom()
    const injected = ports({ roomFactory: async () => harness.room })
    const { result } = renderHook(() => useLiveKitSession(injected))

    await act(async () => {
      await result.current.start()
    })
    await act(async () => {
      await result.current.end()
    })

    expect(injected.endSession).toHaveBeenCalledWith(TOKEN.sessionId)
    expect(harness.disconnect).toHaveBeenCalledTimes(1)
    expect(result.current.state.status).toBe('ended')
    expect(result.current.state.microphone).toBe(false)
  })

  it('moves to ended when the room drops the connection', async () => {
    const harness = fakeRoom()
    const { result } = renderHook(() =>
      useLiveKitSession(ports({ roomFactory: async () => harness.room }))
    )

    await act(async () => {
      await result.current.start()
    })
    act(() => harness.emit('disconnected'))

    expect(result.current.state.status).toBe('ended')
  })

  it('toggles the microphone only while live', async () => {
    const harness = fakeRoom()
    const { result } = renderHook(() =>
      useLiveKitSession(ports({ roomFactory: async () => harness.room }))
    )

    await act(async () => {
      await result.current.toggleMicrophone()
    })
    expect(harness.setMicrophoneEnabled).not.toHaveBeenCalled()

    await act(async () => {
      await result.current.start()
    })
    await act(async () => {
      await result.current.toggleMicrophone()
    })

    expect(harness.setMicrophoneEnabled).toHaveBeenLastCalledWith(false)
    expect(result.current.state.microphone).toBe(false)
  })

  it('reports Mode B as a stub until T4.1 and still asks for it', async () => {
    const injected = ports()
    const { result } = renderHook(() => useLiveKitSession(injected))

    act(() => result.current.selectEngine('realtime'))
    expect(result.current.state.engine).toBe('realtime')
    expect(result.current.state.notice).toContain('T4.1')

    await act(async () => {
      await result.current.start()
    })
    expect(injected.createSession).toHaveBeenCalledWith({ engine: 'realtime' })
  })

  it('surfaces the backend error and stays out of the room', async () => {
    const harness = fakeRoom()
    const failing = vi.fn(async () => {
      throw new Error('LiveKit is not configured')
    })
    const { result } = renderHook(() =>
      useLiveKitSession(ports({ createSession: failing, roomFactory: async () => harness.room }))
    )

    await act(async () => {
      await result.current.start()
    })

    expect(result.current.state.status).toBe('error')
    expect(result.current.state.error).toBe('LiveKit is not configured')
    expect(harness.connect).not.toHaveBeenCalled()
  })

  it('disconnects the room when the component unmounts', async () => {
    const harness = fakeRoom()
    const { result, unmount } = renderHook(() =>
      useLiveKitSession(ports({ roomFactory: async () => harness.room }))
    )

    await act(async () => {
      await result.current.start()
    })
    unmount()

    expect(harness.disconnect).toHaveBeenCalledTimes(1)
  })
})
