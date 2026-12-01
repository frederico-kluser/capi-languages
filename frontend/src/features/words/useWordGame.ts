'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  endGameSession,
  fetchNextWord,
  reportAmbiguous as postAmbiguous,
  startGameSession,
  submitAnswer,
  WordGameError,
  type AmbiguousReport,
  type Clip,
  type Feedback,
  type GameMode,
  type GameSession,
  type GameStep,
  type Round,
  type SessionSummary,
  type WordFeedback,
} from './api'

/**
 * State machine of one game match (ROADMAP §4.5, T4.6).
 *
 * Two steps per word — **listen → word** and **word → translation** — with the
 * reaction time measured exactly as §4.5 asks: step 1 from the end of the audio,
 * step 2 from the moment the options appear. "espaço" repeats the audio (counting
 * as a replay), "1–4" pick an option and "enter" continues; the clock is always
 * visible because `elapsedMs`/`remainingMs` update on every tick.
 *
 * The optional `ports` argument is the test seam: every test drives the hook with
 * a fake API and a fake audio player, so no provider, no network and no sound.
 */

export type GameStatus =
  | 'idle'
  | 'starting'
  | 'loading'
  | 'listen'
  | 'translate'
  | 'feedback'
  | 'finished'
  | 'error'

export interface WordGamePorts {
  startSession?: (mode: GameMode) => Promise<GameSession>
  nextWord?: (sessionId: string) => Promise<Round | null>
  answer?: (input: {
    sessionId: string
    wordId: string
    step: GameStep
    chosen: string
    rtMs: number
    replays: number
    voice: string | null
  }) => Promise<Feedback>
  endSession?: (sessionId: string) => Promise<SessionSummary>
  reportAmbiguous?: (input: {
    wordId: string
    step: GameStep
    option: string
  }) => Promise<AmbiguousReport>
  /** Plays a clip; resolves when the audio ended (that is the step 1 clock). */
  playAudio?: (clip: Clip) => Promise<void>
  now?: () => number
}

export interface WordGameState {
  status: GameStatus
  mode: GameMode
  session: GameSession | null
  round: Round | null
  step: GameStep
  feedback: Feedback | null
  /** The word of the current appearance, revealed only after the answer. */
  word: WordFeedback | null
  lastRtMs: number | null
  elapsedMs: number
  remainingMs: number | null
  replays: number
  streak: number
  bestStreak: number
  wordsSeen: number
  wordsCorrect: number
  medianRtMs: number | null
  ambiguous: string | null
  notice: string | null
  error: string | null
}

export interface WordGameController {
  state: WordGameState
  start: (mode?: GameMode) => Promise<void>
  answer: (index: number) => Promise<void>
  next: () => Promise<void>
  replay: (slow?: boolean) => Promise<void>
  reportAmbiguous: (option: string) => Promise<void>
  stop: () => Promise<void>
}

const TICK_MS = 250

const INITIAL_STATE: WordGameState = {
  status: 'idle',
  mode: 'endless',
  session: null,
  round: null,
  step: 'listen',
  feedback: null,
  word: null,
  lastRtMs: null,
  elapsedMs: 0,
  remainingMs: null,
  replays: 0,
  streak: 0,
  bestStreak: 0,
  wordsSeen: 0,
  wordsCorrect: 0,
  medianRtMs: null,
  ambiguous: null,
  notice: null,
  error: null,
}

const EMPTY_NOTICE =
  'Nenhuma palavra jogável agora: cadastre palavras no banco ou espere o enriquecimento.'

