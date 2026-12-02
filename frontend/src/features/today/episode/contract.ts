/**
 * Player view model of the daily audio episode (ROADMAP §7 T7.4).
 *
 * The wire payload is the one served by `GET /api/ext/episode/today`:
 *
 * * `status: ready` — script + signed URLs (`audio.url`, each segment's
 *   `audio_url`), the cards the dialogue wove, the notes it quoted, the chunk,
 *   the cost and the provenance session;
 * * `status: skipped` / `missing` — why there is no episode today (`detail_pt`),
 *   never an invented episode;
 * * `404`/`501` — the route is not mounted in this environment.
 *
 * The mapper is tolerant on purpose: every field is optional on the wire and the
 * screen shows only what the backend actually sent (same rule as the v1 screen).
 */

export interface EpisodeSegment {
  speaker: string
  text: string
  pauseAfterMs: number
  cards: string[]
  chunk: boolean
  audioUrl: string | null
}

export interface EpisodeNoteQuote {
  index: number
  quote: string
}

export interface EpisodeChunk {
  text: string
  functionPt: string
}

export interface EpisodeSavedNotes {
  day: string
  text: string
  updatedAt: string | null
}

export interface EpisodeSnapshot {
  status: 'ready' | 'skipped' | 'missing' | 'unavailable'
  day: string | null
  reason: string | null
  detail: string | null
  title: string | null
  source: string | null
  audioUrl: string | null
  audioBytes: number | null
  downloadUrl: string
  estimatedSeconds: number | null
  targetSeconds: number | null
  short: boolean
  segments: EpisodeSegment[]
  cardsTotal: number
  notes: EpisodeNoteQuote[]
  notesDay: string | null
  chunk: EpisodeChunk | null
  costUsd: number | null
  sessionId: string | null
  notesOfDay: EpisodeSavedNotes | null
}

/** Route of the "Hoje" payload (proposed canonical route of T7.4, §3.7). */
export const EPISODE_TODAY_PATH = '/api/ext/episode/today'

/** Route of the MP3 attached download. */
export const EPISODE_DOWNLOAD_PATH = '/api/ext/episode/today/download'

/** Route of the on-demand generation. */
export const EPISODE_GENERATE_PATH = '/api/ext/episode/generate'

/** Route of the "notas do dia" field. */
export const EPISODE_NOTES_PATH = '/api/ext/episode/notes'

/** Block label used when the route is not mounted (same wording as v1 blocks). */
export const EPISODE_BLOCK = 'Episódio de hoje'

export interface WireEpisodeSegment {
  speaker?: string
  text?: string
  pause_after_ms?: number
  cards?: string[]
  chunk?: boolean
  audio_url?: string
}

export interface WireEpisodePayload {
  status?: string
  day?: string
  reason?: string | null
  detail_pt?: string | null
  title?: string
  source?: string
  download_url?: string
  estimated_seconds?: number
  target_seconds?: number
  short?: boolean
  segments?: WireEpisodeSegment[]
  cards_total?: number
  notes?: { index?: number; quote?: string }[]
  notes_day?: string | null
  chunk?: { text?: string; function_pt?: string } | null
  cost?: { total_usd?: number }
  session_id?: string | null
  audio?: { url?: string; bytes?: number } | null
  notes_of_day?: {
    day?: string
    text?: string
    updated_at?: string | null
  } | null
}

const stringOrNull = (value: unknown): string | null =>
  typeof value === 'string' && value.length > 0 ? value : null

const numberOrNull = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null

function mapSegments(raw: WireEpisodePayload['segments']): EpisodeSegment[] {
  if (!Array.isArray(raw)) return []
  return raw.map((segment) => ({
    speaker: segment.speaker === 'B' ? 'B' : 'A',
    text: typeof segment.text === 'string' ? segment.text : '',
    pauseAfterMs: numberOrNull(segment.pause_after_ms) ?? 0,
    cards: Array.isArray(segment.cards)
      ? segment.cards.filter((card): card is string => typeof card === 'string')
      : [],
    chunk: segment.chunk === true,
    audioUrl: stringOrNull(segment.audio_url),
  }))
}

function mapNotes(raw: WireEpisodePayload['notes']): EpisodeNoteQuote[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((note) => typeof note?.quote === 'string')
    .map((note) => ({
      index: numberOrNull(note.index) ?? 0,
      quote: note.quote as string,
    }))
}

/** Map the wire payload onto the player view model (never throws). */
export function mapEpisodePayload(body: unknown): EpisodeSnapshot {
  const raw = (
    body && typeof body === 'object' ? body : {}
  ) as WireEpisodePayload
  const status =
    raw.status === 'ready' ||
    raw.status === 'skipped' ||
    raw.status === 'missing'
      ? raw.status
      : 'unavailable'
  return {
    status,
    day: stringOrNull(raw.day),
    reason: stringOrNull(raw.reason),
    detail: stringOrNull(raw.detail_pt),
    title: stringOrNull(raw.title),
    source: stringOrNull(raw.source),
    audioUrl: stringOrNull(raw.audio?.url),
    audioBytes: numberOrNull(raw.audio?.bytes),
    downloadUrl: stringOrNull(raw.download_url) ?? EPISODE_DOWNLOAD_PATH,
    estimatedSeconds: numberOrNull(raw.estimated_seconds),
    targetSeconds: numberOrNull(raw.target_seconds),
    short: raw.short === true,
    segments: mapSegments(raw.segments),
    cardsTotal: numberOrNull(raw.cards_total) ?? 0,
    notes: mapNotes(raw.notes),
    notesDay: stringOrNull(raw.notes_day),
    chunk:
      raw.chunk &&
      typeof raw.chunk.text === 'string' &&
      raw.chunk.text.length > 0
        ? {
            text: raw.chunk.text,
            functionPt:
              typeof raw.chunk.function_pt === 'string'
                ? raw.chunk.function_pt
                : '',
          }
        : null,
    costUsd: numberOrNull(raw.cost?.total_usd),
    sessionId: stringOrNull(raw.session_id),
    notesOfDay:
      raw.notes_of_day && typeof raw.notes_of_day.text === 'string'
        ? {
            day: stringOrNull(raw.notes_of_day.day) ?? '',
            text: raw.notes_of_day.text,
            updatedAt: stringOrNull(raw.notes_of_day.updated_at),
          }
        : null,
  }
}

/** Facts-only line of the audio block: never a fabricated duration or cost. */
export function episodeSummary(snapshot: EpisodeSnapshot): string | null {
  const parts: string[] = []
  if (snapshot.estimatedSeconds !== null && snapshot.estimatedSeconds > 0) {
    parts.push(`~${Math.round(snapshot.estimatedSeconds / 60)} min`)
  }
  if (snapshot.cardsTotal > 0) {
    parts.push(
      snapshot.cardsTotal === 1
        ? '1 card vencido'
        : `${snapshot.cardsTotal} cards vencidos`
    )
  }
  if (snapshot.notes.length > 0) {
    parts.push(
      snapshot.notes.length === 1
        ? '1 nota do dia'
        : `${snapshot.notes.length} notas`
    )
  }
  return parts.length > 0 ? parts.join(' · ') : null
}

/** Human label of a repetition pause. */
export function pauseLabel(pauseMs: number): string | null {
  if (pauseMs <= 0) return null
  const seconds = Math.round(pauseMs / 1000)
  return seconds >= 1 ? `pausa ${seconds} s para repetir` : 'pausa breve'
}
