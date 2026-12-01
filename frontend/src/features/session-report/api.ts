import { apiFetch } from '@/lib/api'
import {
  mapCardUpdate,
  mapSessionReport,
  type CardPatchBody,
  type CardUpdate,
  type SessionReport,
  type WireReportCard,
  type WireSessionReport,
} from './contract'

/**
 * HTTP client of the session report (ROADMAP §3.7, §7 T4.4).
 *
 * * `GET /api/ext/sessions/{id}/insights` — the report: the canonical
 *   `SessionInsights` document plus the signed audio URL of each cited turn and the
 *   ids of the persisted cards/activities;
 * * `PATCH /api/ext/cards/{id}` — accept (`active`), edit (fields only) or discard
 *   (`archived`) a proposed card before it enters FSRS;
 * * `POST /api/ext/words` — "Adicionar ao banco" of a `suggested_word` (T3.6).
 *
 * The fetcher is injectable, exactly like `features/session/livekit.ts`: the
 * component tests drive the whole flow with mocked responses and no network.
 */

export const EXT_SESSIONS_PATH = '/api/ext/sessions'
export const EXT_CARDS_PATH = '/api/ext/cards'
export const EXT_WORDS_PATH = '/api/ext/words'

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

/** Any failure of the report endpoints, with the HTTP status when there is one. */
export class SessionReportError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'SessionReportError'
    this.status = status
  }
}

/** `409`: the session exists but the synthesizer has not written the report yet. */
export class ReportNotReadyError extends SessionReportError {
  constructor(message: string, status = 409) {
    super(message, status)
    this.name = 'ReportNotReadyError'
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

function jsonInit(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  }
}

/** Load the report of one session (`GET /sessions/{id}/insights`). */
export async function loadSessionReport(
  sessionId: string,
  fetcher: Fetcher = apiFetch
): Promise<SessionReport> {
  const response = await fetcher(`${EXT_SESSIONS_PATH}/${sessionId}/insights`, {
    credentials: 'include',
  })
  if (response.status === 409) {
    throw new ReportNotReadyError(await readError(response))
  }
  if (!response.ok) {
    throw new SessionReportError(await readError(response), response.status)
  }
  return mapSessionReport((await response.json()) as WireSessionReport)
}

/** Accept, edit or discard one proposed card (`PATCH /cards/{id}`). */
export async function patchCard(
  cardId: string,
  body: CardPatchBody,
  fetcher: Fetcher = apiFetch
): Promise<CardUpdate> {
  const response = await fetcher(`${EXT_CARDS_PATH}/${cardId}`, jsonInit('PATCH', body))
  if (!response.ok) {
    throw new SessionReportError(await readError(response), response.status)
  }
  return mapCardUpdate((await response.json()) as WireReportCard)
}

/** Register one `suggested_word` in the bank (`POST /words`, T3.6). */
export async function addSuggestedWord(
  term: string,
  sessionId: string,
  fetcher: Fetcher = apiFetch
): Promise<{ created: boolean; term: string }> {
  const response = await fetcher(
    EXT_WORDS_PATH,
    jsonInit('POST', { term, source: 'insight', source_ref: sessionId })
  )
  if (!response.ok) {
    throw new SessionReportError(await readError(response), response.status)
  }
  const payload = (await response.json()) as {
    created?: boolean
    word?: { term?: string }
  }
  return { created: payload.created !== false, term: payload.word?.term ?? term }
}
