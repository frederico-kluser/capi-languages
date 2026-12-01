import { apiFetch } from '@/lib/api'
import type { ReviewResult } from '@/features/_contracts/review_result'

/**
 * Client of the oral review queue (ROADMAP T4.3, §3.7).
 *
 * Two responsibilities, both framework-free so they can be unit-tested without a
 * browser:
 *
 * - talk to the backend: `GET /api/ext/reviews/due` (the cue-only queue),
 *   `POST /api/ext/reviews/{card_id}` (the spoken answer) and the manual
 *   correction on the same route (`override_rating`);
 * - talk to the app's existing STT route (`POST /api/stt`, the same one
 *   `VoiceRecorder` uses) to turn the recording into the verbatim the semantic
 *   grader needs. That route already exists upstream and holds the provider key
 *   on the server; nothing here sees a credential.
 *
 * The queue payload **never** carries the target sentence or the reference audio:
 * `ReviewCue` is deliberately poor, and `ReviewReveal` only arrives with the
 * answer of the submission (acceptance criterion 1 of T4.3).
 */

export const EXT_REVIEWS_PATH = '/api/ext/reviews'
export const EXT_STT_PATH = '/api/stt'

export type ReviewKind = 'review' | 'new'
export type Rating = 1 | 2 | 3 | 4
export type DeviationType = ReviewResult['deviations'][number]['type']

export interface ReviewCue {
  cardId: string
  kind: ReviewKind
  promptCue: string
  dueAt: string | null
}

export interface ReviewProgress {
  /** Every card due right now (the header counter). */
  dueTotal: number
  /** New cards the daily budget of `flags.yaml['srs']` still allows. */
  newRemaining: number
  newLimit: number
  /** Distinct cards reviewed since 00:00 UTC (an override does not count twice). */
  doneToday: number
  pageSize: number
}

export interface ReviewQueue {
  items: ReviewCue[]
  progress: ReviewProgress
}

export interface ReviewDeviation {
  type: DeviationType
  quote: string
  expected: string
}

export interface ReviewSemantic {
  targetStructurePresent: boolean
  meaningOk: boolean
  deviations: ReviewDeviation[]
  /** The model's own suggestion: informational, the rubric decides. */
  modelRating: number
  reasonPt: string
}

export interface ReviewAudioVariant {
  speed: number
  url: string
}

export interface ReviewRegisters {
  casual: string | null
  native: string | null
  formal: string | null
}

export interface ReviewReveal {
  targetSentence: string
  targetIpa: string | null
  pbTrapTip: string | null
  registers: ReviewRegisters
  audio: ReviewAudioVariant[]
  answerTranscript: string | null
  answerAudioUrl: string | null
}

export interface ReviewLogged {
  cardId: string
  logId: number
  rating: Rating
  suggestedRating: Rating | null
  isOverride: boolean
  mode: string
  status: string
  state: string
  dueAt: string
  intervalSeconds: number
  matched: string | null
  reasonPt: string
  semantic: ReviewSemantic | null
  reveal: ReviewReveal
}

export interface ReviewAnswerInput {
  audio: Blob
  transcript: string
  onsetLatencyMs: number
  filename?: string
}

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

/** The bodies FastAPI answers (`backend/app/ext/api/reviews.py`). */
interface WireDueCard {
  card_id: string
  kind: ReviewKind
  prompt_cue: string
  due_at: string | null
}

interface WireQueue {
  items: WireDueCard[]
  count: number
  limit: number
  due_total: number
  new_remaining: number
  new_limit: number
  done_today: number
  generated_at: string
}

interface WireSemantic {
  target_structure_present: boolean
  meaning_ok: boolean
  deviations: Array<{ type: DeviationType; quote: string; expected: string }>
  suggested_rating_without_capt: number
  reason_pt: string
}

interface WireLogged {
  card_id: string
  log_id: number
  rating: number
  suggested_rating: number | null
  is_override: boolean
  mode: string
  status: string
  state: string
  due_at: string
  interval_seconds: number
  matched: string | null
  reason_pt: string
  semantic: WireSemantic | null
  reveal: {
    target_sentence: string
    target_ipa: string | null
    pb_trap_tip: string | null
    registers: {
      casual: string | null
      native: string | null
      formal: string | null
    }
    audio: Array<{ speed: number; url: string }>
    answer_transcript: string | null
    answer_audio_url: string | null
  }
}

export class ReviewApiError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'ReviewApiError'
    this.status = status
  }
}

async function readError(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown }
    if (typeof payload.detail === 'string' && payload.detail)
      return payload.detail
  } catch {
    // Body is not JSON: fall through to the status text.
  }
  return response.statusText || `HTTP ${response.status}`
}

function asRating(value: number): Rating {
  if (value === 1 || value === 2 || value === 3 || value === 4) return value
  throw new ReviewApiError(`nota inválida vinda do servidor: ${value}`)
}

