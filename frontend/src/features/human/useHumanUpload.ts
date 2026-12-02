'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  createHumanSession,
  HumanFeatureError,
  loadHumanSession,
  type HumanUploadInput,
} from './api'
import type { HumanSession } from './contract'

/**
 * Controller of the human-conversation upload (ROADMAP §7 T7.5).
 *
 * Submitting the form creates the session and then **polls the committed state**:
 * the screen shows the pipeline steps the backend reports (queued → diarising →
 * transcribing → analysing → ready) instead of a fake percentage.  A failed
 * ingestion surfaces the backend's PT reason and the session id, so the learner can
 * retry or report it.
 */

export type UploadPhase =
  'idle' | 'submitting' | 'processing' | 'ready' | 'failed' | 'error'

export interface UploadState {
  phase: UploadPhase
  session: HumanSession | null
  error: string | null
}

export interface HumanUploadPorts {
  create?: (input: HumanUploadInput) => Promise<HumanSession>
  loadStatus?: (sessionId: string) => Promise<HumanSession>
  /** Polling interval; tests set 0 to resolve on the next macrotask. */
  pollMs?: number
  /** Safety cap so a stuck pipeline cannot poll forever. */
  maxPolls?: number
}

export interface HumanUploadController {
  state: UploadState
  submit: (input: HumanUploadInput) => Promise<void>
  reset: () => void
}

const INITIAL_STATE: UploadState = { phase: 'idle', session: null, error: null }

const DEFAULT_POLL_MS = 2_000
const DEFAULT_MAX_POLLS = 90

function messageOf(error: unknown): string {
  if (error instanceof HumanFeatureError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

function phaseOf(session: HumanSession): UploadPhase {
  if (session.status === 'ready') return 'ready'
  if (session.status === 'failed') return 'failed'
  return 'processing'
}

export function useHumanUpload(
  ports: HumanUploadPorts = {}
): HumanUploadController {
  const [state, setState] = useState<UploadState>(INITIAL_STATE)
  const portsRef = useRef(ports)
  const disposedRef = useRef(false)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pollsRef = useRef(0)
  const pollRef = useRef<(sessionId: string) => Promise<void>>(async () => {})

  useEffect(() => {
    portsRef.current = ports
  })

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [])

  useEffect(() => {
    disposedRef.current = false
    return () => {
      disposedRef.current = true
      clearTimer()
    }
  }, [clearTimer])

  const schedule = useCallback((sessionId: string) => {
    const delay = portsRef.current.pollMs ?? DEFAULT_POLL_MS
    timerRef.current = setTimeout(() => {
      void pollRef.current(sessionId)
    }, delay)
  }, [])

  const poll = useCallback(
    async (sessionId: string) => {
      try {
        const load =
          portsRef.current.loadStatus ??
          ((id: string) => loadHumanSession(undefined, id))
        const session = await load(sessionId)
        if (disposedRef.current) return
        pollsRef.current += 1
        const phase = phaseOf(session)
        setState({ phase, session, error: session.error })
        const maxPolls = portsRef.current.maxPolls ?? DEFAULT_MAX_POLLS
        if (phase === 'processing' && pollsRef.current < maxPolls) {
          schedule(sessionId)
        }
      } catch (error) {
        if (disposedRef.current) return
        setState((previous) => ({
          ...previous,
          phase: 'error',
          error: messageOf(error),
        }))
      }
    },
    [schedule]
  )

  useEffect(() => {
    pollRef.current = poll
  }, [poll])

  const submit = useCallback(
    async (input: HumanUploadInput) => {
      clearTimer()
      pollsRef.current = 0
      setState({ phase: 'submitting', session: null, error: null })
      try {
        const create =
          portsRef.current.create ??
          ((payload) => createHumanSession(undefined, payload))
        const created = await create(input)
        if (disposedRef.current) return
        const phase = phaseOf(created)
        setState({ phase, session: created, error: created.error })
        if (phase === 'processing') schedule(created.sessionId)
      } catch (error) {
        if (disposedRef.current) return
        setState({ phase: 'error', session: null, error: messageOf(error) })
      }
    },
    [clearTimer, schedule]
  )

  const reset = useCallback(() => {
    clearTimer()
    pollsRef.current = 0
    setState(INITIAL_STATE)
  }, [clearTimer])

  return { state, submit, reset }
}
