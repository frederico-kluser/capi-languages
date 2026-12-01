'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  AnswerRecorder,
  type AnswerRecording,
  type RecorderPorts,
} from './recorder'
import {
  ReviewApiError,
  fetchReviewQueue,
  submitRatingOverride,
  submitReviewAnswer,
  transcribeAnswer,
  type Rating,
  type ReviewCue,
  type ReviewLogged,
  type ReviewProgress,
  type ReviewReveal,
  type ReviewSemantic,
} from './queue'
import { ratingOfAction, type ReviewAction, type ReviewPhase } from './keyboard'

/**
 * State machine of the oral review queue (ROADMAP T4.3, §3.4).
 *
 * One card at a time, in the order the backend answered:
 *
 * `ready` → (Espaço) → `recording` → (Espaço) → `recorded` → (Enter) →
 * `grading` → `revealed` → (Enter) → next card … → `finished`.
 *
 * The reveal (`reveal`, `semantic`, `logged`) only exists after the answer is
 * graded, which is what keeps the screen from showing the target before the
 * learner has spoken. `answered` is both the count of graded cards and the index
 * of the current one, and the explicit override of the rating ("ajustar nota")
 * goes through `POST /reviews/{card_id}` again — the log is append-only, so the
 * backend keeps the rubric rating and the learner's correction side by side.
 *
 * Every side effect is injectable through {@link ReviewPorts}: the tests drive the
 * hook with a fake queue, a fake recorder and a fake transcriber.
 */

export interface ReviewPorts {
  fetchQueue?: (
    limit?: number
  ) => Promise<{ items: ReviewCue[]; progress: ReviewProgress }>
  transcribe?: (audio: Blob) => Promise<string>
  submitAnswer?: (
    cardId: string,
    answer: { audio: Blob; transcript: string; onsetLatencyMs: number }
  ) => Promise<ReviewLogged>
  submitOverride?: (cardId: string, rating: Rating) => Promise<ReviewLogged>
  playAudio?: (url: string) => void
  recorder?: RecorderPorts
  now?: () => number
}

export interface ReviewOverride {
  rating: Rating
  reasonPt: string
}

export interface ReviewQueueState {
  phase: ReviewPhase
  card: ReviewCue | null
  /** 1-based position of the card on screen. */
  position: number
  total: number
  answered: number
  remaining: number
  progress: ReviewProgress
  recording: AnswerRecording | null
  transcript: string | null
  reveal: ReviewReveal | null
  semantic: ReviewSemantic | null
  logged: ReviewLogged | null
  override: ReviewOverride | null
  error: string | null
  notice: string | null
}

export interface ReviewQueueController {
  state: ReviewQueueState
  reload: () => Promise<void>
  startRecording: () => Promise<void>
  stopRecording: () => Promise<void>
  submit: () => Promise<void>
  override: (rating: Rating) => Promise<void>
  next: () => void
  replay: (speed?: number) => void
  run: (action: ReviewAction) => void
}

export const EMPTY_PROGRESS: ReviewProgress = {
  dueTotal: 0,
  newRemaining: 0,
  newLimit: 0,
  doneToday: 0,
  pageSize: 0,
}

const INITIAL_STATE: ReviewQueueState = {
  phase: 'loading',
  card: null,
  position: 0,
  total: 0,
  answered: 0,
  remaining: 0,
  progress: EMPTY_PROGRESS,
  recording: null,
  transcript: null,
  reveal: null,
  semantic: null,
  logged: null,
  override: null,
  error: null,
  notice: null,
}

const NO_PLAN_MESSAGE =
  'Falta o plano de estudos ativo nesta tela: sem ele o áudio não pode ser transcrito.'

