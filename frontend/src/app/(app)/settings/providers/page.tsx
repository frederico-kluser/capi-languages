'use client'

import Link from 'next/link'
import { KeyRound, Loader2 } from 'lucide-react'
import { ProvidersForm, useProviders } from '@/features/providers'

/**
 * BYOK key management (plan §5).
 *
 * Reuses the same controller/form as the first-run gate. It is linkable from
 * Settings and stays reachable while the keys are missing (the gate bypasses this
 * path), so a revoked key can always be replaced. Copy is literal PT/EN.
 */

export default function SettingsProvidersPage() {
  const controller = useProviders()
  const { state } = controller
  const ready = state.snapshot?.ready === true
  const pending = state.status === 'idle' || state.status === 'loading'

  return (
    <div className="mx-auto max-w-4xl p-6">
      <nav
        aria-label="Configurações"
        className="text-fl-label text-fl-muted-3 mb-8 flex items-center gap-2 font-mono"
      >
        <Link
          href="/settings"
          className="hover:text-fl-fg tracking-widest uppercase transition-colors"
        >
          Configurações
        </Link>
        <span aria-hidden="true">›</span>
        <h1 className="text-fl-fg tracking-widest uppercase">Chaves de IA</h1>
      </nav>

      <div className="border-fl-border bg-fl-surface border p-6">
        <div className="border-fl-border mb-4 flex flex-wrap items-center gap-2 border-b pb-4">
          <KeyRound aria-hidden="true" className="text-fl-muted-2 size-4" />
          <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
            OpenAI e OpenRouter (BYOK)
          </h2>
          {!pending && !state.error && (
            <span
              className={`ml-auto font-mono text-xs tracking-widest uppercase ${
                ready ? 'text-fl-success' : 'text-fl-muted-2'
              }`}
            >
              {ready ? 'App ligado' : 'Falta configurar'}
            </span>
          )}
        </div>

        <p className="text-fl-muted-2 mb-5 font-mono text-sm leading-relaxed">
          As chaves pertencem à sua conta e são cifradas em repouso no servidor.
          A precedência é a chave guardada aqui; se não existir, vale a variável
          de ambiente da instância.
        </p>

        {pending ? (
          <p
            role="status"
            className="text-fl-muted-2 flex items-center gap-2 font-mono text-xs tracking-widest uppercase"
          >
            <Loader2
              aria-hidden="true"
              className="size-4 motion-safe:animate-spin"
            />
            A carregar as chaves…
          </p>
        ) : state.error && !state.snapshot ? (
          <div role="alert" className="border-fl-error/40 border p-4">
            <p className="text-fl-error-fg mb-3 font-mono text-xs leading-relaxed">
              {state.error}
            </p>
            <button
              type="button"
              onClick={() => void controller.reload()}
              className="border-fl-border text-fl-muted-1 hover:text-fl-fg border px-4 py-2 font-mono text-xs tracking-widest uppercase transition-colors"
            >
              Tentar de novo
            </button>
          </div>
        ) : (
          <ProvidersForm controller={controller} />
        )}
      </div>
    </div>
  )
}
