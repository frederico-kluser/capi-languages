/**
 * Duration and repetition rules of the drills (ROADMAP §7 T6.4).
 *
 * The numbers come from `content/protocols/shadowing.yaml` (through the menu
 * payload, never hardcoded in a screen): a session lasts 10–15 minutes with a
 * warning at the lower bound, and one excerpt is repeated 5–8 times before the
 * learner must change the audio (fatigue/file fossilisation, K1 §1). The pure
 * helpers are exported so the rules are testable without rendering.
 */

import { useCallback, useEffect, useRef, useState } from 'react'

export interface DrillSessionOptions {
  sessionMinutes: [number, number]
  maxRepetitions: number
  minRepetitions?: number
  /** Injected clock for deterministic tests; defaults to `Date.now`. */
  now?: () => number
  /** How often the hook re-reads the clock while a session is running. */
  tickMs?: number
}

export interface DrillSessionStatus {
  elapsedMs: number
  elapsedMinutes: number
  warning: boolean
  ended: boolean
}

export interface RepetitionStatus {
  count: number
  atCap: boolean
  belowMinimum: boolean
}

export function formatClock(elapsedMs: number): string {
  const safe = Math.max(0, Math.floor(elapsedMs / 1000))
  const minutes = Math.floor(safe / 60)
  const seconds = safe % 60
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}

export function sessionStatus(
  elapsedMs: number,
  sessionMinutes: [number, number]
): DrillSessionStatus {
  const warningMs = sessionMinutes[0] * 60_000
  const endMs = sessionMinutes[1] * 60_000
  return {
    elapsedMs,
    elapsedMinutes: elapsedMs / 60_000,
    warning: elapsedMs >= warningMs && elapsedMs < endMs,
    ended: elapsedMs >= endMs,
  }
}

export function repetitionStatus(
  count: number,
  minRepetitions: number,
  maxRepetitions: number
): RepetitionStatus {
  return {
    count,
    atCap: count >= maxRepetitions,
    belowMinimum: count < minRepetitions,
  }
}

export interface DrillSession extends DrillSessionStatus, RepetitionStatus {
  started: boolean
  start: () => void
  registerRepetition: () => void
  reset: () => void
}

export function useDrillSession(options: DrillSessionOptions): DrillSession {
  const { sessionMinutes, maxRepetitions, minRepetitions = 0, now, tickMs = 1_000 } = options
  const clock = now ?? Date.now
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [repetitions, setRepetitions] = useState(0)
  const [elapsedMs, setElapsedMs] = useState(0)
  const elapsedRef = useRef(0)

  const read = useCallback(
    (start: number): number => Math.max(0, clock() - start),
    [clock]
  )

  useEffect(() => {
    if (startedAt === null) return
    const update = () => {
      const value = read(startedAt)
      elapsedRef.current = value
      setElapsedMs(value)
    }
    update()
    const timer = setInterval(update, tickMs)
    return () => clearInterval(timer)
  }, [read, startedAt, tickMs])

  const start = useCallback(() => {
    setStartedAt((current) => current ?? clock())
  }, [clock])

  const registerRepetition = useCallback(() => {
    setRepetitions((current) => Math.min(maxRepetitions, current + 1))
  }, [maxRepetitions])

  const reset = useCallback(() => {
    setStartedAt(null)
    setRepetitions(0)
    setElapsedMs(0)
    elapsedRef.current = 0
  }, [])

  const status = sessionStatus(elapsedMs, sessionMinutes)
  return {
    started: startedAt !== null,
    ...status,
    ...repetitionStatus(repetitions, minRepetitions, maxRepetitions),
    start,
    registerRepetition,
    reset,
  }
}
