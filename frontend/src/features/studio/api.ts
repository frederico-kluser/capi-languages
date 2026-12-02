import { apiFetch } from '@/lib/api'
import type {
  AudioVariant,
  DeviationAudit,
  Fetcher,
  GuideVariant,
  HistoryTake,
  OverallAudit,
  Progression,
  Register,
  StudioCard,
  StudioOpen,
  Take,
  TakeAudit,
  TakeEvaluation,
  TakeHistory,
  TakeInput,
  WordAudit,
} from './types'

/**
 * Client of the Take Studio (ROADMAP T6.1, §3.7).
 *
 * Three responsibilities, all framework-free so they can be unit-tested without a
 * browser:
 *
 * - `GET /api/ext/takes/{card_id}` — the card, its three register variants with
 *   the guided clips of the T3.4 cache, the take history and the practice attempt;
 * - `POST /api/ext/takes` — one recording (multipart) re-evaluated synchronously
 *   by the T5.1 CAPT path (< 2 s p50); the `Idempotency-Key` makes a retry free;
 * - `GET /api/ext/takes/{card_id}/history` — the history with the best score.
 *
 * The backend derives the learner from the upstream JWT, so nothing here carries
 * a credential: the app's `apiFetch` adds it and rotates the token when needed.
 */

export const EXT_TAKES_PATH = '/api/ext/takes'

export class StudioApiError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'StudioApiError'
    this.status = status
  }
}

/** The bodies FastAPI answers (`backend/app/ext/api/takes.py`). */
interface WireCard {
  card_id: string
  status: string
  prompt_cue: string
  target_sentence: string
  target_ipa: string | null
  pb_trap_tip: string | null
}

interface WireAudioVariant {
  speed: number
  url: string
}

interface WireGuideVariant {
  register: Register
  text: string
  audio: WireAudioVariant[]
}

interface WireWordAudit {
  index: number
  token: string
  word: string | null
  score: number | null
  mark: WordAudit['mark']
  expected_ipa: string | null
  heard_ipa: string | null
  taxonomy: string | null
  rule: string | null
  pb_hint: string | null
}

interface WireDeviationAudit {
  taxonomy: string
  word: string
  expected_ipa: string
  heard_ipa: string
  score: number
  rule: string
  pb_hint: string | null
}

interface WireOverall {
  accuracy_score: number
  fluency_score: number | null
  completeness_score: number | null
  prosody_score: number | null
  pron_score: number | null
}

interface WireAudit {
  sentence: string
  words: WireWordAudit[]
  deviations: WireDeviationAudit[]
  tips: string[]
  overall: WireOverall
}

interface WireHistoryTake {
  take_id: string
  score: number
  register: Register
  guide_speed: number
  created_at: string
  latency_ms: number
  is_best: boolean
}

interface WireHistory {
  takes: WireHistoryTake[]
  count: number
  best_score: number | null
  best_take_id: string | null
}

interface WireProgression {
  guide_speeds: number[]
  target_score: number
  next_speed: number
  min_reps: number
  max_reps: number
  reps: number
  fatigue: boolean
  suggest_other_passage: boolean
  can_take_more: boolean
  target_reached: boolean
}

interface WireTake {
  take_id: string
  card_id: string
  attempt_id: string
  register: Register
  guide_speed: number
  score: number
  best_score: number
  is_best: boolean
  target_reached: boolean
  created_at: string
  latency_ms: number
  requests: number
  audio_url: string | null
  audit: WireAudit
}

interface WireEvaluation {
  take: WireTake
  history: WireHistory
  progression: WireProgression
  evidence: Record<string, unknown>
  idempotent_replay: boolean
}

interface WireStudio {
  card: WireCard
  variants: WireGuideVariant[]
  attempt_id: string
  history: WireHistory
  progression: WireProgression
  latest: WireTake | null
}

async function readError(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown }
    if (typeof payload.detail === 'string' && payload.detail)
      return payload.detail
  } catch {
    // The body is not JSON: fall through to the status text.
  }
  return response.statusText || `HTTP ${response.status}`
}

function mapAudio(audio: WireAudioVariant[]): AudioVariant[] {
  return audio
    .filter(
      (item) => Number.isFinite(item.speed) && typeof item.url === 'string'
    )
    .map((item) => ({ speed: item.speed, url: item.url }))
    .sort((left, right) => left.speed - right.speed)
}

function mapVariant(variant: WireGuideVariant): GuideVariant {
  return {
    register: variant.register,
    text: variant.text,
    audio: mapAudio(variant.audio ?? []),
  }
}

function mapCard(card: WireCard): StudioCard {
  return {
    cardId: card.card_id,
    status: card.status,
    promptCue: card.prompt_cue,
    targetSentence: card.target_sentence,
    targetIpa: card.target_ipa ?? null,
    pbTrapTip: card.pb_trap_tip ?? null,
  }
}

function mapWord(word: WireWordAudit): WordAudit {
  return {
    index: word.index,
    token: word.token,
    word: word.word ?? null,
    score: word.score ?? null,
    mark: word.mark,
    expectedIpa: word.expected_ipa ?? null,
    heardIpa: word.heard_ipa ?? null,
    taxonomy: word.taxonomy ?? null,
    rule: word.rule ?? null,
    pbHint: word.pb_hint ?? null,
  }
}

function mapDeviation(deviation: WireDeviationAudit): DeviationAudit {
  return {
    taxonomy: deviation.taxonomy,
    word: deviation.word,
    expectedIpa: deviation.expected_ipa,
    heardIpa: deviation.heard_ipa,
    score: deviation.score,
    rule: deviation.rule,
    pbHint: deviation.pb_hint ?? null,
  }
}

