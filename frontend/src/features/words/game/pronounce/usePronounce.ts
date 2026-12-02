'use client'

import { useCallback, useRef, useState } from 'react'
import { WordGameError } from '../../api'
import { submitPronounce } from './api'
import { createMicRecorder } from './recorder'
import type {
  MicRecorder,
  PronouncePort,
  PronounceResult,
  RecorderFactory,
} from './types'

/**
 * State machine of the optional pronunciation step (ROADMAP §4.5 step 3, T6.5).
 *
 * The learner records the word (mic state: idle → requesting → recording), the
 * attempt is converted to WAV and submitted, and the component shows the
 * **indicative** CAPT result — expected vs heard IPA, verdict and PB hint. The
 * recorder and the API are ports, so tests never open a microphone or a socket.
 */

export type PronounceStatus =
  | 'idle'
  | 'requesting'
  | 'recording'
  | 'submitting'
  | 'done'
  | 'error'

export interface PronounceState {
  status: PronounceStatus
  result: PronounceResult | null
  error: string | null
  /** How many attempts the learner made in this word (the UI shows "Repetir"). */
  attempts: number
}

export interface PronounceController {
  state: PronounceState
  record: () => Promise<void>
  stop: () => Promise<void>
  reset: () => void
}

export interface UsePronounceOptions {
  sessionId: string
  wordId: string
  port?: PronouncePort
  recorderFactory?: RecorderFactory
}

const INITIAL_STATE: PronounceState = {
  status: 'idle',
  result: null,
  error: null,
  attempts: 0,
}

function messageOf(error: unknown): string {
  if (error instanceof WordGameError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

export function usePronounce(options: UsePronounceOptions): PronounceController {
  const [state, setState] = useState<PronounceState>(INITIAL_STATE)
  const recorderRef = useRef<MicRecorder | null>(null)
  const optionsRef = useRef(options)
  optionsRef.current = options

  const record = useCallback(async () => {
    if (state.status === 'requesting' || state.status === 'recording') return
    const factory = optionsRef.current.recorderFactory ?? createMicRecorder
    setState((previous) => ({
      ...previous,
      status: 'requesting',
      result: null,
      error: null,
    }))
    try {
      const recorder = factory()
      recorderRef.current = recorder
      await recorder.start()
      setState((previous) => ({ ...previous, status: 'recording' }))
    } catch (error) {
      recorderRef.current = null
      setState((previous) => ({
        ...previous,
        status: 'error',
        error: messageOf(error),
      }))
    }
  }, [state.status])

  const stop = useCallback(async () => {
    if (state.status !== 'recording') return
    const recorder = recorderRef.current
    if (!recorder) {
      setState((previous) => ({
        ...previous,
        status: 'error',
        error: 'nenhuma gravação em andamento',
      }))
      return
    }
    setState((previous) => ({ ...previous, status: 'submitting', error: null }))
    try {
      const recorded = await recorder.stop()
      recorderRef.current = null
      const submit = optionsRef.current.port ?? submitPronounce
      const current = optionsRef.current
      const result = await submit({
        sessionId: current.sessionId,
        wordId: current.wordId,
        audio: recorded.blob,
      })
      setState((previous) => ({
        ...previous,
        status: 'done',
        result,
        attempts: previous.attempts + 1,
      }))
    } catch (error) {
      recorderRef.current = null
      setState((previous) => ({
        ...previous,
        status: 'error',
        error: messageOf(error),
      }))
    }
  }, [state.status])

  const reset = useCallback(() => {
    recorderRef.current?.cancel()
    recorderRef.current = null
    setState(INITIAL_STATE)
  }, [])

  return { state, record, stop, reset }
}
