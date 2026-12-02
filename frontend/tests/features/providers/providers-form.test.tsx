import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  ProvidersApiError,
  ProvidersForm,
  useProviders,
  type ProvidersPorts,
} from '@/features/providers'
import {
  NOT_READY_SNAPSHOT,
  READY_SNAPSHOT,
  providerPorts,
  validation,
} from './fixtures'

/**
 * Controller + form of the BYOK setup (plan §1, §5).
 *
 * The hook runs for real; only the request port is replaced. Covered here: the
 * masked display of `last4`/`source`/`validated_at`, validate-then-PUT ordering,
 * validation failure and network error, revoke confirmation and the guarantee that
 * the typed key never reaches `localStorage`.
 */

function Harness({ ports }: { ports: ProvidersPorts }) {
  const controller = useProviders(ports)
  return <ProvidersForm controller={controller} />
}

async function renderForm(ports: ProvidersPorts) {
  render(<Harness ports={ports} />)
  await screen.findByRole('heading', { name: 'OpenAI' })
  return ports
}

describe('ProvidersForm', () => {
  it('shows the stored key masked and the input as a new password field', async () => {
    await renderForm(providerPorts({ load: vi.fn(async () => READY_SNAPSHOT) }))

    expect(await screen.findByText('•••• 4432')).toBeInTheDocument()
    expect(screen.getByText('guardada no site')).toBeInTheDocument()
    expect(screen.getByText('20/11/2026')).toBeInTheDocument()

    const input = screen.getByLabelText('Chave OpenAI')
    expect(input).toHaveAttribute('type', 'password')
    expect(input).toHaveAttribute('autocomplete', 'new-password')
    expect(input).toHaveValue('')
    expect(screen.queryByText(/sk-secret/)).not.toBeInTheDocument()
  })

  it('validates first and only then persists, clearing the input', async () => {
    const ports = await renderForm(
      providerPorts({ load: vi.fn(async () => NOT_READY_SNAPSHOT) })
    )

    fireEvent.change(screen.getByLabelText('Chave OpenAI'), {
      target: { value: '  sk-openai-test  ' },
    })
    fireEvent.click(
      screen.getAllByRole('button', { name: 'Validar e guardar' })[0]
    )

    await waitFor(() =>
      expect(ports.save).toHaveBeenCalledWith('openai', 'sk-openai-test')
    )
    expect(ports.validate).toHaveBeenCalledWith('openai', 'sk-openai-test')
    const validateOrder = vi.mocked(ports.validate!).mock.invocationCallOrder[0]
    const saveOrder = vi.mocked(ports.save!).mock.invocationCallOrder[0]
    expect(validateOrder).toBeLessThan(saveOrder)

    expect(
      await screen.findByText('Chave validada e guardada.')
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Chave OpenAI')).toHaveValue('')
  })

  it('does not persist a key the provider refused', async () => {
    const ports = await renderForm(
      providerPorts({
        validate: vi.fn(async () => validation('openai', false, 'invalid')),
      })
    )

    fireEvent.change(screen.getByLabelText('Chave OpenAI'), {
      target: { value: 'sk-refused' },
    })
    fireEvent.click(
      screen.getAllByRole('button', { name: 'Validar e guardar' })[0]
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(/Chave inválida/)
    expect(ports.save).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Chave OpenAI')).toHaveValue('sk-refused')
  })

  it('explains a network failure of the validation', async () => {
    await renderForm(
      providerPorts({
        validate: vi.fn(async () => {
          throw new ProvidersApiError('network down', 0)
        }),
      })
    )

    fireEvent.change(screen.getByLabelText('Chave OpenAI'), {
      target: { value: 'sk-offline' },
    })
    fireEvent.click(
      screen.getAllByRole('button', { name: 'Validar e guardar' })[0]
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /Não foi possível contactar o servidor/
    )
  })

  it('explains the rate limit without exposing the provider body', async () => {
    await renderForm(
      providerPorts({
        validate: vi.fn(async () => {
          throw new ProvidersApiError('HTTP 429', 429)
        }),
      })
    )

    fireEvent.change(screen.getByLabelText('Chave OpenAI'), {
      target: { value: 'sk-limited' },
    })
    fireEvent.click(
      screen.getAllByRole('button', { name: 'Validar e guardar' })[0]
    )

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/Demasiados pedidos/)
    expect(alert).not.toHaveTextContent('HTTP 429')
  })

  it('revokes a stored key only after the confirmation', async () => {
    const load = vi.fn(async () => READY_SNAPSHOT)
    const revoke = vi.fn(async () => {})
    await renderForm(providerPorts({ load, revoke }))

    fireEvent.click(screen.getByRole('button', { name: 'Revogar chave' }))
    expect(revoke).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Confirmar revogação' }))

    await waitFor(() => expect(revoke).toHaveBeenCalledWith('openai'))
    expect(
      await screen.findByText(/Chave revogada\. A variável de ambiente/)
    ).toBeInTheDocument()
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('offers revoke only for a key stored on the site', async () => {
    await renderForm(providerPorts({ load: vi.fn(async () => READY_SNAPSHOT) }))
    // Only OpenAI is stored in the database; OpenRouter is inherited from the env.
    expect(
      screen.getAllByRole('button', { name: 'Revogar chave' })
    ).toHaveLength(1)
    expect(
      screen.getByText(/Esta chave vem da variável de ambiente/)
    ).toBeInTheDocument()
  })

  it('never writes the typed key to localStorage', async () => {
    await renderForm(
      providerPorts({ load: vi.fn(async () => NOT_READY_SNAPSHOT) })
    )

    fireEvent.change(screen.getByLabelText('Chave OpenAI'), {
      target: { value: 'sk-must-not-be-stored' },
    })
    expect(localStorage.length).toBe(0)

    fireEvent.click(
      screen.getAllByRole('button', { name: 'Validar e guardar' })[0]
    )
    await waitFor(() =>
      expect(screen.getByText('Chave validada e guardada.')).toBeInTheDocument()
    )

    expect(localStorage.length).toBe(0)
    expect(vi.mocked(localStorage.setItem)).not.toHaveBeenCalled()
  })

  it('keeps the submit disabled for an empty or whitespace key', async () => {
    await renderForm(
      providerPorts({ load: vi.fn(async () => NOT_READY_SNAPSHOT) })
    )

    const submit = screen.getAllByRole('button', {
      name: 'Validar e guardar',
    })[0]
    expect(submit).toBeDisabled()

    fireEvent.change(screen.getByLabelText('Chave OpenAI'), {
      target: { value: '   ' },
    })
    expect(submit).toBeDisabled()
  })
})
