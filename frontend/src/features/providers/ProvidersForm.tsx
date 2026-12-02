'use client'

import { useState, type FormEvent } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  KeyRound,
  Loader2,
  Trash2,
} from 'lucide-react'
import {
  findProviderStatus,
  formatValidatedAt,
  PROVIDER_IDS,
  PROVIDER_KEY_HINT,
  PROVIDER_KEY_URL,
  PROVIDER_LABEL,
  sourceLabel,
  type ProviderId,
  type ProviderStatus,
} from './types'
import type {
  ProviderAction,
  ProviderMessage,
  ProvidersController,
} from './useProviders'

/**
 * Two-card BYOK setup (plan §5).
 *
 * One card per provider with a masked input (`type="password"`,
 * `autoComplete="new-password"`), explicit "Validar e guardar",
 * replace/revoke actions and the encrypted-at-rest note. The status shows only
 * `last4`/`validated_at`/`source` — the browser never sees the stored key again.
 * Copy is literal PT/EN (the catalogs are not edited for this feature).
 */

export interface ProvidersFormProps {
  controller: ProvidersController
  /** Shorten the security note when the surrounding screen already explains it. */
  compact?: boolean
}

export function ProvidersForm({
  controller,
  compact = false,
}: ProvidersFormProps) {
  const { state } = controller
  return (
    <div className="space-y-4">
      <div className="grid gap-3 lg:grid-cols-2">
        {PROVIDER_IDS.map((provider) => (
          <ProviderCard
            key={provider}
            provider={provider}
            status={findProviderStatus(state.snapshot, provider)}
            action={state.actions[provider]}
            message={state.messages[provider]}
            controller={controller}
          />
        ))}
      </div>
      {!compact && (
        <p className="text-fl-hint text-fl-muted-3 font-mono leading-relaxed">
          As chaves são cifradas em repouso no servidor e nunca são devolvidas
          ao browser. Só os últimos 4 caracteres ficam visíveis. Para substituir
          uma chave, escreva a nova e valide de novo — a anterior só é trocada
          depois de a nova ser aceite.
        </p>
      )}
    </div>
  )
}