function mapOverall(overall: WireOverall): OverallAudit {
  return {
    accuracyScore: overall.accuracy_score,
    fluencyScore: overall.fluency_score ?? null,
    completenessScore: overall.completeness_score ?? null,
    prosodyScore: overall.prosody_score ?? null,
    pronScore: overall.pron_score ?? null,
  }
}

function mapAudit(audit: WireAudit): TakeAudit {
  return {
    sentence: audit.sentence,
    words: (audit.words ?? []).map(mapWord),
    deviations: (audit.deviations ?? []).map(mapDeviation),
    tips: audit.tips ?? [],
    overall: mapOverall(audit.overall),
  }
}

function mapHistoryTake(take: WireHistoryTake): HistoryTake {
  return {
    takeId: take.take_id,
    score: take.score,
    register: take.register,
    guideSpeed: take.guide_speed,
    createdAt: take.created_at,
    latencyMs: take.latency_ms,
    isBest: take.is_best,
  }
}

function mapHistory(history: WireHistory): TakeHistory {
  return {
    takes: (history.takes ?? []).map(mapHistoryTake),
    count: history.count,
    bestScore: history.best_score ?? null,
    bestTakeId: history.best_take_id ?? null,
  }
}

function mapProgression(progression: WireProgression): Progression {
  return {
    guideSpeeds: progression.guide_speeds,
    targetScore: progression.target_score,
    nextSpeed: progression.next_speed,
    minReps: progression.min_reps,
    maxReps: progression.max_reps,
    reps: progression.reps,
    fatigue: progression.fatigue,
    suggestOtherPassage: progression.suggest_other_passage,
    canTakeMore: progression.can_take_more,
    targetReached: progression.target_reached,
  }
}

function mapTake(take: WireTake): Take {
  return {
    takeId: take.take_id,
    cardId: take.card_id,
    attemptId: take.attempt_id,
    register: take.register,
    guideSpeed: take.guide_speed,
    score: take.score,
    bestScore: take.best_score,
    isBest: take.is_best,
    targetReached: take.target_reached,
    createdAt: take.created_at,
    latencyMs: take.latency_ms,
    requests: take.requests,
    audioUrl: take.audio_url ?? null,
    audit: mapAudit(take.audit),
  }
}

function mapStudio(studio: WireStudio): StudioOpen {
  return {
    card: mapCard(studio.card),
    variants: (studio.variants ?? []).map(mapVariant),
    attemptId: studio.attempt_id,
    history: mapHistory(studio.history),
    progression: mapProgression(studio.progression),
    latest: studio.latest ? mapTake(studio.latest) : null,
  }
}

function mapEvaluation(evaluation: WireEvaluation): TakeEvaluation {
  return {
    take: mapTake(evaluation.take),
    history: mapHistory(evaluation.history),
    progression: mapProgression(evaluation.progression),
    evidence: evaluation.evidence ?? {},
    idempotentReplay: evaluation.idempotent_replay,
  }
}

/** `GET /takes/{card_id}` — everything the studio needs to open. */
export async function fetchStudio(
  cardId: string,
  fetcher: Fetcher = apiFetch
): Promise<StudioOpen> {
  const response = await fetcher(
    `${EXT_TAKES_PATH}/${encodeURIComponent(cardId)}`,
    {
      credentials: 'include',
    }
  )
  if (!response.ok)
    throw new StudioApiError(await readError(response), response.status)
  return mapStudio((await response.json()) as WireStudio)
}

/** `GET /takes/{card_id}/history` — the take history with the best score. */
export async function fetchTakeHistory(
  cardId: string,
  fetcher: Fetcher = apiFetch
): Promise<TakeHistory> {
  const response = await fetcher(
    `${EXT_TAKES_PATH}/${encodeURIComponent(cardId)}/history`,
    { credentials: 'include' }
  )
  if (!response.ok)
    throw new StudioApiError(await readError(response), response.status)
  return mapHistory((await response.json()) as WireHistory)
}

/** `POST /takes` — submit one recording for the synchronous re-evaluation. */
export async function submitTake(
  cardId: string,
  input: TakeInput,
  fetcher: Fetcher = apiFetch
): Promise<TakeEvaluation> {
  const form = new FormData()
  form.append('card_id', cardId)
  form.append('audio', input.audio, input.filename ?? 'take.wav')
  if (input.attemptId) form.append('attempt_id', input.attemptId)
  if (input.register) form.append('register', input.register)
  if (input.guideSpeed !== undefined)
    form.append('guide_speed', String(input.guideSpeed))
  const headers: Record<string, string> = {}
  if (input.idempotencyKey) headers['Idempotency-Key'] = input.idempotencyKey
  const response = await fetcher(EXT_TAKES_PATH, {
    method: 'POST',
    body: form,
    headers,
    credentials: 'include',
  })
  if (!response.ok)
    throw new StudioApiError(await readError(response), response.status)
  return mapEvaluation((await response.json()) as WireEvaluation)
}

/**
 * A client-generated idempotency key for one recording.
 *
 * The studio reuses the key when the same audio is retried (a network failure is
 * not a second paid CAPT call), and creates a new one for every new take.
 */
export function newIdempotencyKey(): string {
  const cryptoLike = globalThis.crypto as
    { randomUUID?: () => string } | undefined
  if (cryptoLike?.randomUUID) return cryptoLike.randomUUID()
  return `take-${Date.now()}-${Math.random().toString(16).slice(2)}`
}
