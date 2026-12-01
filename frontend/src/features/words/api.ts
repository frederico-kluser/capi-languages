import { apiFetch } from '@/lib/api'

/**
 * Typed client of the word game (ROADMAP §4.5, §3.7, T4.6).
 *
 * Framework-free on purpose: the screens receive these functions as *ports*, so a
 * component test never touches the network and the real app injects `apiFetch`
 * (the authorized fetch of `@/lib/api`). The wire format is the one
 * `backend/app/ext/api/word_game.py` and `.../api/words.py` answer; the snake_case
 * payloads are mapped here and never leak into the components.
 */

export const EXT_WORD_GAME_PATH = '/api/ext/word-game'
export const EXT_WORDS_PATH = '/api/ext/words'
export const EXT_WORDS_RANKING_PATH = '/api/ext/words/ranking'

export type GameMode = 'endless' | 'time_attack_60' | 'time_attack_120'
export type GameStep = 'listen' | 'translate'
export type Tier = 'mastered' | 'consolidating' | 'learning' | 'new'

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

export interface Stats {
  wordsSeen: number
  wordsCorrect: number
  bestStreak: number
  medianRtMs: number | null
}

export interface GameSession {
  sessionId: string
  mode: GameMode
  startedAt: string
  endedAt: string | null
  durationS: number | null
  stats: Stats
}

export interface Clip {
  voice: string
  accent: string
  url: string
  speed: number
}

export interface RoundStep {
  step: GameStep
  options: string[]
}

export interface PronunciationStep {
  enabled: boolean
  availableIn: string
  affectsRating: boolean
}

/** One appearance: both option sets and the drawn voice, never the answer key. */
export interface Round {
  wordId: string
  position: number
  queue: 'error' | 'due' | 'new' | 'free'
  audio: Clip
  slow: Clip | null
  slowSpeed: number
  steps: RoundStep[]
  pronunciation: PronunciationStep
}

export interface Review {
  wordId: string
  logId: number
  entry: 'again' | 'hard' | 'good' | 'easy'
  rating: number
  mode: string
  wasNew: boolean
  state: string
  dueAt: string
  intervalSeconds: number
  stability: number | null
  difficulty: number | null
}

export interface WordFeedback {
  term: string
  ipa: string | null
  pos: string | null
  translationMain: string | null
  translationsAccepted: string[]
  exampleEn: string | null
  examplePt: string | null
  falseFriendNote: string | null
}

export interface Feedback {
  answerId: number
  wordId: string
  step: GameStep
  isCorrect: boolean
  chosen: string
  correctOption: string
  roundFinished: boolean
  nextStep: GameStep | null
  requeueAfter: number | null
  review: Review | null
  word: WordFeedback | null
  stats: Stats
}

export interface AnswerInput {
  sessionId: string
  wordId: string
  step: GameStep
  chosen: string
  rtMs: number
  replays: number
  voice: string | null
}

export interface SessionSummary {
  sessionId: string
  endedAt: string
  alreadyEnded: boolean
  stats: Stats
}

export interface AmbiguousInput {
  wordId: string
  step: GameStep
  option: string
}

export interface AmbiguousReport {
  wordId: string
  step: GameStep
  optionText: string
  reportedAmbiguous: number
  removed: boolean
}

export interface Records {
  sessions: number
  wordsCorrect: number
  minutesPlayed: number
  wordsPerMinute: number | null
  bestStreak: number
  medianRtMs: number | null
}

export interface RankItem {
  wordId: string
  term: string
  translationMain: string | null
  ipa: string | null
  pos: string | null
  status: string
  tier: Tier
  stabilityDays: number | null
  accuracy: number | null
  appearances: number
  medianRtMs: number | null
  dueAt: string | null
  audioVoices: number
}

export interface RankingReport {
  items: RankItem[]
  counts: Record<Tier, number>
  records: Records
  needsAttention: string[]
  generatedAt: string
}