function messageOf(error: unknown): string {
  if (error instanceof ReviewApiError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

function defaultPlayAudio(url: string): void {
  if (typeof Audio === 'undefined') return
  const element = new Audio(url)
  void element.play().catch(() => undefined)
}

/** Nearest previewed clip to `speed` (the rubric guides 0,75x and 1,0x). */
export function nearestVariant(
  reveal: ReviewReveal,
  speed: number
): string | null {
  if (reveal.audio.length === 0) return null
  let best = reveal.audio[0]
  for (const variant of reveal.audio) {
    if (Math.abs(variant.speed - speed) < Math.abs(best.speed - speed))
      best = variant
  }
  return best.url
}

export interface ReviewQueueOptions {
  /** Active study plan; the STT route needs it (ROADMAP §3.1). */
  studyPlanId?: number
  ports?: ReviewPorts
  limit?: number
}

export function useReviewQueue(
  options: ReviewQueueOptions = {}
): ReviewQueueController {
  const { studyPlanId, ports = {}, limit } = options
  const [state, setState] = useState<ReviewQueueState>(INITIAL_STATE)
  const recorderRef = useRef<AnswerRecorder | null>(null)
  const itemsRef = useRef<ReviewCue[]>([])
  const cueShownAtRef = useRef<number>(0)
  const portsRef = useRef<ReviewPorts>(ports)
  const now = useCallback(() => portsRef.current.now?.() ?? Date.now(), [])

  // Keep the injected ports fresh without reading a ref during render (the
  // actions below are stable callbacks and must see the latest ports).
  useEffect(() => {
    portsRef.current = ports
  }, [ports])

  const patch = useCallback((changes: Partial<ReviewQueueState>) => {
    setState((current) => ({ ...current, ...changes }))
  }, [])

  useEffect(() => {
    return () => {
      recorderRef.current?.cancel()
      recorderRef.current = null
    }
  }, [])

  const load = useCallback(async () => {
    patch({ phase: 'loading', error: null, notice: null })
    const fetchQueue = portsRef.current.fetchQueue ?? fetchReviewQueue
    try {
      const queue = await fetchQueue(limit)
      itemsRef.current = queue.items
      cueShownAtRef.current = now()
      const first = queue.items[0] ?? null
      patch({
        phase: queue.items.length === 0 ? 'finished' : 'ready',
        card: first,
        position: queue.items.length === 0 ? 0 : 1,
        total: queue.items.length,
        answered: 0,
        remaining: queue.items.length,
        progress: queue.progress,
        recording: null,
        transcript: null,
        reveal: null,
        semantic: null,
        logged: null,
        override: null,
        error: null,
        notice: null,
      })
    } catch (error) {
      patch({ phase: 'error', error: messageOf(error) })
    }
  }, [limit, now, patch])

  useEffect(() => {
    void load()
  }, [load])

  const startRecording = useCallback(async () => {
    // Re-recording is allowed while the answer is only captured (a failed
    // transcription must not trap the learner with a clip they cannot replace).
    if (state.phase !== 'ready' && state.phase !== 'recorded') return
    const recorder = new AnswerRecorder(portsRef.current.recorder ?? {})
    recorderRef.current = recorder
    try {
      await recorder.start(cueShownAtRef.current)
      patch({
        phase: 'recording',
        error: null,
        notice: null,
        recording: null,
        transcript: null,
      })
    } catch (error) {
      recorderRef.current = null
      patch({
        phase: state.recording ? 'recorded' : 'ready',
        error: messageOf(error),
      })
    }
  }, [patch, state.phase, state.recording])

  const stopRecording = useCallback(async () => {
    if (state.phase !== 'recording') return
    const recorder = recorderRef.current
    recorderRef.current = null
    if (!recorder) {
      patch({ phase: 'ready' })
      return
    }
    try {
      const recording = await recorder.stop()
      if (!recording) {
        patch({
          phase: 'ready',
          error: 'Nada foi captado: o microfone não devolveu áudio.',
        })
        return
      }
      patch({
        phase: 'recorded',
        recording,
        transcript: null,
        notice: recorder.heardSpeech
          ? null
          : 'Não detectamos fala: a latência usou o início da gravação.',
      })
    } catch (error) {
      patch({ phase: 'ready', error: messageOf(error) })
    }
  }, [patch, state.phase])

  const submit = useCallback(async () => {
    if (state.phase !== 'recorded' || !state.recording || !state.card) return
    const card = state.card
    const recording = state.recording
    patch({ phase: 'grading', error: null, notice: null })
    const transcribe =
      portsRef.current.transcribe ??
      (studyPlanId === undefined
        ? null
        : (audio: Blob) => transcribeAnswer(audio, studyPlanId))
    if (!transcribe) {
      patch({ phase: 'recorded', error: NO_PLAN_MESSAGE })
      return
    }
    try {
      const transcript = await transcribe(recording.blob)
      const submitAnswer = portsRef.current.submitAnswer ?? submitReviewAnswer
      const logged = await submitAnswer(card.cardId, {
        audio: recording.blob,
        transcript,
        onsetLatencyMs: recording.onsetLatencyMs,
      })
      const answered = state.answered + 1
      patch({
        phase: 'revealed',
        transcript,
        logged,
        reveal: logged.reveal,
        semantic: logged.semantic,
        override: null,
        answered,
        remaining: Math.max(0, state.total - answered),
        progress: {
          ...state.progress,
          doneToday: state.progress.doneToday + 1,
          newRemaining:
            card.kind === 'new'
              ? Math.max(0, state.progress.newRemaining - 1)
              : state.progress.newRemaining,
          dueTotal:
            card.kind === 'review'
              ? Math.max(0, state.progress.dueTotal - 1)
              : state.progress.dueTotal,
        },
      })
    } catch (error) {
      patch({ phase: 'recorded', error: messageOf(error) })
    }
  }, [patch, state, studyPlanId])

  const override = useCallback(
    async (rating: Rating) => {
      if (state.phase !== 'revealed' || !state.card) return
      const submitOverride =
        portsRef.current.submitOverride ?? submitRatingOverride
      try {
        const logged = await submitOverride(state.card.cardId, rating)
        patch({
          override: { rating, reasonPt: logged.reasonPt },
          notice: `Nota ajustada para ${rating}.`,
          error: null,
        })
      } catch (error) {
        patch({ error: messageOf(error) })
      }
    },
    [patch, state.card, state.phase]
  )

  const next = useCallback(() => {
    if (state.phase !== 'revealed') return
    const items = itemsRef.current
    if (state.answered >= items.length) {
      patch({ phase: 'finished', card: null, notice: null })
      return
    }
    cueShownAtRef.current = now()
    patch({
      phase: 'ready',
      card: items[state.answered],
      position: state.answered + 1,
      recording: null,
      transcript: null,
      reveal: null,
      semantic: null,
      logged: null,
      override: null,
      error: null,
      notice: null,
    })
  }, [now, patch, state])

  const replay = useCallback(
    (speed = 1.0) => {
      const reveal = state.reveal
      if (!reveal) return
      const url = nearestVariant(reveal, speed)
      if (!url) return
      const play = portsRef.current.playAudio ?? defaultPlayAudio
      play(url)
    },
    [state.reveal]
  )

  const run = useCallback(
    (action: ReviewAction) => {
      const rating = ratingOfAction(action)
      if (rating !== null) {
        void override(rating)
        return
      }
      switch (action) {
        case 'toggle-recording':
          if (state.phase === 'recording') void stopRecording()
          else void startRecording()
          return
        case 'submit':
          void submit()
          return
        case 'replay':
          replay()
          return
        case 'next':
          next()
          return
        default:
          return
      }
    },
    [next, override, replay, startRecording, state.phase, stopRecording, submit]
  )

  return {
    state,
    reload: load,
    startRecording,
    stopRecording,
    submit,
    override,
    next,
    replay,
    run,
  }
}
