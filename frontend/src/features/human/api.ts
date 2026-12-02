import { apiFetch } from '@/lib/api'
import {
  mapDossier,
  mapHumanSession,
  type DossierSnapshot,
  type ExportFormat,
  type HumanSession,
  type WireDossierResponse,
  type WireHumanSession,
} from './contract'

/**
 * Typed client of the human-tutor feature (ROADMAP §3.7, §7 T7.5).
 *
 * Three canonical routes:
 * * `POST /api/ext/dossier` — generate/reuse the period dossier;
 * * `GET  /api/ext/dossier/{period_key}/export?format=…` — download the artifact;
 * * `POST /api/ext/human-sessions` + `GET /api/ext/human-sessions/{id}` — create a
 *   human conversation and poll its ingestion.
 *
 * The backend derives every document from persisted evidence, so this layer never
 * fills a field: it validates the request locally, sends it and maps the answer.
 * Errors carry the backend `detail` (PT) and the HTTP status for the UI.
 */

export const EXT_DOSSIER_PATH = '/api/ext/dossier'
export const EXT_HUMAN_SESSIONS_PATH = '/api/ext/human-sessions'

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

export class HumanFeatureError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'HumanFeatureError'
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

// --------------------------------------------------------------------------- //
// Dossier
// --------------------------------------------------------------------------- //
export interface DossierGenerateOptions {
  period?: 'week' | 'month'
  /** Any day inside the wanted window (ISO `YYYY-MM-DD`); omitted = today. */
  referenceDate?: string | null
  refresh?: boolean
}

export async function generateDossier(
  fetcher: Fetcher = apiFetch,
  options: DossierGenerateOptions = {}
): Promise<DossierSnapshot> {
  const body: Record<string, unknown> = { period: options.period ?? 'week' }
  if (options.referenceDate) body.reference_date = options.referenceDate
  if (options.refresh) body.refresh = true
  const response = await fetcher(EXT_DOSSIER_PATH, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!response.ok)
    throw new HumanFeatureError(await readError(response), response.status)
  return mapDossier((await response.json()) as WireDossierResponse)
}

export async function loadDossier(
  fetcher: Fetcher = apiFetch,
  periodKey?: string
): Promise<DossierSnapshot> {
  if (!periodKey) return generateDossier(fetcher)
  const response = await fetcher(
    `${EXT_DOSSIER_PATH}/${encodeURIComponent(periodKey)}`,
    {
      credentials: 'include',
    }
  )
  if (!response.ok)
    throw new HumanFeatureError(await readError(response), response.status)
  return mapDossier((await response.json()) as WireDossierResponse)
}

export function dossierExportUrl(
  periodKey: string,
  format: ExportFormat
): string {
  return `${EXT_DOSSIER_PATH}/${encodeURIComponent(periodKey)}/export?format=${format}`
}

export interface DossierExport {
  content: Blob
  filename: string
  mediaType: string
}

/** Fetch one export with the authenticated client (a plain `<a>` cannot carry the JWT). */
export async function fetchDossierExport(
  fetcher: Fetcher = apiFetch,
  periodKey: string,
  format: ExportFormat
): Promise<DossierExport> {
  const response = await fetcher(dossierExportUrl(periodKey, format), {
    credentials: 'include',
  })
  if (!response.ok)
    throw new HumanFeatureError(await readError(response), response.status)
  const disposition = response.headers.get('content-disposition') ?? ''
  const match = /filename="?([^";]+)"?/i.exec(disposition)
  const extension = format === 'markdown' ? 'md' : format
  return {
    content: await response.blob(),
    filename: match?.[1] ?? `dossie-${periodKey}.${extension}`,
    mediaType:
      response.headers.get('content-type') ?? 'application/octet-stream',
  }
}

// --------------------------------------------------------------------------- //
// Human sessions
// --------------------------------------------------------------------------- //
export interface HumanNotesInput {
  blocked: string
  corrections?: string
  context?: string
}

