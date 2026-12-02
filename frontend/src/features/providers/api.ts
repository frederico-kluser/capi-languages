import { apiFetch } from '@/lib/api'
import {
  isProviderValidation,
  isProvidersSnapshot,
  mapProviderStatus,
  mapProviderValidation,
  mapProvidersSnapshot,
  type ProviderId,
  type ProviderStatus,
  type ProvidersSnapshot,
  type ProviderValidation,
} from './types'

/**
 * Typed client of `/api/ext/providers` (plan §1).
 *
 * * `GET /api/ext/providers` — instance status (never the key, only `last4`);
 * * `POST /api/ext/providers/{provider}/validate` — online validation;
 * * `PUT /api/ext/providers/{provider}` — validate and persist;
 * * `DELETE /api/ext/providers/{provider}` — drop the stored key (env applies again).
 *
 * The UI always validates first and only then calls the `PUT`, so a bad key never
 * replaces a working one.
 */

export const EXT_PROVIDERS_PATH = '/api/ext/providers'

export function providerKeyPath(provider: ProviderId): string {
  return `${EXT_PROVIDERS_PATH}/${provider}`
}

export function providerValidatePath(provider: ProviderId): string {
  return `${providerKeyPath(provider)}/validate`
}

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

export class ProvidersApiError extends Error {
  readonly status: number
  /** Backend error code (`invalid`, `management_key`, `unreachable`, …) when present. */
  readonly code: string | null

  constructor(message: string, status = 0, code: string | null = null) {
    super(message)
    this.name = 'ProvidersApiError'
    this.status = status
    this.code = code
  }
}

async function failure(response: Response): Promise<ProvidersApiError> {
  let payload: unknown = null
  try {
    payload = await response.json()
  } catch {
    // Body is not JSON: fall through to the status.
  }
  const record =
    typeof payload === 'object' && payload !== null
      ? (payload as Record<string, unknown>)
      : {}
  const code = typeof record.code === 'string' ? record.code : null
  return new ProvidersApiError(`HTTP ${response.status}`, response.status, code)
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json()
  } catch {
    throw new ProvidersApiError(
      'Resposta inválida do servidor.',
      response.status
    )
  }
}

function jsonRequest(init: RequestInit): RequestInit {
  return {
    ...init,
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
  }
}

export async function loadProviders(
  fetcher: Fetcher = apiFetch
): Promise<ProvidersSnapshot> {
  const response = await fetcher(EXT_PROVIDERS_PATH, { credentials: 'include' })
  if (!response.ok) throw await failure(response)
  const payload = await readJson(response)
  if (!isProvidersSnapshot(payload)) {
    throw new ProvidersApiError(
      'Resposta inválida do servidor.',
      response.status
    )
  }
  return mapProvidersSnapshot(payload)
}

export async function validateProviderKey(
  provider: ProviderId,
  apiKey: string,
  fetcher: Fetcher = apiFetch
): Promise<ProviderValidation> {
  const response = await fetcher(
    providerValidatePath(provider),
    jsonRequest({
      method: 'POST',
      body: JSON.stringify({ api_key: apiKey }),
    })
  )
  if (!response.ok) throw await failure(response)
  const payload = await readJson(response)
  if (!isProviderValidation(payload)) {
    throw new ProvidersApiError(
      'Resposta inválida do servidor.',
      response.status
    )
  }
  return mapProviderValidation(payload)
}

export async function saveProviderKey(
  provider: ProviderId,
  apiKey: string,
  fetcher: Fetcher = apiFetch
): Promise<ProviderStatus> {
  const response = await fetcher(
    providerKeyPath(provider),
    jsonRequest({
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey }),
    })
  )
  if (!response.ok) throw await failure(response)
  const status = mapProviderStatus(await readJson(response))
  if (!status) {
    throw new ProvidersApiError(
      'Resposta inválida do servidor.',
      response.status
    )
  }
  return status
}

export async function revokeProviderKey(
  provider: ProviderId,
  fetcher: Fetcher = apiFetch
): Promise<void> {
  const response = await fetcher(providerKeyPath(provider), {
    method: 'DELETE',
    credentials: 'include',
  })
  if (!response.ok) throw await failure(response)
}
