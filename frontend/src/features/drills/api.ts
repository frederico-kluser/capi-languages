import { apiFetch } from '@/lib/api'

/**
 * Typed client of the Drills menu (ROADMAP §7 T6.4, §3.7).
 *
 * Framework-free on purpose: the screens receive these functions as *ports*, so a
 * component test never touches the network and the real app injects `apiFetch`
 * (the authorized fetch of `@/lib/api`). The wire format is the one
 * `backend/app/ext/api/drills.py` answers; the snake_case payloads are mapped here
 * and never leak into the components.
 *
 * Two invariants travel with every payload: `countsInScoreboard` is always false
 * (a drill result never enters the global error scoreboard) and the repetition /
 * session ceilings come from `content/protocols/shadowing.yaml`, never from this
 * file.
 */

export const EXT_DRILLS_PATH = '/api/ext/drills'

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

export interface RepetitionBounds {
  min: number
  max: number
}

export interface ShadowingProtocol {
  activity: 'shadowing'
  strand: 'study'
  passageSeconds: [number, number]
  repetitions: RepetitionBounds
  sessionMinutes: [number, number]
  warningMinutes: number
  recordLastTake: boolean
  takesKept: number
  feedbackFocus: string[]
  feedbackAvoid: string[]
}

export interface PairCategory {
  id: string
  label: string
  taxonomy: string
  pairCount: number
}

export interface MinimalPairsMenu {
  activity: 'minimal_pairs'
  voicesMin: number
  pairCount: number
  categories: PairCategory[]
  productionStepPt: string
}

export interface CaptLocalInfo {
  enabled: boolean
  configured: boolean
  serviceUrl: string | null
  notePt: string
}

export interface DrillsMenu {
  shadowing: ShadowingProtocol
  minimalPairs: MinimalPairsMenu
  captLocal: CaptLocalInfo
  countsInScoreboard: false
  scoreboardNotePt: string
}

export interface PairClip {
  voice: string
  accent: string
  speed: number
  url: string
}

export interface PairWord {
  word: string
  ipa: string
  glossPt: string
}

export interface MinimalPair {
  id: string
  categoryId: string
  categoryLabel: string
  taxonomy: string
  kind: string
  perception: boolean
  production: boolean
  a: PairWord
  b: PairWord
  trapPt: string
  sentence: string
  audioA: PairClip[]
  audioB: PairClip[]
  audioReady: boolean
}

export interface CategoryPriority {
  categoryId: string
  label: string
  taxonomy: string
  mastery: number | null
}

export interface MinimalPairsPage {
  items: MinimalPair[]
  count: number
  limit: number
  voicesMin: number
  prioritizedBy: CategoryPriority[]
  noticePt: string | null
  countsInScoreboard: false
  scoreboardNotePt: string
}

export interface ShadowingExcerpt {
  id: string
  titlePt: string
  text: string
  sentences: string[]
  estimatedSeconds: number
  source: 'built_in' | 'imported'
}

export interface SpeedClip {
  speed: number
  voice: string
  accent: string
  url: string
}

export interface ShadowingAudio {
  excerpt: ShadowingExcerpt
  audio: SpeedClip[]
  referenceAudioUrl: string
  generated: number
  cacheHits: number
  costUsd: number
  latencyMs: number
  provider: string
  model: string
}

export interface ShadowingExcerpts {
  items: ShadowingExcerpt[]
  count: number
  passageSeconds: [number, number]
  repetitions: RepetitionBounds
  sessionMinutes: [number, number]
}

export interface ContourPoint {
  word: string
  accuracyScore: number
  offsetMs: number
  durationMs: number
  errorType: string
}

export interface Pause {
  startMs: number
  durationMs: number
}

export interface Rhythm {
  targetSeconds: number
  spokenSeconds: number
  articulationRateWpm: number | null
  ratio: number | null
}

export interface ShadowingEvaluation {
  prosodyScore: number | null
  accuracyScore: number
  fluencyScore: number | null
  unexpectedBreak: boolean
  missingBreak: boolean
  monotone: boolean
  contour: ContourPoint[]
  pauses: Pause[]
  rhythm: Rhythm
  takes: number
  takesKept: number
  recordLastTake: boolean
  takeKey: string
  takeUrl: string
  countsInScoreboard: false
  scoreboardNotePt: string
  notePt: string
}