function messageOf(error: unknown): string {
  if (error instanceof WordGameError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

export function modeDurationS(mode: GameMode): number | null {
  if (mode === 'endless') return null
  const seconds = Number(mode.split('_').pop())
  return Number.isFinite(seconds) ? seconds : null
}

function stepOptions(round: Round | null, step: GameStep): string[] {
  if (!round) return []
  return round.steps.find((item) => item.step === step)?.options ?? []
}

export function useWordGame(ports: WordGamePorts = {}): WordGameController {
  const [state, setState] = useState<WordGameState>(INITIAL_STATE)
  const portsRef = useRef(ports)
  portsRef.current = ports
  const startedAtRef = useRef<number>(0)
  const stepShownAtRef = useRef<number>(0)
  const audioEndedAtRef = useRef<number | null>(null)
  const stopRequestedRef = useRef(false)

  const nowMs = useCallback(() => {
    const injected = portsRef.current.now
    return injected ? injected() : Date.now()
  }, [])

  const playClip = useCallback(
    async (clip: Clip | null): Promise<void> => {
      const play = portsRef.current.playAudio
      audioEndedAtRef.current = null
      if (!clip || !play) {
        audioEndedAtRef.current = nowMs()
        return
      }
      try {
        await play(clip)
      } catch {
        // A missing clip must not block the round: the options stay usable and the
        // reaction time falls back to "when the options appeared".
      }
      audioEndedAtRef.current = nowMs()
    },
    [nowMs]
  )

  const loadRound = useCallback(
    async (sessionId: string) => {
      const fetchNext = portsRef.current.nextWord ?? fetchNextWord
      const round = await fetchNext(sessionId)
      if (!round) {
        const end = portsRef.current.endSession ?? endGameSession
        await end(sessionId).catch(() => undefined)
        setState((previous) => ({
          ...previous,
          status: 'finished',
          round: null,
          notice: EMPTY_NOTICE,
        }))
        return
      }
      stepShownAtRef.current = nowMs()
      setState((previous) => ({
        ...previous,
        status: 'listen',
        round,
        step: 'listen',
        feedback: null,
        word: null,
        lastRtMs: null,
        replays: 0,
        ambiguous: null,
        notice: null,
        error: null,
      }))
      await playClip(round.audio)
    },
    [nowMs, playClip]
  )

  const start = useCallback(
    async (mode: GameMode = 'endless') => {
      setState(() => ({
        ...INITIAL_STATE,
        mode,
        status: 'starting',
      }))
      stopRequestedRef.current = false
      try {
        const create = portsRef.current.startSession ?? startGameSession
        const session = await create(mode)
        startedAtRef.current = nowMs()
        setState((previous) => ({ ...previous, status: 'loading', session }))
        await loadRound(session.sessionId)
      } catch (error) {
        setState((previous) => ({
          ...previous,
          status: 'error',
          error: messageOf(error),
        }))
      }
    },
    [loadRound, nowMs]
  )

  const answer = useCallback(
    async (index: number) => {
      const { round, step, status: current } = state
      if (!round || !state.session) return
      if (current !== 'listen' && current !== 'translate') return
      const options = stepOptions(round, step)
      const chosen = options[index]
      if (chosen === undefined) return
      const reference =
        step === 'listen'
          ? (audioEndedAtRef.current ?? stepShownAtRef.current)
          : stepShownAtRef.current
      const rtMs = Math.max(0, Math.round(nowMs() - reference))
      try {
        const submit = portsRef.current.answer ?? submitAnswer
        const feedback = await submit({
          sessionId: state.session.sessionId,
          wordId: round.wordId,
          step,
          chosen,
          rtMs,
          replays: state.replays,
          voice: round.audio.voice || null,
        })
        setState((previous) => {
          const streak = feedback.roundFinished
            ? feedback.isCorrect
              ? previous.streak + 1
              : 0
            : previous.streak
          return {
            ...previous,
            status: 'feedback',
            feedback,
            word: feedback.word ?? previous.word,
            lastRtMs: rtMs,
            streak,
            bestStreak: Math.max(previous.bestStreak, streak),
            wordsSeen: feedback.stats.wordsSeen,
            wordsCorrect: feedback.stats.wordsCorrect,
            medianRtMs: feedback.stats.medianRtMs,
            error: null,
          }
        })
      } catch (error) {
        setState((previous) => ({
          ...previous,
          status: 'error',
          error: messageOf(error),
        }))
      }
    },
    [nowMs, state]
  )

  const next = useCallback(async () => {
    const { feedback, round, session } = state
    if (!session) return
    if (!round) {
      setState((previous) => ({ ...previous, status: 'loading' }))
      await loadRound(session.sessionId)
      return
    }
    if (!feedback) return
    if (feedback.roundFinished) {
      setState((previous) => ({ ...previous, status: 'loading' }))
      await loadRound(session.sessionId)
      return
    }
    const upcoming: GameStep = feedback.nextStep ?? 'translate'
    stepShownAtRef.current = nowMs()
    setState((previous) => ({
      ...previous,
      status: upcoming,
      step: upcoming,
      feedback: null,
      replays: 0,
    }))
  }, [loadRound, nowMs, state])

  const replay = useCallback(
    async (slow: boolean = false) => {
      const { round } = state
      if (!round) return
      const clip = slow && round.slow ? round.slow : round.audio
      setState((previous) => ({ ...previous, replays: previous.replays + 1 }))
      await playClip(clip)
    },
    [playClip, state]
  )

  const reportAmbiguous = useCallback(
    async (option: string) => {
      const { round, step } = state
      if (!round) return
      try {
        const report = portsRef.current.reportAmbiguous ?? postAmbiguous
        const result = await report({ wordId: round.wordId, step, option })
        setState((previous) => ({
          ...previous,
          ambiguous:
            result.reportedAmbiguous > 1
              ? `Opção removida do banco (${result.reportedAmbiguous} reportes).`
              : 'Reporte registrado. Um segundo reporte tira a opção do banco.',
        }))
      } catch (error) {
        setState((previous) => ({ ...previous, error: messageOf(error) }))
      }
    },
    [state]
  )

  const stop = useCallback(async () => {
    const session = state.session
    stopRequestedRef.current = true
    if (!session) {
      setState((previous) => ({ ...previous, status: 'finished' }))
      return
    }
    try {
      const end = portsRef.current.endSession ?? endGameSession
      const summary = await end(session.sessionId)
      setState((previous) => ({
        ...previous,
        status: 'finished',
        wordsSeen: summary.stats.wordsSeen,
        wordsCorrect: summary.stats.wordsCorrect,
        bestStreak: Math.max(previous.bestStreak, summary.stats.bestStreak),
        medianRtMs: summary.stats.medianRtMs,
        remainingMs: 0,
      }))
    } catch (error) {
      setState((previous) => ({
        ...previous,
        status: 'finished',
        error: messageOf(error),
      }))
    }
  }, [state.session])

  // The always-visible clock (§4.5 "cronômetro sempre visível").
  useEffect(() => {
    if (
      state.status === 'idle' ||
      state.status === 'finished' ||
      state.status === 'error'
    ) {
      return
    }
    const timer = setInterval(() => {
      setState((previous) => {
        if (previous.status === 'idle' || !previous.session) return previous
        const elapsedMs = Math.max(0, nowMs() - startedAtRef.current)
        const total = modeDurationS(previous.mode)
        return {
          ...previous,
          elapsedMs,
          remainingMs:
            total === null ? null : Math.max(0, total * 1000 - elapsedMs),
        }
      })
    }, TICK_MS)
    return () => clearInterval(timer)
  }, [nowMs, state.status])

  // "Contra o relógio": the match ends by itself when the clock runs out.
  useEffect(() => {
    if (state.remainingMs === null || state.remainingMs > 0) return
    if (state.status === 'finished' || state.status === 'idle') return
    if (!state.session || stopRequestedRef.current) return
    void stop()
  }, [state.remainingMs, state.session, state.status, stop])

  return { state, start, answer, next, replay, reportAmbiguous, stop }
}
