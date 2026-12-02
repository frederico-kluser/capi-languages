'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  closeFluencySession,
  createFluencySession,
  type FluencySession,
  type RoundsSubscription,
} from './api'
import { mapCorrections, mapRound, type CorrectionView, type RoundMetrics } from './contract'
import {
  ROUNDS,
  RUBRIC_CRITERIA,
  formatSignal,
  roundSeconds,
  signalsBetween,
  validateAssessment,
  validatePlan,
  type ProtocolMode,
  type ProtocolPlan,
  type RoundNumber,
} from './protocol'
import type { VoiceEngine } from '@/features/session/livekit'

/**
 * Controller of the 4/3/2 screen (ROADMAP T5.3).
 *
 * The protocol is a timed sequence of three deliveries, so the screen owns the
 * *display* timer: it counts the 4/3/2 (or 3/2/1) minutes, emits the time signals
 * while the tutor is silent and closes each round. The **evidence** (per-round
 * metrics and the 2–3 corrections) arrives from the voice engine on the room data
 * channel through `subscribeRounds`; when it does not arrive, the row says
 * "aguardando verbatim" — the screen never fabricates a number.
 *
 * Everything side-effecting is a port: the offline suite drives the whole
 * protocol with fake timers and no room, no network and no microphone.
 */

export type ScreenPhase =
  | 'setup'
  | 'running'
  | 'corrections'
  | 'ready'
  | 'self_assessment'
  | 'summary'

export type FluencyEngine = VoiceEngine

export interface Fluency432Ports {
  createSession?: (engine: FluencyEngine) => Promise<FluencySession>
  endSession?: (sessionId: string) => Promise<void>
  subscribeRounds?: RoundsSubscription
  /** Injected snapshot of the already known rounds (tests and the report reuse). */
  rounds?: readonly RoundMetrics[]
}

export interface Fluency432State {
  mode: ProtocolMode
  engine: FluencyEngine
  phase: ScreenPhase
  round: RoundNumber
  elapsedS: number
  remainingS: number
  signal: string | null
  plan: ProtocolPlan | null
  metrics: RoundMetrics[]
  corrections: CorrectionView[]
  correctionsSkipped: boolean
  assessment: Record<string, number> | null
  sessionId: string | null
  notice: string | null
  error: string | null
}

export interface Fluency432Controller {
  state: Fluency432State
  selectMode: (mode: ProtocolMode) => void
  selectEngine: (engine: FluencyEngine) => void
  start: (plan: ProtocolPlan) => Promise<void>
  finishRound: () => void
  continueAfterCorrections: () => void
  startRound3: () => void
  submitAssessment: (scores: Readonly<Record<string, number>>) => void
  reset: () => void
}

/** Timer refresh; 4 ticks/s keeps the countdown visually exact without churn. */
export const TICK_MS = 250

const INITIAL_STATE: Fluency432State = {
  mode: 'full',
  engine: 'cascade',
  phase: 'setup',
  round: 1,
  elapsedS: 0,
  remainingS: roundSeconds('full', 1),
  signal: null,
  plan: null,
  metrics: [],
  corrections: [],
  correctionsSkipped: false,
  assessment: null,
  sessionId: null,
  notice: null,
  error: null,
}

