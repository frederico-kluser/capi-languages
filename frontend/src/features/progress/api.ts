import { apiFetch } from '@/lib/api'
import { mapProgress, type ProgressView, type WireProgress } from './contract'

/**
 * Typed client of the evolution panel (ROADMAP §7 T8.2, §3.7 `GET /progress`).
 *
 * Two canonical routes: the panel payload and the CSV export of the weekly
 * `ep.cefr_snapshots` series (T7.2's serializer, exposed by the panel instead of
 * duplicated here). A `404`/`501` means the extension is not mounted in this
 * environment and becomes an explicit error state, never a fabricated panel.
 */

export const EXT_PROGRESS_PATH = '/api/ext/progress'
export const EXT_PROGRESS_CSV_PATH = '/api/ext/progress/cefr.csv'

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

export class ProgressApiError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'ProgressApiError'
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

/** Load the panel of the caller (`weeks` defaults to the backend window). */
export async function loadProgress(
  weeks?: number,
  fetcher: Fetcher = apiFetch
): Promise<ProgressView> {
  const query = weeks === undefined ? '' : `?weeks=${String(weeks)}`
  const response = await fetcher(`${EXT_PROGRESS_PATH}${query}`, { credentials: 'include' })
  if (response.status === 404 || response.status === 501) {
    throw new ProgressApiError('painel de evolução ainda não disponível neste ambiente', response.status)
  }
  if (!response.ok) {
    throw new ProgressApiError(await readError(response), response.status)
  }
  const body = (await response.json()) as WireProgress
  return mapProgress(body)
}

/** Where the CSV download is served (a plain link opens the authenticated route). */
export function csvHref(): string {
  return EXT_PROGRESS_CSV_PATH
}

/** Download the CSV series as text (the caller turns it into a file). */
export async function downloadCsv(fetcher: Fetcher = apiFetch): Promise<string> {
  const response = await fetcher(EXT_PROGRESS_CSV_PATH, { credentials: 'include' })
  if (!response.ok) {
    throw new ProgressApiError(await readError(response), response.status)
  }
  return response.text()
}