export interface BankWord {
  id: string
  term: string
  termNorm: string
  pos: string | null
  ipa: string | null
  translationMain: string | null
  translationsAccepted: string[]
  exampleEn: string | null
  examplePt: string | null
  falseFriendNote: string | null
  status: string
  source: string
  createdAt: string | null
  dueAt: string | null
}

export class WordGameError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'WordGameError'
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

async function request(
  fetcher: Fetcher,
  url: string,
  init?: RequestInit
): Promise<Record<string, unknown>> {
  const response = await fetcher(url, init)
  if (!response.ok) {
    throw new WordGameError(await readError(response), response.status)
  }
  return (await response.json()) as Record<string, unknown>
}

function json(body: unknown): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  }
}

const numberOrNull = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null

const stringOrNull = (value: unknown): string | null =>
  typeof value === 'string' && value ? value : null

export function mapStats(wire: Record<string, unknown> | undefined): Stats {
  return {
    wordsSeen: Number(wire?.words_seen ?? 0),
    wordsCorrect: Number(wire?.words_correct ?? 0),
    bestStreak: Number(wire?.best_streak ?? 0),
    medianRtMs: numberOrNull(wire?.median_rt_ms),
  }
}

export function mapSession(wire: Record<string, unknown>): GameSession {
  return {
    sessionId: String(wire.session_id),
    mode: String(wire.mode) as GameMode,
    startedAt: String(wire.started_at),
    endedAt: stringOrNull(wire.ended_at),
    durationS: numberOrNull(wire.duration_s),
    stats: mapStats(wire.stats as Record<string, unknown> | undefined),
  }
}

function mapClip(
  wire: Record<string, unknown> | null | undefined
): Clip | null {
  if (!wire || typeof wire.url !== 'string') return null
  return {
    voice: String(wire.voice ?? ''),
    accent: String(wire.accent ?? ''),
    url: String(wire.url),
    speed: Number(wire.speed ?? 1),
  }
}

export function mapRound(wire: Record<string, unknown>): Round {
  const steps = Array.isArray(wire.steps) ? wire.steps : []
  const pronunciation = (wire.pronunciation ?? {}) as Record<string, unknown>
  return {
    wordId: String(wire.word_id),
    position: Number(wire.position ?? 0),
    queue: String(wire.queue ?? 'free') as Round['queue'],
    audio: mapClip(wire.audio as Record<string, unknown>) ?? {
      voice: '',
      accent: '',
      url: '',
      speed: 1,
    },
    slow: mapClip(wire.slow as Record<string, unknown> | null),
    slowSpeed: Number(wire.slow_speed ?? 0.75),
    steps: steps.map((item) => {
      const step = item as Record<string, unknown>
      return {
        step: String(step.step) as GameStep,
        options: Array.isArray(step.options) ? step.options.map(String) : [],
      }
    }),
    pronunciation: {
      enabled: Boolean(pronunciation.enabled),
      availableIn: String(pronunciation.available_in ?? 'T6.5'),
      affectsRating: Boolean(pronunciation.affects_rating),
    },
  }
}

export function mapReview(
  wire: Record<string, unknown> | null | undefined
): Review | null {
  if (!wire) return null
  return {
    wordId: String(wire.word_id),
    logId: Number(wire.log_id ?? 0),
    entry: String(wire.entry ?? 'good') as Review['entry'],
    rating: Number(wire.rating ?? 0),
    mode: String(wire.mode ?? ''),
    wasNew: Boolean(wire.was_new),
    state: String(wire.state ?? ''),
    dueAt: String(wire.due_at ?? ''),
    intervalSeconds: Number(wire.interval_seconds ?? 0),
    stability: numberOrNull(wire.stability),
    difficulty: numberOrNull(wire.difficulty),
  }
}

