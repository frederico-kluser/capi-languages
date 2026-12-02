import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  ByokGate,
  ProvidersApiError,
  type ProviderId,
  type ProvidersPorts,
} from '@/features/providers'
import {
  NOT_READY_SNAPSHOT,
  READY_SNAPSHOT,
  providerPorts,
  providerStatus,
  snapshot,
  validation,
} from './fixtures'

/**
 * First-run gate of the BYOK setup (plan §0.8, §5).
 *
 * The gate must block the app while either key is missing, release it when both
 * are validated, and degrade to a retry (never a crash) when the status request
 * fails.
 */

function renderGate(ports: ProvidersPorts) {
  render(
    <ByokGate ports={ports}>
      <div>App content</div>
    </ByokGate>
  )
}

describe('ByokGate', () => {
  it('blocks the app while the keys are missing and shows the setup', async () => {
    renderGate(providerPorts({ load: vi.fn(async () => NOT_READY_SNAPSHOT) }))

    expect(
      await screen.findByText('Ligue as suas chaves de IA')
    ).toBeInTheDocument()
    expect(screen.queryByText('App content')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Chave OpenAI')).toBeInTheDocument()
    expect(screen.getByLabelText('Chave OpenRouter')).toBeInTheDocument()
  })

  it('shows the checking state while the status request is pending', async () => {
    renderGate(
      providerPorts({ load: vi.fn(() => new Promise<never>(() => {})) })
    )

    expect(await screen.findByRole('status')).toHaveTextContent(
      /A verificar as chaves de IA/
    )
  })

  it('releases the app when both keys are already configured', async () => {
    renderGate(providerPorts({ load: vi.fn(async () => READY_SNAPSHOT) }))

    expect(await screen.findByText('App content')).toBeInTheDocument()
    expect(
      screen.queryByText('Ligue as suas chaves de IA')
    ).not.toBeInTheDocument()
  })

  it('shows the retry (not a crash) when the status request fails', async () => {
    const load = vi
      .fn<NonNullable<ProvidersPorts['load']>>()
      .mockRejectedValueOnce(new ProvidersApiError('HTTP 500', 500))
      .mockResolvedValueOnce(READY_SNAPSHOT)
    renderGate(providerPorts({ load }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/Não foi possível verificar as chaves/)
    expect(screen.queryByText('App content')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))

    expect(await screen.findByText('App content')).toBeInTheDocument()
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('releases the app once both keys are validated and saved', async () => {
    const store: Record<ProviderId, boolean> = {
      openai: false,
      openrouter: false,
    }
    const statusOf = (id: ProviderId) =>
      providerStatus(
        id,
        store[id]
          ? {
              configured: true,
              source: 'db',
              last4: '4432',
              validatedAt: '2026-11-20T10:00:00Z',
            }
          : {}
      )
    const load = vi.fn(async () =>
      snapshot(
        [statusOf('openai'), statusOf('openrouter')],
        store.openai && store.openrouter
      )
    )
    const validate = vi.fn(async (provider: ProviderId) => validation(provider))
    const save = vi.fn(async (provider: ProviderId) => {
      store[provider] = true
      return statusOf(provider)
    })

    renderGate(providerPorts({ load, validate, save }))
    await screen.findByText('Ligue as suas chaves de IA')

    fireEvent.change(screen.getByLabelText('Chave OpenAI'), {
      target: { value: 'sk-openai' },
    })
    fireEvent.click(
      screen.getAllByRole('button', { name: 'Validar e guardar' })[0]
    )
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith('openai', 'sk-openai')
    )

    // One key is not enough: the gate keeps the setup visible.
    expect(screen.getByText('Ligue as suas chaves de IA')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Chave OpenRouter'), {
      target: { value: 'sk-or-openrouter' },
    })
    fireEvent.click(
      screen.getAllByRole('button', { name: 'Validar e guardar' })[1]
    )

    expect(await screen.findByText('App content')).toBeInTheDocument()
    expect(validate).toHaveBeenCalledTimes(2)
    expect(save).toHaveBeenCalledTimes(2)
  })
})