/** `GET /reviews/due`: the cue-only queue plus the counters of the day. */
export async function fetchReviewQueue(
  limit?: number,
  fetcher: Fetcher = apiFetch
): Promise<ReviewQueue> {
  const query =
    limit === undefined ? '' : `?limit=${encodeURIComponent(String(limit))}`
  const response = await fetcher(`${EXT_REVIEWS_PATH}/due${query}`, {
    credentials: 'include',
  })
  if (!response.ok)
    throw new ReviewApiError(await readError(response), response.status)
  const payload = (await response.json()) as WireQueue
  return {
    items: payload.items.map((item) => ({
      cardId: item.card_id,
      kind: item.kind,
      promptCue: item.prompt_cue,
      dueAt: item.due_at ?? null,
    })),
    progress: {
      dueTotal: payload.due_total,
      newRemaining: payload.new_remaining,
      newLimit: payload.new_limit,
      doneToday: payload.done_today,
      pageSize: payload.limit,
    },
  }
}

function mapLogged(wire: WireLogged): ReviewLogged {
  return {
    cardId: wire.card_id,
    logId: wire.log_id,
    rating: asRating(wire.rating),
    suggestedRating:
      wire.suggested_rating === null ? null : asRating(wire.suggested_rating),
    isOverride: wire.is_override,
    mode: wire.mode,
    status: wire.status,
    state: wire.state,
    dueAt: wire.due_at,
    intervalSeconds: wire.interval_seconds,
    matched: wire.matched ?? null,
    reasonPt: wire.reason_pt,
    semantic: wire.semantic
      ? {
          targetStructurePresent: wire.semantic.target_structure_present,
          meaningOk: wire.semantic.meaning_ok,
          deviations: wire.semantic.deviations.map((item) => ({
            type: item.type,
            quote: item.quote,
            expected: item.expected,
          })),
          modelRating: wire.semantic.suggested_rating_without_capt,
          reasonPt: wire.semantic.reason_pt,
        }
      : null,
    reveal: {
      targetSentence: wire.reveal.target_sentence,
      targetIpa: wire.reveal.target_ipa ?? null,
      pbTrapTip: wire.reveal.pb_trap_tip ?? null,
      registers: {
        casual: wire.reveal.registers?.casual ?? null,
        native: wire.reveal.registers?.native ?? null,
        formal: wire.reveal.registers?.formal ?? null,
      },
      audio: wire.reveal.audio.map((variant) => ({
        speed: variant.speed,
        url: variant.url,
      })),
      answerTranscript: wire.reveal.answer_transcript ?? null,
      answerAudioUrl: wire.reveal.answer_audio_url ?? null,
    },
  }
}

/** `POST /reviews/{card_id}` with the recorded answer (multipart). */
export async function submitReviewAnswer(
  cardId: string,
  answer: ReviewAnswerInput,
  fetcher: Fetcher = apiFetch
): Promise<ReviewLogged> {
  const body = new FormData()
  body.append('audio', answer.audio, answer.filename ?? 'answer.wav')
  body.append('transcript', answer.transcript)
  body.append(
    'onset_latency_ms',
    String(Math.max(0, Math.round(answer.onsetLatencyMs)))
  )
  const response = await fetcher(`${EXT_REVIEWS_PATH}/${cardId}`, {
    method: 'POST',
    body,
    credentials: 'include',
  })
  if (!response.ok)
    throw new ReviewApiError(await readError(response), response.status)
  return mapLogged((await response.json()) as WireLogged)
}

/** `POST /reviews/{card_id}` with `override_rating`: the learner's correction. */
export async function submitRatingOverride(
  cardId: string,
  rating: Rating,
  fetcher: Fetcher = apiFetch
): Promise<ReviewLogged> {
  const body = new FormData()
  body.append('override_rating', String(rating))
  const response = await fetcher(`${EXT_REVIEWS_PATH}/${cardId}`, {
    method: 'POST',
    body,
    credentials: 'include',
  })
  if (!response.ok)
    throw new ReviewApiError(await readError(response), response.status)
  return mapLogged((await response.json()) as WireLogged)
}

/**
 * The verbatim of the recording, from the app's STT route (`POST /api/stt`).
 *
 * The backend owns the provider key (ROADMAP §3.1 rule 6); the route is the same
 * one the conversation and the lesson recorder already use, so the review adds no
 * new speech integration.
 */
export async function transcribeAnswer(
  audio: Blob,
  studyPlanId: number,
  fetcher: Fetcher = apiFetch
): Promise<string> {
  const body = new FormData()
  body.append(
    'audio',
    audio,
    audio.type === 'audio/wav' ? 'answer.wav' : 'answer.webm'
  )
  body.append('study_plan_id', String(studyPlanId))
  const response = await fetcher(EXT_STT_PATH, {
    method: 'POST',
    body,
    credentials: 'include',
  })
  if (!response.ok)
    throw new ReviewApiError(await readError(response), response.status)
  const payload = (await response.json()) as { text?: unknown }
  const text = typeof payload.text === 'string' ? payload.text.trim() : ''
  if (!text)
    throw new ReviewApiError('a transcrição voltou vazia; grave de novo')
  return text
}