export function mapFeedback(wire: Record<string, unknown>): Feedback {
  const word = wire.word as Record<string, unknown> | null | undefined
  return {
    answerId: Number(wire.answer_id ?? 0),
    wordId: String(wire.word_id),
    step: String(wire.step) as GameStep,
    isCorrect: Boolean(wire.is_correct),
    chosen: String(wire.chosen ?? ''),
    correctOption: String(wire.correct_option ?? ''),
    roundFinished: Boolean(wire.round_finished),
    nextStep: (stringOrNull(wire.next_step) as GameStep | null) ?? null,
    requeueAfter: numberOrNull(wire.requeue_after),
    review: mapReview(wire.review as Record<string, unknown> | null),
    word: word
      ? {
          term: String(word.term ?? ''),
          ipa: stringOrNull(word.ipa),
          pos: stringOrNull(word.pos),
          translationMain: stringOrNull(word.translation_main),
          translationsAccepted: Array.isArray(word.translations_accepted)
            ? word.translations_accepted.map(String)
            : [],
          exampleEn: stringOrNull(word.example_en),
          examplePt: stringOrNull(word.example_pt),
          falseFriendNote: stringOrNull(word.false_friend_note),
        }
      : null,
    stats: mapStats(wire.stats as Record<string, unknown> | undefined),
  }
}

export function mapSummary(wire: Record<string, unknown>): SessionSummary {
  return {
    sessionId: String(wire.session_id),
    endedAt: String(wire.ended_at),
    alreadyEnded: Boolean(wire.already_ended),
    stats: mapStats(wire.stats as Record<string, unknown> | undefined),
  }
}

export function mapAmbiguous(wire: Record<string, unknown>): AmbiguousReport {
  return {
    wordId: String(wire.word_id),
    step: String(wire.step) as GameStep,
    optionText: String(wire.option_text),
    reportedAmbiguous: Number(wire.reported_ambiguous ?? 0),
    removed: Boolean(wire.removed),
  }
}

export function mapRankItem(wire: Record<string, unknown>): RankItem {
  return {
    wordId: String(wire.word_id),
    term: String(wire.term),
    translationMain: stringOrNull(wire.translation_main),
    ipa: stringOrNull(wire.ipa),
    pos: stringOrNull(wire.pos),
    status: String(wire.status ?? ''),
    tier: String(wire.tier ?? 'new') as Tier,
    stabilityDays: numberOrNull(wire.stability_days),
    accuracy: numberOrNull(wire.accuracy),
    appearances: Number(wire.appearances ?? 0),
    medianRtMs: numberOrNull(wire.median_rt_ms),
    dueAt: stringOrNull(wire.due_at),
    audioVoices: Number(wire.audio_voices ?? 0),
  }
}

export function mapRanking(wire: Record<string, unknown>): RankingReport {
  const counts = (wire.counts ?? {}) as Record<string, unknown>
  const records = (wire.records ?? {}) as Record<string, unknown>
  return {
    items: Array.isArray(wire.items)
      ? wire.items.map((item) => mapRankItem(item as Record<string, unknown>))
      : [],
    counts: {
      mastered: Number(counts.mastered ?? 0),
      consolidating: Number(counts.consolidating ?? 0),
      learning: Number(counts.learning ?? 0),
      new: Number(counts.new ?? 0),
    },
    records: {
      sessions: Number(records.sessions ?? 0),
      wordsCorrect: Number(records.words_correct ?? 0),
      minutesPlayed: Number(records.minutes_played ?? 0),
      wordsPerMinute: numberOrNull(records.words_per_minute),
      bestStreak: Number(records.best_streak ?? 0),
      medianRtMs: numberOrNull(records.median_rt_ms),
    },
    needsAttention: Array.isArray(wire.needs_attention)
      ? wire.needs_attention.map(String)
      : [],
    generatedAt: String(wire.generated_at ?? ''),
  }
}

export function mapBankWord(wire: Record<string, unknown>): BankWord {
  return {
    id: String(wire.id),
    term: String(wire.term),
    termNorm: String(wire.term_norm ?? ''),
    pos: stringOrNull(wire.pos),
    ipa: stringOrNull(wire.ipa),
    translationMain: stringOrNull(wire.translation_main),
    translationsAccepted: Array.isArray(wire.translations_accepted)
      ? wire.translations_accepted.map(String)
      : [],
    exampleEn: stringOrNull(wire.example_en),
    examplePt: stringOrNull(wire.example_pt),
    falseFriendNote: stringOrNull(wire.false_friend_note),
    status: String(wire.status ?? ''),
    source: String(wire.source ?? ''),
    createdAt: stringOrNull(wire.created_at),
    dueAt: stringOrNull(wire.due_at),
  }
}