export interface PhonemeScore {
  phoneme: string
  score: number
  expected: boolean
  heard: string | null
}

export interface ProductionDeviation {
  taxonomy: string
  word: string
  expectedIpa: string
  heardIpa: string
  score: number
  rule: string
}

export interface ProductionDrill {
  pairId: string
  targetWord: string
  targetIpa: string
  expectedIpa: string
  heardIpa: string | null
  accuracyScore: number
  pronScore: number | null
  fluencyScore: number | null
  phonemes: PhonemeScore[]
  deviations: ProductionDeviation[]
  indicative: true
  affectsRating: false
  countsInScoreboard: false
  scoreboardNotePt: string
  notePt: string
}

export class DrillsError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'DrillsError'
    this.status = status
  }
}

async function readError(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown }
    if (typeof payload.detail === 'string' && payload.detail) return payload.detail
  } catch {
    // Body is not JSON: fall through to the status text.
  }
  return response.statusText || `HTTP ${response.status}`
}

async function requestJson(
  fetcher: Fetcher,
  url: string,
  init?: RequestInit
): Promise<Record<string, unknown>> {
  const response = await fetcher(url, init)
  if (!response.ok) {
    throw new DrillsError(await readError(response), response.status)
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

const number = (value: unknown, fallback = 0): number =>
  typeof value === 'number' && Number.isFinite(value) ? value : fallback

const numberOrNull = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null

const string = (value: unknown): string => (typeof value === 'string' ? value : '')

const stringOrNull = (value: unknown): string | null =>
  typeof value === 'string' && value ? value : null

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function list<T>(value: unknown, map: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(map) : []
}

export function mapClip(wire: unknown): PairClip {
  const item = record(wire)
  return {
    voice: string(item.voice),
    accent: string(item.accent),
    speed: number(item.speed, 1),
    url: string(item.url),
  }
}

export function mapPairWord(wire: unknown): PairWord {
  const item = record(wire)
  return {
    word: string(item.word),
    ipa: string(item.ipa),
    glossPt: string(item.gloss_pt),
  }
}

export function mapMinimalPair(wire: unknown): MinimalPair {
  const item = record(wire)
  return {
    id: string(item.id),
    categoryId: string(item.category_id),
    categoryLabel: string(item.category_label),
    taxonomy: string(item.taxonomy),
    kind: string(item.kind),
    perception: Boolean(item.perception),
    production: Boolean(item.production ?? true),
    a: mapPairWord(item.a),
    b: mapPairWord(item.b),
    trapPt: string(item.trap_pt),
    sentence: string(item.sentence),
    audioA: list(item.audio_a, mapClip),
    audioB: list(item.audio_b, mapClip),
    audioReady: Boolean(item.audio_ready),
  }
}

export function mapCategory(wire: unknown): PairCategory {
  const item = record(wire)
  return {
    id: string(item.id),
    label: string(item.label),
    taxonomy: string(item.taxonomy),
    pairCount: number(item.pair_count),
  }
}

export function mapPriority(wire: unknown): CategoryPriority {
  const item = record(wire)
  return {
    categoryId: string(item.category_id),
    label: string(item.label),
    taxonomy: string(item.taxonomy),
    mastery: numberOrNull(item.mastery),
  }
}

export function mapDrillsMenu(wire: Record<string, unknown>): DrillsMenu {
  const shadowing = record(wire.shadowing)
  const minimal = record(wire.minimal_pairs)
  const captLocal = record(wire.capt_local)
  const passage = Array.isArray(shadowing.passage_seconds)
    ? shadowing.passage_seconds
    : [60, 90]
  const session = Array.isArray(shadowing.session_minutes)
    ? shadowing.session_minutes
    : [10, 15]
  return {
    shadowing: {
      activity: 'shadowing',
      strand: 'study',
      passageSeconds: [number(passage[0], 60), number(passage[1], 90)],
      repetitions: {
        min: number(record(shadowing.repetitions).min, 5),
        max: number(record(shadowing.repetitions).max, 8),
      },
      sessionMinutes: [number(session[0], 10), number(session[1], 15)],
      warningMinutes: number(shadowing.warning_minutes, 10),
      recordLastTake: Boolean(shadowing.record_last_take ?? true),
      takesKept: number(shadowing.takes_kept, 1),
      feedbackFocus: list(shadowing.feedback_focus, String),
      feedbackAvoid: list(shadowing.feedback_avoid, String),
    },
    minimalPairs: {
      activity: 'minimal_pairs',
      voicesMin: number(minimal.voices_min, 4),
      pairCount: number(minimal.pair_count),
      categories: list(minimal.categories, mapCategory),
      productionStepPt: string(minimal.production_step_pt),
    },
    captLocal: {
      enabled: Boolean(captLocal.enabled),
      configured: Boolean(captLocal.configured),
      serviceUrl: stringOrNull(captLocal.service_url),
      notePt: string(captLocal.note_pt),
    },
    countsInScoreboard: false,
    scoreboardNotePt: string(wire.scoreboard_note_pt),
  }
}

export function mapMinimalPairsPage(wire: Record<string, unknown>): MinimalPairsPage {
  return {
    items: list(wire.items, mapMinimalPair),
    count: number(wire.count),
    limit: number(wire.limit),
    voicesMin: number(wire.voices_min, 4),
    prioritizedBy: list(wire.prioritized_by, mapPriority),
    noticePt: stringOrNull(wire.notice_pt),
    countsInScoreboard: false,
    scoreboardNotePt: string(wire.scoreboard_note_pt),
  }
}

export function mapShadowingExcerpt(wire: unknown): ShadowingExcerpt {
  const item = record(wire)
  return {
    id: string(item.id),
    titlePt: string(item.title_pt),
    text: string(item.text),
    sentences: list(item.sentences, String),
    estimatedSeconds: number(item.estimated_seconds),
    source: item.source === 'imported' ? 'imported' : 'built_in',
  }
}

export function mapShadowingAudio(wire: Record<string, unknown>): ShadowingAudio {
  return {
    excerpt: mapShadowingExcerpt(wire.excerpt),
    audio: list(wire.audio, (item) => {
      const clip = record(item)
      return {
        speed: number(clip.speed, 1),
        voice: string(clip.voice),
        accent: string(clip.accent),
        url: string(clip.url),
      }
    }),
    referenceAudioUrl: string(wire.reference_audio_url),
    generated: number(wire.generated),
    cacheHits: number(wire.cache_hits),
    costUsd: number(wire.cost_usd),
    latencyMs: number(wire.latency_ms),
    provider: string(wire.provider),
    model: string(wire.model),
  }
}

export function mapShadowingExcerpts(
  wire: Record<string, unknown>
): ShadowingExcerpts {
  const passage = Array.isArray(wire.passage_seconds) ? wire.passage_seconds : [60, 90]
  const session = Array.isArray(wire.session_minutes)
    ? wire.session_minutes
    : [10, 15]
  const repetitions = record(wire.repetitions)
  return {
    items: list(wire.items, mapShadowingExcerpt),
    count: number(wire.count),
    passageSeconds: [number(passage[0], 60), number(passage[1], 90)],
    repetitions: {
      min: number(repetitions.min, 5),
      max: number(repetitions.max, 8),
    },
    sessionMinutes: [number(session[0], 10), number(session[1], 15)],
  }
}

export function mapShadowingEvaluation(
  wire: Record<string, unknown>
): ShadowingEvaluation {
  const rhythm = record(wire.rhythm)
  return {
    prosodyScore: numberOrNull(wire.prosody_score),
    accuracyScore: number(wire.accuracy_score),
    fluencyScore: numberOrNull(wire.fluency_score),
    unexpectedBreak: Boolean(wire.unexpected_break),
    missingBreak: Boolean(wire.missing_break),
    monotone: Boolean(wire.monotone),
    contour: list(wire.contour, (item) => {
      const point = record(item)
      return {
        word: string(point.word),
        accuracyScore: number(point.accuracy_score),
        offsetMs: number(point.offset_ms),
        durationMs: number(point.duration_ms),
        errorType: string(point.error_type),
      }
    }),
    pauses: list(wire.pauses, (item) => {
      const pause = record(item)
      return { startMs: number(pause.start_ms), durationMs: number(pause.duration_ms) }
    }),
    rhythm: {
      targetSeconds: number(rhythm.target_seconds),
      spokenSeconds: number(rhythm.spoken_seconds),
      articulationRateWpm: numberOrNull(rhythm.articulation_rate_wpm),
      ratio: numberOrNull(rhythm.ratio),
    },
    takes: number(wire.takes),
    takesKept: number(wire.takes_kept, 1),
    recordLastTake: Boolean(wire.record_last_take ?? true),
    takeKey: string(wire.take_key),
    takeUrl: string(wire.take_url),
    countsInScoreboard: false,
    scoreboardNotePt: string(wire.scoreboard_note_pt),
    notePt: string(wire.note_pt),
  }
}

export function mapProduction(wire: Record<string, unknown>): ProductionDrill {
  return {
    pairId: string(wire.pair_id),
    targetWord: string(wire.target_word),
    targetIpa: string(wire.target_ipa),
    expectedIpa: string(wire.expected_ipa),
    heardIpa: stringOrNull(wire.heard_ipa),
    accuracyScore: number(wire.accuracy_score),
    pronScore: numberOrNull(wire.pron_score),
    fluencyScore: numberOrNull(wire.fluency_score),
    phonemes: list(wire.phonemes, (item) => {
      const phoneme = record(item)
      return {
        phoneme: string(phoneme.phoneme),
        score: number(phoneme.score),
        expected: Boolean(phoneme.expected ?? true),
        heard: stringOrNull(phoneme.heard),
      }
    }),
    deviations: list(wire.deviations, (item) => {
      const deviation = record(item)
      return {
        taxonomy: string(deviation.taxonomy),
        word: string(deviation.word),
        expectedIpa: string(deviation.expected_ipa),
        heardIpa: string(deviation.heard_ipa),
        score: number(deviation.score),
        rule: string(deviation.rule),
      }
    }),
    indicative: true,
    affectsRating: false,
    countsInScoreboard: false,
    scoreboardNotePt: string(wire.scoreboard_note_pt),
    notePt: string(wire.note_pt),
  }
}

export async function fetchDrillsMenu(fetcher: Fetcher = apiFetch): Promise<DrillsMenu> {
  const wire = await requestJson(fetcher, EXT_DRILLS_PATH, { credentials: 'include' })
  return mapDrillsMenu(wire)
}

export async function fetchMinimalPairs(
  fetcher: Fetcher = apiFetch,
  limit?: number
): Promise<MinimalPairsPage> {
  const suffix = typeof limit === 'number' ? `?limit=${limit}` : ''
  const wire = await requestJson(fetcher, `${EXT_DRILLS_PATH}/minimal-pairs${suffix}`, {
    credentials: 'include',
  })
  return mapMinimalPairsPage(wire)
}

export async function fetchShadowingExcerpts(
  fetcher: Fetcher = apiFetch
): Promise<ShadowingExcerpts> {
  const wire = await requestJson(fetcher, `${EXT_DRILLS_PATH}/shadowing/excerpts`, {
    credentials: 'include',
  })
  return mapShadowingExcerpts(wire)
}

export interface ShadowingAudioInput {
  excerptId?: string
  text?: string
}

export async function prepareShadowingAudio(
  input: ShadowingAudioInput,
  fetcher: Fetcher = apiFetch
): Promise<ShadowingAudio> {
  const wire = await requestJson(
    fetcher,
    `${EXT_DRILLS_PATH}/shadowing/audio`,
    json({
      excerpt_id: input.excerptId ?? null,
      text: input.text ?? null,
    })
  )
  return mapShadowingAudio(wire)
}

export interface ShadowingEvaluateInput {
  audio: Blob
  takes: number
  excerptId?: string
  text?: string
}

export async function evaluateShadowing(
  input: ShadowingEvaluateInput,
  fetcher: Fetcher = apiFetch
): Promise<ShadowingEvaluation> {
  const form = new FormData()
  form.append('audio', input.audio, 'shadowing-take.wav')
  form.append('takes', String(input.takes))
  if (input.excerptId) form.append('excerpt_id', input.excerptId)
  if (input.text) form.append('text', input.text)
  const wire = await requestJson(fetcher, `${EXT_DRILLS_PATH}/shadowing/evaluate`, {
    method: 'POST',
    credentials: 'include',
    body: form,
  })
  return mapShadowingEvaluation(wire)
}

export async function evaluateProduction(
  pairId: string,
  audio: Blob,
  fetcher: Fetcher = apiFetch
): Promise<ProductionDrill> {
  const form = new FormData()
  form.append('audio', audio, 'pair-take.wav')
  const wire = await requestJson(
    fetcher,
    `${EXT_DRILLS_PATH}/minimal-pairs/${encodeURIComponent(pairId)}/production`,
    { method: 'POST', credentials: 'include', body: form }
  )
  return mapProduction(wire)
}
