import { apiFetch } from '@/lib/api'
import {
  EPISODE_GENERATE_PATH,
  EPISODE_NOTES_PATH,
  EPISODE_TODAY_PATH,
  mapEpisodePayload,
  type EpisodeSavedNotes,
  type EpisodeSnapshot,
} from './contract'

/**
 * Data loading of the daily audio episode (ROADMAP §7 T7.4).
 *
 * One canonical route feeds the "Hoje" block. A `404`/`501` means the feature is
 * not mounted in this environment: the block says so instead of showing a fake
 * player, exactly like the v1 blocks of the screen. Any other failure becomes an
 * explicit error state (never a silent empty player).
 */

export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

export class EpisodeError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'EpisodeError'
    this.status = status
  }
}

export const UNAVAILABLE_REASON = 'ainda não disponível neste ambiente'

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

function unavailable(): EpisodeSnapshot {
  return mapEpisodePayload({
    status: 'unavailable',
    detail_pt: `${EPISODE_TODAY_PATH}: ${UNAVAILABLE_REASON}`,
  })
}

async function parsePayload(response: Response): Promise<EpisodeSnapshot> {
  if (response.status === 404 || response.status === 501) return unavailable()
  if (!response.ok)
    throw new EpisodeError(await readError(response), response.status)
  return mapEpisodePayload(await response.json())
}

/** Load the episode payload of today (or of `day`, when the screen asks for one). */
export async function loadEpisode(
  fetcher: Fetcher = apiFetch,
  day?: string
): Promise<EpisodeSnapshot> {
  const query = day ? `?day=${encodeURIComponent(day)}` : ''
  const response = await fetcher(`${EPISODE_TODAY_PATH}${query}`, {
    credentials: 'include',
  })
  return parsePayload(response)
}

/** Generate (or replay) today's episode on demand. */
export async function generateEpisode(
  fetcher: Fetcher = apiFetch,
  day?: string
): Promise<EpisodeSnapshot> {
  const response = await fetcher(EPISODE_GENERATE_PATH, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(day ? { day, force: true } : { force: true }),
  })
  return parsePayload(response)
}

/** Save the learner's "notas do dia" and return the stored field. */
export async function saveEpisodeNotes(
  text: string,
  fetcher: Fetcher = apiFetch,
  day?: string
): Promise<EpisodeSavedNotes | null> {
  const response = await fetcher(EPISODE_NOTES_PATH, {
    method: 'PUT',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(day ? { text, day } : { text }),
  })
  if (!response.ok)
    throw new EpisodeError(await readError(response), response.status)
  const payload = (await response.json()) as {
    notes?: { day?: string; text?: string; updated_at?: string | null } | null
  }
  if (!payload.notes || typeof payload.notes.text !== 'string') return null
  return {
    day: typeof payload.notes.day === 'string' ? payload.notes.day : '',
    text: payload.notes.text,
    updatedAt:
      typeof payload.notes.updated_at === 'string'
        ? payload.notes.updated_at
        : null,
  }
}
