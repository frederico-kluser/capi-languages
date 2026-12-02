'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  SingleAudioPlayer,
  TakeRecorder,
  nearestSpeed,
  type PlayerPorts,
  type RecorderPorts,
  type TakeRecording,
} from '@/features/_shared/audio'
import {
  StudioApiError,
  fetchStudio,
  newIdempotencyKey,
  submitTake,
} from './api'
import type {
  Progression,
  Register,
  StudioOpen,
  StudioRegister,
  TakeEvaluation,
  TakeHistory,
  TakeInput,
} from './types'
import {
  currentHistory,
  currentProgression,
  guideSpeeds,
  initialRegister as initialRegisterOf,
  nextGuideSpeed,
  variantFor,
} from './view'

/**
 * State machine of the Take Studio (ROADMAP T6.1, §3.4).
 *
 * Opening the card (`GET /takes/{card_id}`) gives the audited sentence, the three
 * registers with their guided clips, the take history and the practice attempt.
 * The loop is then:
 *
 * `ready` → (Gravar novo take) → `recording` → (parar) → `evaluating` →
 * (`POST /takes`, synchronous CAPT) → `ready` with the new take, its marks and the
 * next guided speed.
 *
 * The screen never re-evaluates locally: the score, the marks, the expected vs
 * heard IPA and the fatigue state all come from the backend response, which is the
 * only judge (principle P3). The retry of a failed submission reuses the same
 * audio **and** the same `Idempotency-Key`, so a network failure never pays Azure
 * twice.
 *
 * Every side effect is injectable through {@link TakeStudioPorts}; the component
 * tests drive the hook with a fake studio, a fake submit and a fake recorder.
 */

export type StudioPhase =
  'loading' | 'ready' | 'recording' | 'evaluating' | 'error'

export interface TakeStudioPorts {
  load?: (cardId: string) => Promise<StudioOpen>
  submit?: (cardId: string, input: TakeInput) => Promise<TakeEvaluation>
  recorder?: RecorderPorts
  player?: PlayerPorts
  newIdempotencyKey?: () => string
}

export interface LiveRecording {
  durationMs: number
  levels: number[]
}

export interface TakeStudioState {
  phase: StudioPhase
  studio: StudioOpen | null
  register: Register
  speed: number
  evaluation: TakeEvaluation | null
  error: string | null
  notice: string | null
  playingUrl: string | null
  recording: LiveRecording | null
  canRetry: boolean
}

export interface TakeStudioController {
  state: TakeStudioState
  /** Progression of the loop (`null` while the studio is opening). */
  progression: Progression | null
  /** History of the loop (`null` while the studio is opening). */
  history: TakeHistory | null
  refresh: () => Promise<void>
  selectRegister: (register: Register) => void
  selectSpeed: (speed: number) => void
  playGuide: (url: string) => Promise<void>
  /** Start recording a take, or stop and submit the one in progress. */
  record: () => Promise<void>
  /** Re-submit the last recording after a transient failure (same idempotency key). */
  retry: () => Promise<void>
  /** Drop the microphone without submitting (navigation, unmount). */
  cancel: () => void
}

interface PendingTake {
  recording: TakeRecording
  register: Register
  speed: number
  attemptId: string
  idempotencyKey: string
}

const INITIAL_STATE: TakeStudioState = {
  phase: 'loading',
  studio: null,
  register: 'casual',
  speed: 0.75,
  evaluation: null,
  error: null,
  notice: null,
  playingUrl: null,
  recording: null,
  canRetry: false,
}

function describeError(error: unknown): string {
  if (error instanceof StudioApiError) return error.message
  if (error instanceof Error && error.message) return error.message
  return 'Não foi possível falar com o estúdio agora.'
}

export interface TakeStudioOptions {
  initialRegister?: StudioRegister
  ports?: TakeStudioPorts
}

