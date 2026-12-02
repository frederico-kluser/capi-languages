import { vi } from 'vitest'
import type {
  ProviderId,
  ProviderStatus,
  ProvidersSnapshot,
  ProviderValidation,
} from '@/features/providers'
import type { ProvidersPorts } from '@/features/providers'

/** Shared fixtures of the BYOK provider tests (plan §1 wire shapes). */

export function providerStatus(
  id: ProviderId,
  overrides: Partial<ProviderStatus> = {}
): ProviderStatus {
  return {
    id,
    label: id === 'openai' ? 'OpenAI' : 'OpenRouter',
    configured: false,
    source: null,
    last4: null,
    validatedAt: null,
    error: null,
    ...overrides,
  }
}

export function snapshot(
  providers: ProviderStatus[],
  ready: boolean
): ProvidersSnapshot {
  return { ready, providers }
}

export const STORED_OPENAI = providerStatus('openai', {
  configured: true,
  source: 'db',
  last4: '4432',
  validatedAt: '2026-11-20T10:00:00Z',
})

export const ENV_OPENROUTER = providerStatus('openrouter', {
  configured: true,
  source: 'env',
  last4: '9abc',
})

export const READY_SNAPSHOT = snapshot([STORED_OPENAI, ENV_OPENROUTER], true)

export const NOT_READY_SNAPSHOT = snapshot(
  [providerStatus('openai'), providerStatus('openrouter')],
  false
)

export function validation(
  provider: ProviderId,
  ok = true,
  code: ProviderValidation['code'] = ok ? 'ok' : 'invalid'
): ProviderValidation {
  return { provider, ok, code, message: '', last4: '4432' }
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

export function providerStatusWire(
  overrides: Record<string, unknown> = {}
): Record<string, unknown> {
  return {
    id: 'openai',
    label: 'OpenAI',
    configured: false,
    source: null,
    last4: null,
    validated_at: null,
    error: null,
    ...overrides,
  }
}

export function snapshotWire(
  providers: Record<string, unknown>[],
  ready: boolean
): Record<string, unknown> {
  return { ready, providers }
}

/** Port factory: every request is replaced by a spy; tests override what matters. */
export function providerPorts(
  overrides: Partial<ProvidersPorts> = {}
): ProvidersPorts {
  return {
    load: vi.fn(async () => NOT_READY_SNAPSHOT),
    validate: vi.fn(async (provider: ProviderId) => validation(provider)),
    save: vi.fn(async (provider: ProviderId) =>
      providerStatus(provider, {
        configured: true,
        source: 'db',
        last4: '4432',
      })
    ),
    revoke: vi.fn(async () => {}),
    ...overrides,
  }
}