function ProviderCard({
  provider,
  status,
  action,
  message,
  controller,
}: {
  provider: ProviderId
  status: ProviderStatus
  action: ProviderAction
  message: ProviderMessage | null
  controller: ProvidersController
}) {
  const [draft, setDraft] = useState('')
  const [confirmRevoke, setConfirmRevoke] = useState(false)
  const busy = action !== null
  const label = PROVIDER_LABEL[provider]
  const storedInDb = status.configured && status.source === 'db'

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const stored = await controller.save(provider, draft)
    if (stored) {
      setDraft('')
      setConfirmRevoke(false)
    }
  }

  return (
    <section
      aria-label={`Provedor ${label}`}
      className="border-fl-border bg-fl-surface border p-4 sm:p-5"
    >
      <header className="border-fl-border mb-3 flex flex-wrap items-center gap-2 border-b pb-3">
        <KeyRound aria-hidden="true" className="text-fl-muted-2 size-4" />
        <h3 className="text-fl-fg font-mono text-sm font-semibold tracking-widest uppercase">
          {label}
        </h3>
        <span
          className={`ml-auto font-mono text-xs tracking-widest uppercase ${
            status.configured ? 'text-fl-success' : 'text-fl-muted-2'
          }`}
        >
          {status.configured ? 'Ligada' : 'Por configurar'}
        </span>
      </header>

      <dl className="mb-3 space-y-1">
        <div className="flex items-center justify-between gap-3">
          <dt className="text-fl-label text-fl-muted-3 font-mono tracking-widest uppercase">
            Chave
          </dt>
          <dd className="text-fl-muted-1 font-mono text-xs">
            {status.configured && status.last4
              ? `•••• ${status.last4}`
              : 'não configurada'}
          </dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-fl-label text-fl-muted-3 font-mono tracking-widest uppercase">
            Origem
          </dt>
          <dd className="text-fl-muted-2 font-mono text-xs">
            {sourceLabel(status)}
          </dd>
        </div>
        {status.validatedAt && (
          <div className="flex items-center justify-between gap-3">
            <dt className="text-fl-label text-fl-muted-3 font-mono tracking-widest uppercase">
              Validada
            </dt>
            <dd className="text-fl-muted-2 font-mono text-xs">
              {formatValidatedAt(status.validatedAt)}
            </dd>
          </div>
        )}
      </dl>

      {status.source === 'env' && status.configured && (
        <p className="text-fl-hint text-fl-muted-3 mb-3 font-mono leading-relaxed">
          Esta chave vem da variável de ambiente. Guarde uma chave aqui para a
          substituir.
        </p>
      )}
      {status.error && (
        <p role="alert" className="text-fl-error-fg mb-3 font-mono text-xs">
          {status.error}
        </p>
      )}

      <form
        onSubmit={(event) => void handleSubmit(event)}
        className="space-y-2"
      >
        <label
          htmlFor={`provider-key-${provider}`}
          className="text-fl-muted-2 block font-mono text-xs tracking-widest uppercase"
        >
          Chave {label}
        </label>
        <input
          id={`provider-key-${provider}`}
          type="password"
          autoComplete="new-password"
          spellCheck={false}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder={PROVIDER_KEY_HINT[provider]}
          disabled={busy}
          className="border-fl-border bg-fl-bg text-fl-fg placeholder:text-fl-muted-4 focus:border-fl-border-2 w-full border px-3 py-2 font-mono text-sm outline-none disabled:opacity-60"
        />
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="submit"
            disabled={busy || !draft.trim()}
            aria-busy={action === 'validating' || action === 'saving'}
            className="bg-fl-fg text-fl-bg hover:bg-fl-fg-bright flex min-w-36 items-center justify-center gap-2 px-4 py-2 font-mono text-xs font-bold tracking-widest uppercase transition-colors disabled:cursor-not-allowed disabled:opacity-50"
          >
            {action === 'validating' || action === 'saving' ? (
              <Loader2
                aria-hidden="true"
                className="size-3.5 motion-safe:animate-spin"
              />
            ) : null}
            {action === 'validating'
              ? 'A validar…'
              : action === 'saving'
                ? 'A guardar…'
                : 'Validar e guardar'}
          </button>
          {storedInDb && !confirmRevoke && (
            <button
              type="button"
              onClick={() => setConfirmRevoke(true)}
              disabled={busy}
              className="border-fl-border text-fl-muted-2 hover:text-fl-error hover:border-fl-error/40 flex items-center gap-1.5 border px-3 py-2 font-mono text-xs tracking-widest uppercase transition-colors disabled:opacity-50"
            >
              {action === 'revoking' ? (
                <Loader2
                  aria-hidden="true"
                  className="size-3.5 motion-safe:animate-spin"
                />
              ) : (
                <Trash2 aria-hidden="true" className="size-3.5" />
              )}
              {action === 'revoking' ? 'A revogar…' : 'Revogar chave'}
            </button>
          )}
        </div>
      </form>

      {confirmRevoke && (
        <div
          role="group"
          aria-label={`Confirmar revogação da chave ${label}`}
          className="border-fl-error/40 mt-3 border p-3"
        >
          <p className="text-fl-muted-1 mb-2 font-mono text-xs leading-relaxed">
            Revogar a chave guardada? Se existir uma variável de ambiente, o app
            volta a usá-la; sem chave, as funções de IA ficam indisponíveis.
          </p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => {
                setConfirmRevoke(false)
                void controller.revoke(provider)
              }}
              disabled={busy}
              className="bg-fl-error text-fl-fg-bright hover:bg-fl-error-hover px-3 py-2 font-mono text-xs font-bold tracking-widest uppercase transition-colors disabled:opacity-50"
            >
              Confirmar revogação
            </button>
            <button
              type="button"
              onClick={() => setConfirmRevoke(false)}
              disabled={busy}
              className="border-fl-border text-fl-muted-2 hover:text-fl-fg border px-3 py-2 font-mono text-xs tracking-widest uppercase transition-colors disabled:opacity-50"
            >
              Cancelar
            </button>
          </div>
        </div>
      )}

      <div aria-live="polite" className="mt-3 min-h-4">
        {message && <ProviderMessageLine message={message} />}
      </div>

      <a
        href={PROVIDER_KEY_URL[provider]}
        target="_blank"
        rel="noreferrer noopener"
        className="text-fl-muted-2 hover:text-fl-fg mt-1 inline-flex items-center gap-1 font-mono text-xs underline-offset-4 hover:underline"
      >
        Criar chave na {label}
        <ExternalLink aria-hidden="true" className="size-3" />
      </a>
    </section>
  )
}

function ProviderMessageLine({ message }: { message: ProviderMessage }) {
  if (message.kind === 'success') {
    return (
      <p
        role="status"
        className="text-fl-success flex items-start gap-1.5 font-mono text-xs leading-relaxed"
      >
        <CheckCircle2 aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
        {message.text}
      </p>
    )
  }
  return (
    <p
      role="alert"
      className="text-fl-error-fg flex items-start gap-1.5 font-mono text-xs leading-relaxed"
    >
      <AlertTriangle aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
      {message.text}
    </p>
  )
}