function messageOf(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

function mergeRound(rounds: readonly RoundMetrics[], incoming: RoundMetrics): RoundMetrics[] {
  const byRound = new Map<number, RoundMetrics>()
  for (const round of rounds) byRound.set(round.round, round)
  const previous = byRound.get(incoming.round)
  const known = previous !== undefined && (previous.wpm !== null || previous.words > 0)
  byRound.set(
    incoming.round,
    !previous
      ? incoming
      : known && incoming.wpm === null && incoming.words === 0
        ? previous
        : {
            ...previous,
            ...incoming,
            words: incoming.words || previous.words,
            wpm: incoming.wpm ?? previous.wpm,
            meanLengthRun: incoming.meanLengthRun ?? previous.meanLengthRun,
            fillersPer100Words: incoming.fillersPer100Words ?? previous.fillersPer100Words,
            longPauseCount: incoming.longPauseCount ?? previous.longPauseCount,
            pending: false,
          }
  )
  return [...byRound.values()].sort((left, right) => left.round - right.round)
}

function pendingRound(
  mode: ProtocolMode,
  round: RoundNumber,
  plan: ProtocolPlan | null
): RoundMetrics {
  return mapRound(
    {
      round,
      seconds: roundSeconds(mode, round),
      angle: plan?.angles[round - 1] ?? '',
      verbatim_pending: true,
    },
    { round, seconds: roundSeconds(mode, round) }
  )
}

export function useFluency432(ports: Fluency432Ports = {}): Fluency432Controller {
  const [state, setState] = useState<Fluency432State>(() => ({
    ...INITIAL_STATE,
    metrics: [...(ports.rounds ?? [])],
  }))
  const portsRef = useRef(ports)
  const roundStartedAtRef = useRef<number | null>(null)
  const lastElapsedRef = useRef(0)
  const finishedRef = useRef<RoundNumber | null>(null)
  const unsubscribeRef = useRef<(() => void) | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    portsRef.current = ports
  })

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      const unsubscribe = unsubscribeRef.current
      unsubscribeRef.current = null
      if (unsubscribe) unsubscribe()
    }
  }, [])

  const finishRound = useCallback(() => {
    setState((previous) => {
      if (previous.phase !== 'running') return previous
      finishedRef.current = previous.round
      roundStartedAtRef.current = null
      lastElapsedRef.current = 0
      const known = previous.metrics.some((round) => round.round === previous.round)
      const metrics = known
        ? previous.metrics
        : mergeRound(previous.metrics, pendingRound(previous.mode, previous.round, previous.plan))
      if (previous.round === 1) {
        return { ...previous, phase: 'corrections', metrics, elapsedS: 0, remainingS: 0, signal: null }
      }
      if (previous.round === 2) {
        return { ...previous, phase: 'ready', metrics, elapsedS: 0, remainingS: 0, signal: null }
      }
      return { ...previous, phase: 'self_assessment', metrics, elapsedS: 0, remainingS: 0, signal: null }
    })
  }, [])

  // Display timer of the current delivery (the voice engine owns the real one).
  useEffect(() => {
    if (state.phase !== 'running') return
    if (roundStartedAtRef.current === null) {
      roundStartedAtRef.current = Date.now() - lastElapsedRef.current * 1000
    }
    const total = roundSeconds(state.mode, state.round)
    const timer = setInterval(() => {
      const started = roundStartedAtRef.current
      if (started === null) return
      const elapsed = Math.max(0, (Date.now() - started) / 1000)
      const previous = lastElapsedRef.current
      lastElapsedRef.current = elapsed
      const crossed = signalsBetween(previous, elapsed, total)
      setState((current) => {
        if (current.phase !== 'running' || current.round !== state.round) return current
        const signal = crossed.length > 0 ? formatSignal(crossed[0]) : current.signal
        return {
          ...current,
          elapsedS: Math.min(elapsed, total),
          remainingS: Math.max(total - elapsed, 0),
          signal,
        }
      })
      if (elapsed >= total && finishedRef.current !== state.round) {
        finishRound()
      }
    }, TICK_MS)
    return () => clearInterval(timer)
  }, [state.phase, state.mode, state.round, finishRound])

  const applyMessage = useCallback((message: Parameters<Parameters<RoundsSubscription>[1]>[0]) => {
    setState((previous) => {
      if (message.event === 'round' && typeof message.round === 'number') {
        const incoming = mapRound(
          {
            round: message.round,
            metrics: message.metrics,
            verbatim_pending: message.verbatim_pending,
            turn_index: message.turn_index ?? null,
          },
          {
            round: previous.round,
            seconds: roundSeconds(previous.mode, previous.round),
            angle: previous.plan?.angles[previous.round - 1] ?? '',
          }
        )
        return { ...previous, metrics: mergeRound(previous.metrics, incoming) }
      }
      if (message.event === 'corrections') {
        const corrections = mapCorrections(message)
        return {
          ...previous,
          corrections,
          correctionsSkipped: Boolean(message.skipped) || corrections.length === 0,
        }
      }
      return previous
    })
  }, [])

  const start = useCallback(
    async (plan: ProtocolPlan) => {
      const normalised: ProtocolPlan = {
        topic: plan.topic.trim(),
        angles: [
          plan.angles[0]?.trim() ?? '',
          plan.angles[1]?.trim() ?? '',
          plan.angles[2]?.trim() ?? '',
        ],
        chunks: plan.chunks.map((chunk) => chunk.trim()).filter(Boolean),
      }
      const invalid = validatePlan(normalised)
      if (invalid) {
        setState((previous) => ({ ...previous, error: invalid }))
        return
      }
      roundStartedAtRef.current = Date.now()
      lastElapsedRef.current = 0
      finishedRef.current = null
      setState((previous) => ({
        ...previous,
        phase: 'running',
        round: 1,
        plan: normalised,
        elapsedS: 0,
        remainingS: roundSeconds(previous.mode, 1),
        signal: null,
        corrections: [],
        correctionsSkipped: false,
        assessment: null,
        error: null,
        notice: null,
      }))
      try {
        const create = portsRef.current.createSession ?? createFluencySession
        const session = await create(state.engine)
        if (!mountedRef.current) return
        setState((previous) => ({
          ...previous,
          sessionId: session.sessionId,
          notice: session.dispatched
            ? null
            : session.dispatchNote ?? 'A sala foi criada; o worker entra pela regra de despacho.',
        }))
        const subscribe = portsRef.current.subscribeRounds
        if (subscribe) {
          unsubscribeRef.current = subscribe(session.sessionId, applyMessage)
        }
      } catch (error) {
        if (!mountedRef.current) return
        setState((previous) => ({
          ...previous,
          notice: `Sessão de voz indisponível: ${messageOf(error)}. O protocolo continua como guia.`,
        }))
      }
    },
    [applyMessage, state.engine]
  )

  const continueAfterCorrections = useCallback(() => {
    roundStartedAtRef.current = Date.now()
    lastElapsedRef.current = 0
    finishedRef.current = null
    setState((previous) => ({
      ...previous,
      phase: 'running',
      round: 2,
      elapsedS: 0,
      remainingS: roundSeconds(previous.mode, 2),
      signal: null,
      error: null,
    }))
  }, [])

  const startRound3 = useCallback(() => {
    roundStartedAtRef.current = Date.now()
    lastElapsedRef.current = 0
    finishedRef.current = null
    setState((previous) => ({
      ...previous,
      phase: 'running',
      round: 3,
      elapsedS: 0,
      remainingS: roundSeconds(previous.mode, 3),
      signal: null,
      error: null,
    }))
  }, [])

  const submitAssessment = useCallback(
    (scores: Readonly<Record<string, number>>) => {
      const invalid = validateAssessment(scores)
      if (invalid) {
        setState((previous) => ({ ...previous, error: invalid }))
        return
      }
      const assessment = Object.fromEntries(
        RUBRIC_CRITERIA.map((criterion) => [criterion.id, scores[criterion.id]])
      )
      setState((previous) => ({ ...previous, assessment, phase: 'summary', error: null }))
      const sessionId = state.sessionId
      if (!sessionId) return
      const close = portsRef.current.endSession ?? closeFluencySession
      void close(sessionId).catch((error: unknown) => {
        if (!mountedRef.current) return
        setState((previous) => ({
          ...previous,
          notice: `A sessão não pôde ser encerrada: ${messageOf(error)}.`,
        }))
      })
    },
    [state.sessionId]
  )

  const reset = useCallback(() => {
    const unsubscribe = unsubscribeRef.current
    unsubscribeRef.current = null
    if (unsubscribe) unsubscribe()
    roundStartedAtRef.current = null
    lastElapsedRef.current = 0
    finishedRef.current = null
    setState((previous) => ({
      ...INITIAL_STATE,
      mode: previous.mode,
      engine: previous.engine,
      metrics: [...(portsRef.current.rounds ?? [])],
    }))
  }, [])

  const selectMode = useCallback((mode: ProtocolMode) => {
    setState((previous) => ({
      ...previous,
      mode,
      remainingS: roundSeconds(mode, previous.round),
    }))
  }, [])

  const selectEngine = useCallback((engine: FluencyEngine) => {
    setState((previous) => ({ ...previous, engine }))
  }, [])

  return {
    state,
    selectMode,
    selectEngine,
    start,
    finishRound,
    continueAfterCorrections,
    startRound3,
    submitAssessment,
    reset,
  }
}

/** The rounds the table can show (received or pending), in order. */
export function visibleRounds(state: Fluency432State): readonly RoundMetrics[] {
  return state.metrics
}

/** Rounds of the protocol that are still ahead. */
export function roundsSpecs(mode: ProtocolMode) {
  return ROUNDS[mode]
}
