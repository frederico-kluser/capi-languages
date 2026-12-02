import { describe, expect, it, vi } from 'vitest'
import {
  EXT_PROVIDERS_PATH,
  ProvidersApiError,
  loadProviders,
  mapProviderValidation,
  mapProvidersSnapshot,
  providerKeyPath,
  providerValidatePath,
  revokeProviderKey,
  saveProviderKey,
  validateProviderKey,
  type Fetcher,
} from '@/features/providers'
import { jsonResponse, providerStatusWire, snapshotWire } from './fixtures'

/**
 * Request shapes and wire mapping of the BYOK typed client (plan §1).
 *
 * Every test replaces the fetcher, so no HTTP request leaves the process. The
 * mapped objects are rebuilt from an allow-list: a provider key accidentally
 * included in a payload must never reach the component state.
 */

describe('BYOK typed client', () => {
  it('loads the instance status through GET /api/ext/providers', async () => {
    const fetcher = vi.fn<Fetcher>(async () =>
      jsonResponse(
        snapshotWire(
          [
            providerStatusWire({
              configured: true,
              source: 'db',
              last4: '4432',
              validated_at: '2026-11-20T10:00:00Z',
            }),
            providerStatusWire({
              id: 'openrouter',
              label: 'OpenRouter',
              configured: true,
              source: 'env',
              last4: '9abc',
            }),
          ],
          true
        )
      )
    )

    const status = await loadProviders(fetcher)

    expect(fetcher).toHaveBeenCalledWith(EXT_PROVIDERS_PATH, {
      credentials: 'include',
    })
    expect(status.ready).toBe(true)
    expect(status.providers).toHaveLength(2)
    expect(status.providers[0]).toMatchObject({
      id: 'openai',
      configured: true,
      source: 'db',
      last4: '4432',
      validatedAt: '2026-11-20T10:00:00Z',
    })
    expect(status.providers[0].validatedAt).toBe('2026-11-20T10:00:00Z')
    expect(status.providers[1].source).toBe('env')
  })

  it('validates with POST …/validate and the api_key body', async () => {
    const fetcher = vi.fn<Fetcher>(async () =>
      jsonResponse({
        provider: 'openai',
        ok: true,
        code: 'ok',
        message: 'Chave válida.',
        last4: '4432',
      })
    )

    const result = await validateProviderKey(
      'openai',
      'sk-openai-test',
      fetcher
    )

    expect(fetcher).toHaveBeenCalledWith(
      providerValidatePath('openai'),
      expect.objectContaining({
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ api_key: 'sk-openai-test' }),
      })
    )
    expect(fetcher.mock.calls[0][0]).toBe('/api/ext/providers/openai/validate')
    expect(result).toMatchObject({ provider: 'openai', ok: true, code: 'ok' })
  })

  it('persists with PUT … and drops any leaked secret from the response', async () => {
    const fetcher = vi.fn<Fetcher>(async () =>
      jsonResponse(
        providerStatusWire({
          configured: true,
          source: 'db',
          last4: '4432',
          api_key: 'sk-must-not-leak',
        })
      )
    )

    const status = await saveProviderKey('openrouter', 'sk-or-test', fetcher)

    expect(fetcher).toHaveBeenCalledWith(
      '/api/ext/providers/openrouter',
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({ api_key: 'sk-or-test' }),
      })
    )
    expect(status.last4).toBe('4432')
    expect(status).not.toHaveProperty('api_key')
    expect(JSON.stringify(status)).not.toContain('sk-must-not-leak')
  })

  it('revokes with DELETE … and resolves on 204', async () => {
    const fetcher = vi.fn<Fetcher>(
      async () => new Response(null, { status: 204 })
    )

    await revokeProviderKey('openai', fetcher)

    expect(fetcher).toHaveBeenCalledWith(providerKeyPath('openai'), {
      method: 'DELETE',
      credentials: 'include',
    })
    expect(providerKeyPath('openai')).toBe('/api/ext/providers/openai')
  })

  it('maps the backend error codes of a rejected PUT', async () => {
    const invalid = vi.fn<Fetcher>(async () =>
      jsonResponse({ code: 'invalid', detail: 'nao pode ser ecoada' }, 422)
    )
    await expect(
      saveProviderKey('openai', 'sk-bad', invalid)
    ).rejects.toMatchObject({ status: 422, code: 'invalid' })

    const unreachable = vi.fn<Fetcher>(async () =>
      jsonResponse({ code: 'unreachable' }, 503)
    )
    await expect(
      saveProviderKey('openrouter', 'sk-or', unreachable)
    ).rejects.toMatchObject({ status: 503, code: 'unreachable' })

    const limited = vi.fn<Fetcher>(async () => jsonResponse({}, 429))
    const error = await validateProviderKey('openai', 'sk-x', limited).catch(
      (caught: unknown) => caught
    )
    expect(error).toBeInstanceOf(ProvidersApiError)
    expect(error).toMatchObject({ status: 429, code: null })
  })

  it('treats a malformed 200 as a retryable error', async () => {
    const fetcher = vi.fn<Fetcher>(async () => jsonResponse({ nope: true }))
    await expect(loadProviders(fetcher)).rejects.toBeInstanceOf(
      ProvidersApiError
    )
  })
})

describe('wire mappers', () => {
  it('drops unknown providers and unknown validation codes', () => {
    const mapped = mapProvidersSnapshot({
      ready: false,
      providers: [
        providerStatusWire(),
        providerStatusWire({ id: 'azure', label: 'Azure' }),
      ],
    })
    expect(mapped.providers.map((provider) => provider.id)).toEqual(['openai'])
    expect(
      mapProviderValidation({ provider: 'openai', ok: false, code: 'wat' }).code
    ).toBe('unknown')
  })

  it('never copies a key present in the payload', () => {
    const mapped = mapProvidersSnapshot({
      ready: true,
      providers: [
        providerStatusWire({ api_key: 'sk-secret', secret: 'sk-secret' }),
      ],
    })
    const status = mapped.providers[0]
    expect(Object.keys(status).sort()).toEqual([
      'configured',
      'error',
      'id',
      'label',
      'last4',
      'source',
      'validatedAt',
    ])
    expect(JSON.stringify(mapped)).not.toContain('sk-secret')
  })
})