// -- word game ------------------------------------------------------------- //
export async function startGameSession(
  mode: GameMode,
  fetcher: Fetcher = apiFetch
): Promise<GameSession> {
  const wire = await request(
    fetcher,
    `${EXT_WORD_GAME_PATH}/sessions`,
    json({ mode })
  )
  return mapSession(wire)
}

/** The next appearance, or `null` when the bank has nothing left to play. */
export async function fetchNextWord(
  sessionId: string,
  fetcher: Fetcher = apiFetch
): Promise<Round | null> {
  const response = await fetcher(
    `${EXT_WORD_GAME_PATH}/next?session_id=${encodeURIComponent(sessionId)}`,
    { credentials: 'include' }
  )
  if (!response.ok) {
    throw new WordGameError(await readError(response), response.status)
  }
  const wire = (await response.json()) as {
    word?: Record<string, unknown> | null
  }
  return wire.word ? mapRound(wire.word) : null
}

export async function submitAnswer(
  input: AnswerInput,
  fetcher: Fetcher = apiFetch
): Promise<Feedback> {
  const wire = await request(
    fetcher,
    `${EXT_WORD_GAME_PATH}/answers`,
    json({
      session_id: input.sessionId,
      word_id: input.wordId,
      step: input.step,
      chosen: input.chosen,
      rt_ms: input.rtMs,
      replays: input.replays,
      voice: input.voice,
    })
  )
  return mapFeedback(wire)
}

export async function endGameSession(
  sessionId: string,
  fetcher: Fetcher = apiFetch
): Promise<SessionSummary> {
  const wire = await request(
    fetcher,
    `${EXT_WORD_GAME_PATH}/sessions/${encodeURIComponent(sessionId)}/end`,
    { method: 'POST', credentials: 'include' }
  )
  return mapSummary(wire)
}

export async function reportAmbiguous(
  input: AmbiguousInput,
  fetcher: Fetcher = apiFetch
): Promise<AmbiguousReport> {
  const wire = await request(
    fetcher,
    `${EXT_WORD_GAME_PATH}/ambiguous`,
    json({ word_id: input.wordId, step: input.step, option: input.option })
  )
  return mapAmbiguous(wire)
}

// -- bank and ranking ------------------------------------------------------ //
export async function fetchBank(
  fetcher: Fetcher = apiFetch,
  query: string = ''
): Promise<BankWord[]> {
  const suffix = query ? `?query=${encodeURIComponent(query)}` : ''
  const wire = await request(fetcher, `${EXT_WORDS_PATH}${suffix}`, {
    credentials: 'include',
  })
  const items = Array.isArray(wire.items) ? wire.items : []
  return items.map((item) => mapBankWord(item as Record<string, unknown>))
}

export async function addWord(
  term: string,
  translationMain: string | null,
  fetcher: Fetcher = apiFetch
): Promise<BankWord> {
  const wire = await request(
    fetcher,
    EXT_WORDS_PATH,
    json({
      term,
      translation_main: translationMain || null,
      source: 'manual',
    })
  )
  return mapBankWord(wire.word as Record<string, unknown>)
}

export async function patchWord(
  wordId: string,
  patch: Record<string, unknown>,
  fetcher: Fetcher = apiFetch
): Promise<BankWord> {
  const response = await fetcher(
    `${EXT_WORDS_PATH}/${encodeURIComponent(wordId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify(patch),
    }
  )
  if (!response.ok) {
    throw new WordGameError(await readError(response), response.status)
  }
  return mapBankWord((await response.json()) as Record<string, unknown>)
}

export async function fetchRanking(
  fetcher: Fetcher = apiFetch
): Promise<RankingReport> {
  const wire = await request(fetcher, EXT_WORDS_RANKING_PATH, {
    credentials: 'include',
  })
  return mapRanking(wire)
}