export function useTakeStudio(
  cardId: string,
  options: TakeStudioOptions = {}
): TakeStudioController {
  const [state, setState] = useState<TakeStudioState>(INITIAL_STATE)
  const recorderRef = useRef<TakeRecorder | null>(null)
  const playerRef = useRef<SingleAudioPlayer | null>(null)
  const studioRef = useRef<StudioOpen | null>(null)
  const attemptRef = useRef<string | null>(null)
  const pendingRef = useRef<PendingTake | null>(null)
  const registerRef = useRef<Register>('casual')
  const speedRef = useRef(0.75)
  const optionsRef = useRef(options)
  optionsRef.current = options

  if (!playerRef.current) {
    playerRef.current = new SingleAudioPlayer({
      ...optionsRef.current.ports?.player,
      onStateChange: (playerState) =>
        setState((previous) =>
          previous.playingUrl === playerState.url
            ? previous
            : { ...previous, playingUrl: playerState.url }
        ),
    })
  }

  const keyboardKey = useCallback((): string => {
    const factory =
      optionsRef.current.ports?.newIdempotencyKey ?? newIdempotencyKey
    return factory()
  }, [])

  const applyStudio = useCallback((studio: StudioOpen) => {
    const fallback = optionsRef.current.initialRegister
    const requested = fallback && variantFor(studio, fallback) ? fallback : null
    const register = requested ?? initialRegisterOf(studio)
    const speeds = guideSpeeds(studio, register)
    const speed =
      nearestSpeed(speeds, studio.progression.nextSpeed) ??
      studio.progression.nextSpeed
    studioRef.current = studio
    attemptRef.current = studio.attemptId
    registerRef.current = register
    speedRef.current = speed
    setState({
      ...INITIAL_STATE,
      phase: 'ready',
      studio,
      register,
      speed,
    })
  }, [])

  const load = useCallback(
    async (targetCardId: string) => {
      const loader = optionsRef.current.ports?.load ?? fetchStudio
      setState((previous) => ({ ...previous, phase: 'loading', error: null }))
      try {
        applyStudio(await loader(targetCardId))
      } catch (error) {
        setState((previous) => ({
          ...previous,
          phase: 'error',
          error: describeError(error),
        }))
      }
    },
    [applyStudio]
  )

  useEffect(() => {
    void load(cardId)
  }, [cardId, load])

  useEffect(() => {
    const recorder = recorderRef.current
    const player = playerRef.current
    return () => {
      recorder?.cancel()
      player?.stop()
    }
  }, [])

  const submit = useCallback(
    async (pending: PendingTake) => {
      const submitter = optionsRef.current.ports?.submit ?? submitTake
      setState((previous) => ({
        ...previous,
        phase: 'evaluating',
        error: null,
      }))
      try {
        const evaluation = await submitter(cardId, {
          audio: pending.recording.blob,
          attemptId: pending.attemptId,
          register: pending.register,
          guideSpeed: pending.speed,
          idempotencyKey: pending.idempotencyKey,
        })
        const studio = studioRef.current
        const nextSpeed = studio
          ? nextGuideSpeed(studio, pending.register, evaluation)
          : evaluation.progression.nextSpeed
        speedRef.current = nextSpeed
        attemptRef.current = evaluation.take.attemptId
        pendingRef.current = null
        setState((previous) => ({
          ...previous,
          phase: 'ready',
          evaluation,
          speed: nextSpeed,
          register: pending.register,
          recording: null,
          canRetry: false,
          error: null,
          notice: evaluation.idempotentReplay
            ? 'Este take já estava registrado; nenhuma nova avaliação foi cobrada.'
            : null,
        }))
      } catch (error) {
        pendingRef.current = pending
        setState((previous) => ({
          ...previous,
          phase: 'ready',
          recording: null,
          canRetry: true,
          error: describeError(error),
        }))
      }
    },
    [cardId]
  )

  const evaluateRecording = useCallback(
    async (recording: TakeRecording) => {
      const studio = studioRef.current
      if (!studio) return
      if (recording.blob.size === 0) {
        setState((previous) => ({
          ...previous,
          phase: 'ready',
          recording: null,
          notice: 'Nada foi gravado. Segure o microfone perto e grave de novo.',
        }))
        return
      }
      const pending: PendingTake = {
        recording,
        register: registerRef.current,
        speed: speedRef.current,
        attemptId: attemptRef.current ?? studio.attemptId,
        idempotencyKey: keyboardKey(),
      }
      pendingRef.current = pending
      await submit(pending)
    },
    [keyboardKey, submit]
  )

  const stopAndEvaluate = useCallback(async () => {
    const recorder = recorderRef.current
    if (!recorder) return
    const recording = await recorder.stop()
    if (!recording) {
      setState((previous) => ({
        ...previous,
        phase: 'ready',
        recording: null,
        notice: 'Nada foi gravado. Toque em gravar e fale a frase.',
      }))
      return
    }
    await evaluateRecording(recording)
  }, [evaluateRecording])

  const record = useCallback(async () => {
    if (state.phase === 'recording') {
      await stopAndEvaluate()
      return
    }
    if (state.phase !== 'ready' || !state.studio) return
    const studio = studioRef.current
    if (!studio) return
    const progression = currentProgression(studio, state.evaluation)
    if (!progression.canTakeMore) {
      setState((previous) => ({
        ...previous,
        notice:
          'O limite de repetições deste trecho chegou. Troque de trecho em vez de repetir de novo.',
      }))
      return
    }
    if (!recorderRef.current) {
      recorderRef.current = new TakeRecorder(optionsRef.current.ports?.recorder)
    }
    try {
      await recorderRef.current.start()
      setState((previous) => ({
        ...previous,
        phase: 'recording',
        recording: { durationMs: 0, levels: [] },
        error: null,
        notice: null,
        canRetry: false,
      }))
    } catch (error) {
      setState((previous) => ({
        ...previous,
        phase: 'ready',
        error:
          error instanceof Error && error.message
            ? error.message
            : 'Não foi possível acessar o microfone.',
      }))
    }
  }, [state.phase, state.studio, state.evaluation, stopAndEvaluate])

  useEffect(() => {
    if (state.phase !== 'recording') return
    const timer = setInterval(() => {
      const recorder = recorderRef.current
      if (!recorder) return
      if (!recorder.recording) {
        const result = recorder.result
        if (result) void evaluateRecording(result)
        return
      }
      setState((previous) =>
        previous.phase === 'recording'
          ? {
              ...previous,
              recording: {
                durationMs: recorder.elapsedMs,
                levels: [...recorder.levelHistory],
              },
            }
          : previous
      )
    }, 200)
    return () => clearInterval(timer)
  }, [state.phase, evaluateRecording])

  const refresh = useCallback(() => load(cardId), [cardId, load])

  const selectRegister = useCallback((register: Register) => {
    const studio = studioRef.current
    if (!studio) return
    const speeds = guideSpeeds(studio, register)
    const progression = studio.progression
    const speed =
      nearestSpeed(speeds, progression.nextSpeed) ?? progression.nextSpeed
    registerRef.current = register
    speedRef.current = speed
    setState((previous) => ({ ...previous, register, speed }))
  }, [])

  const selectSpeed = useCallback((speed: number) => {
    speedRef.current = speed
    setState((previous) => ({ ...previous, speed }))
  }, [])

  const playGuide = useCallback(async (url: string) => {
    await playerRef.current?.toggle(url)
  }, [])

  const retry = useCallback(async () => {
    const pending = pendingRef.current
    if (!pending) return
    await submit(pending)
  }, [submit])

  const cancel = useCallback(() => {
    recorderRef.current?.cancel()
    pendingRef.current = null
    setState((previous) => ({
      ...previous,
      phase: previous.studio ? 'ready' : 'loading',
      recording: null,
      canRetry: false,
    }))
  }, [])

  const progression = state.studio
    ? currentProgression(state.studio, state.evaluation)
    : null
  const history = state.studio
    ? currentHistory(state.studio, state.evaluation)
    : null

  return {
    state,
    progression,
    history,
    refresh,
    selectRegister,
    selectSpeed,
    playGuide,
    record,
    retry,
    cancel,
  }
}