export type HumanTranscriptSpeaker = 'learner' | 'other'

export interface HumanTranscriptTurnInput {
  speaker: HumanTranscriptSpeaker
  text: string
  start_ms?: number
  end_ms?: number
}

export interface HumanUploadInput {
  mode: 'form' | 'transcript' | 'audio'
  consent: boolean
  /** Tool/source label (italki, Toastmasters, Episoden, meeting). */
  source?: string
  context?: string
  /** Diarisation label of the learner's voice, when the learner knows it. */
  learnerSpeaker?: string
  notes?: HumanNotesInput
  turns?: HumanTranscriptTurnInput[]
  file?: File | Blob | null
  fileName?: string
}

function trimmed(value: string | undefined | null): string | undefined {
  const text = (value ?? '').trim()
  return text || undefined
}

/**
 * Validate the upload locally and build the multipart body of `POST /human-sessions`.
 *
 * Local validation mirrors the backend rules so the form can explain an empty
 * payload before spending a request; the backend remains authoritative.
 */
export function humanUploadFormData(input: HumanUploadInput): FormData {
  if (!input.consent) {
    throw new HumanFeatureError(
      'Confirme o consentimento de todos os participantes antes de enviar.',
      0
    )
  }
  const form = new FormData()
  form.append('mode', input.mode)
  form.append('consent', 'true')
  const source = trimmed(input.source)
  if (source) form.append('source', source)
  const context = trimmed(input.context)
  if (context) form.append('context', context)
  if (input.mode === 'form') {
    const blocked = trimmed(input.notes?.blocked)
    if (!blocked) {
      throw new HumanFeatureError('Escreva o que travou na conversa humana.', 0)
    }
    form.append(
      'notes',
      JSON.stringify({
        blocked,
        corrections: trimmed(input.notes?.corrections) ?? '',
        context: trimmed(input.notes?.context) ?? '',
      })
    )
  }
  if (input.mode === 'transcript') {
    const turns = (input.turns ?? []).filter((turn) => turn.text.trim())
    if (!turns.some((turn) => turn.speaker === 'learner')) {
      throw new HumanFeatureError(
        'Marque pelo menos uma fala sua como "learner".',
        0
      )
    }
    form.append('turns', JSON.stringify(turns))
  }
  if (input.mode === 'audio') {
    if (!input.file) {
      throw new HumanFeatureError('Escolha o arquivo da gravação (WAV).', 0)
    }
    form.append('file', input.file, input.fileName ?? 'conversa.wav')
    const speaker = trimmed(input.learnerSpeaker)
    if (speaker) form.append('learner_speaker', speaker)
  }
  return form
}

/** Local validation only (throws the same PT message the form shows). */
export function validateHumanUploadInput(input: HumanUploadInput): void {
  humanUploadFormData(input)
}

export async function createHumanSession(
  fetcher: Fetcher = apiFetch,
  input: HumanUploadInput
): Promise<HumanSession> {
  const form = humanUploadFormData(input)
  const response = await fetcher(EXT_HUMAN_SESSIONS_PATH, {
    method: 'POST',
    credentials: 'include',
    body: form,
  })
  if (!response.ok)
    throw new HumanFeatureError(await readError(response), response.status)
  return mapHumanSession((await response.json()) as WireHumanSession)
}

export async function loadHumanSession(
  fetcher: Fetcher = apiFetch,
  sessionId: string
): Promise<HumanSession> {
  const response = await fetcher(
    `${EXT_HUMAN_SESSIONS_PATH}/${encodeURIComponent(sessionId)}`,
    { credentials: 'include' }
  )
  if (!response.ok)
    throw new HumanFeatureError(await readError(response), response.status)
  return mapHumanSession((await response.json()) as WireHumanSession)
}

/** Browser download of an export; isolated so component tests never touch the DOM. */
export function saveBlob(exported: DossierExport): void {
  if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function')
    return
  const url = URL.createObjectURL(exported.content)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = exported.filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}
