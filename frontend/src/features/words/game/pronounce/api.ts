/**
 * Typed client of `POST /api/ext/word-game/pronounce` (ROADMAP §3.7, T6.5).
 *
 * Framework-free and injectable like the rest of `features/words/api.ts`: the
 * step receives the function as a port, so a component test never touches the
 * network. The sheet is multipart because the attempt is a WAV; the wire is
 * snake_case and is mapped here, never in the components.
 */

import { apiFetch } from '@/lib/api'
import { EXT_WORD_GAME_PATH, WordGameError, type Fetcher } from '../../api'
import type {
  PronounceActivity,
  PronounceHint,
  PronounceInput,
  PronouncePort,
  PronounceResult,
  PronounceVerdict,
} from './types'

const ACTIVITY_TYPES = new Set(['minimal_pairs', 'shadowing'])

function stringOrNull(value: unknown): string | null {
  return typeof value === 'string' && value ? value : null
}

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object'
    ? (value as Record<string, unknown>)
    : {}
}

export function mapPronounceHint(wire: unknown): PronounceHint {
  const item = asRecord(wire)
  return {
    taxonomy: String(item.taxonomy ?? ''),
    labelPt: String(item.label_pt ?? ''),
    tipPt: String(item.tip_pt ?? ''),
    expectedIpa: String(item.expected_ipa ?? ''),
    heardIpa: String(item.heard_ipa ?? ''),
    rule: String(item.rule ?? ''),
    activities: Array.isArray(item.activities)
      ? item.activities.map(String)
      : [],
  }
}

export function mapPronounceActivity(wire: unknown): PronounceActivity | null {
  if (!wire) return null
  const item = asRecord(wire)
  const type = String(item.type ?? '')
  if (!ACTIVITY_TYPES.has(type)) return null
  return {
    activityId: String(item.activity_id ?? ''),
    type,
    title: String(item.title ?? ''),
    strand: String(item.strand ?? ''),
    whyPt: String(item.why_pt ?? ''),
  }
}

export function mapPronounce(wire: Record<string, unknown>): PronounceResult {
  const verdict = String(wire.verdict ?? 'unmeasured') as PronounceVerdict
  return {
    answerId: Number(wire.answer_id ?? 0),
    sessionId: String(wire.session_id ?? ''),
    wordId: String(wire.word_id ?? ''),
    term: String(wire.term ?? ''),
    expectedIpa: stringOrNull(wire.expected_ipa),
    heardIpa: stringOrNull(wire.heard_ipa),
    accuracyScore: numberOrNull(wire.accuracy_score),
    isCorrect: Boolean(wire.is_correct),
    verdict,
    indicative: Boolean(wire.indicative),
    affectsRating: Boolean(wire.affects_rating),
    engine: String(wire.engine ?? ''),
    hints: Array.isArray(wire.hints)
      ? wire.hints.map(mapPronounceHint)
      : [],
    rtMs: numberOrNull(wire.rt_ms),
    pronouncedAt: String(wire.pronounced_at ?? ''),
    latencyMs: Number(wire.latency_ms ?? 0),
    requests: Number(wire.requests ?? 0),
    alreadyAnswered: Boolean(wire.already_answered),
    ratingNote: String(wire.rating_note ?? ''),
    practiceActivity: mapPronounceActivity(wire.practice_activity),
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

/** Send one spoken word; resolves with the indicative result. */
export async function pronounceWord(
  input: PronounceInput,
  fetcher: Fetcher = apiFetch
): Promise<PronounceResult> {
  const body = new FormData()
  body.set('audio', input.audio, 'word.wav')
  body.set('session_id', input.sessionId)
  body.set('word_id', input.wordId)
  if (input.rtMs !== null && input.rtMs !== undefined) {
    body.set('rt_ms', String(input.rtMs))
  }
  const response = await fetcher(`${EXT_WORD_GAME_PATH}/pronounce`, {
    method: 'POST',
    credentials: 'include',
    body,
  })
  if (!response.ok) {
    throw new WordGameError(await readError(response), response.status)
  }
  return mapPronounce((await response.json()) as Record<string, unknown>)
}

/** The default port wired to the app's authorized fetch. */
export const submitPronounce: PronouncePort = (input) => pronounceWord(input)
