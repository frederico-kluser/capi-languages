'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  createVoiceSession,
  endVoiceSession,
  lazyLiveKitRoomFactory,
  VoiceSessionError,
  type RoomFactory,
  type RoomLike,
  type SessionRequest,
  type VoiceEngine,
  type VoiceSessionToken,
} from './livekit'

/**
 * React state machine of one voice session (ROADMAP T3.3, §3.4).
 *
 * `start` asks the backend for the room token, joins the room with it and
 * publishes the microphone; `end` closes the session (the backend then emits
 * `session.ended`) and leaves the room. Remote audio is played by the injected
 * `playRemoteAudio`; `interrupt` implements the *client* half of barge-in —
 * §3.4 step 3: "o cliente descarta o buffer de TTS" — by pausing and rewinding
 * the playback element immediately.
 *
 * The optional `ports` argument is the test seam: every test drives the hook
 * with a fake room and a fake API, so no LiveKit SDK is needed.
 */

export type VoiceSessionStatus =
  | 'idle'
  | 'requesting'
  | 'connecting'
  | 'live'
  | 'ending'
  | 'ended'
  | 'error'

export type AgentAudioState = 'idle' | 'playing' | 'interrupted'

export interface VoiceSessionPorts {
  createSession?: (request: SessionRequest) => Promise<VoiceSessionToken>
  endSession?: (sessionId: string) => Promise<void>
  roomFactory?: RoomFactory
  playRemoteAudio?: (track: unknown) => void
}

export interface VoiceSessionState {
  status: VoiceSessionStatus
  session: VoiceSessionToken | null
  engine: VoiceEngine
  microphone: boolean
  agentAudio: AgentAudioState
  error: string | null
  notice: string | null
}

export interface VoiceSessionController {
  state: VoiceSessionState
  start: (request?: Omit<SessionRequest, 'engine'>) => Promise<void>
  end: () => Promise<void>
  toggleMicrophone: () => Promise<void>
  selectEngine: (engine: VoiceEngine) => void
  interrupt: () => void
}

const INITIAL_STATE: VoiceSessionState = {
  status: 'idle',
  session: null,
  engine: 'cascade',
  microphone: false,
  agentAudio: 'idle',
  error: null,
  notice: null,
}

const MODE_B_NOTICE = 'Modo B (full-duplex) chega na T4.1: esta sessão usa a cascata.'

function messageOf(error: unknown): string {
  if (error instanceof VoiceSessionError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

export function useLiveKitSession(ports: VoiceSessionPorts = {}): VoiceSessionController {
  const [state, setState] = useState<VoiceSessionState>(INITIAL_STATE)
  const roomRef = useRef<RoomLike | null>(null)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const portsRef = useRef(ports)
  portsRef.current = ports

  useEffect(() => {
    return () => {
      const room = roomRef.current
      roomRef.current = null
      if (room) void room.disconnect().catch(() => undefined)
      const audio = audioRef.current
      if (audio) {
        audio.pause()
        audioRef.current = null
      }
    }
  }, [])

  const playRemote = useCallback((track: unknown) => {
    const injected = portsRef.current.playRemoteAudio
    if (injected) {
      injected(track)
    } else if (typeof document !== 'undefined') {
      // Default playback: one reused element per session, so `interrupt` can
      // pause exactly the audio that is playing.
      const media = track as { mediaStreamTrack?: MediaStreamTrack }
      if (!audioRef.current) audioRef.current = document.createElement('audio')
      const element = audioRef.current
      element.autoplay = true
      if (media.mediaStreamTrack) {
        element.srcObject = new MediaStream([media.mediaStreamTrack])
      }
      void element.play().catch(() => undefined)
    }
    setState((previous) => ({ ...previous, agentAudio: 'playing' }))
  }, [])

  const start = useCallback(
    async (request: Omit<SessionRequest, 'engine'> = {}) => {
      setState((previous) => ({
        ...previous,
        status: 'requesting',
        error: null,
        notice: previous.engine === 'realtime' ? MODE_B_NOTICE : null,
      }))
      try {
        const create = portsRef.current.createSession ?? createVoiceSession
        const session = await create({ ...request, engine: state.engine })
        setState((previous) => ({ ...previous, status: 'connecting', session }))
        const factory = portsRef.current.roomFactory ?? lazyLiveKitRoomFactory
        const room = await factory()
        roomRef.current = room
        room.on('disconnected', () => {
          setState((previous) => ({ ...previous, status: 'ended', microphone: false }))
        })
        room.on('trackSubscribed', (track: unknown) => playRemote(track))
        await room.connect(session.livekitUrl, session.token)
        await room.setMicrophoneEnabled(true)
        setState((previous) => ({
          ...previous,
          status: 'live',
          microphone: true,
          agentAudio: 'idle',
        }))
      } catch (error) {
        setState((previous) => ({
          ...previous,
          status: 'error',
          microphone: false,
          error: messageOf(error),
        }))
      }
    },
    [playRemote, state.engine]
  )

  const end = useCallback(async () => {
    const session = state.session
    setState((previous) => ({ ...previous, status: 'ending' }))
    try {
      if (session) {
        const close = portsRef.current.endSession ?? (async (id: string) => {
          await endVoiceSession(id)
        })
        await close(session.sessionId)
      }
    } catch (error) {
      setState((previous) => ({ ...previous, error: messageOf(error) }))
    }
    const room = roomRef.current
    roomRef.current = null
    if (room) {
      try {
        await room.disconnect()
      } catch {
        // Leaving a room that is already gone is not an error for the learner.
      }
    }
    setState((previous) => ({
      ...previous,
      status: 'ended',
      microphone: false,
      agentAudio: 'idle',
    }))
  }, [state.session])

  const toggleMicrophone = useCallback(async () => {
    const room = roomRef.current
    if (!room || state.status !== 'live') return
    const next = !state.microphone
    try {
      await room.setMicrophoneEnabled(next)
      setState((previous) => ({ ...previous, microphone: next }))
    } catch (error) {
      setState((previous) => ({ ...previous, error: messageOf(error) }))
    }
  }, [state.microphone, state.status])

  const selectEngine = useCallback((engine: VoiceEngine) => {
    setState((previous) => ({
      ...previous,
      engine,
      notice: engine === 'realtime' ? MODE_B_NOTICE : null,
    }))
  }, [])

  const interrupt = useCallback(() => {
    const audio = audioRef.current
    if (audio) {
      audio.pause()
      audio.currentTime = 0
    }
    setState((previous) => ({ ...previous, agentAudio: 'interrupted' }))
  }, [])

  return { state, start, end, toggleMicrophone, selectEngine, interrupt }
}
