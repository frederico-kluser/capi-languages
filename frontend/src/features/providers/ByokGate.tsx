'use client'

import type { ReactNode } from 'react'
import { usePathname } from 'next/navigation'
import { AlertTriangle, Loader2, RefreshCw, ShieldCheck } from 'lucide-react'
import { ProvidersForm } from './ProvidersForm'
import { useProviders, type ProvidersPorts } from './useProviders'

/**
 * First-run BYOK gate (plan §0.8, §5).
 *
 * Wraps the authenticated app: while the instance is missing a validated OpenAI or
 * OpenRouter key, it renders the setup full-screen inside the app shell instead of
 * the requested page, and releases the app as soon as both keys validate. A failed
 * status request never crashes the shell — it shows the reason with a retry.
 *
 * The management page itself (`/settings/providers`) bypasses the gate because it
 * owns the same form and must stay reachable to fix the keys.
 */

export const PROVIDERS_SETTINGS_PATH = '/settings/providers'

export interface ByokGateProps {
  children: ReactNode
  /** Test seam for the status/validate/save/revoke requests. */
  ports?: ProvidersPorts
}

export function ByokGate({ children, ports }: ByokGateProps) {
  const pathname = usePathname()
  if (pathname === PROVIDERS_SETTINGS_PATH) return <>{children}</>
  return <ByokGateContent ports={ports}>{children}</ByokGateContent>
}

function ByokGateContent({ children, ports }: ByokGateProps) {
  const controller = useProviders(ports)
  const { state } = controller

  if (state.status === 'idle' || state.status === 'loading') {
    return (
      <div
        className="grid h-full place-items-center p-6"
        role="status"
        aria-label="A verificar as chaves de IA"
      >
        <p className="text-fl-muted-2 flex items-center gap-2 font-mono text-xs tracking-widest uppercase">
          <Loader2
            aria-hidden="true"
            className="size-4 motion-safe:animate-spin"
          />
          A verificar as chaves de IA…
        </p>
      </div>
    )
  }

  if (state.status === 'error') {
    return (
      <div className="mx-auto max-w-xl p-6">
        <div role="alert" className="border-fl-error/40 border p-5">
          <p className="text-fl-error-fg mb-2 flex items-center gap-2 font-mono text-xs tracking-widest uppercase">
            <AlertTriangle aria-hidden="true" className="size-4" />
            Não foi possível verificar as chaves
          </p>
          <p className="text-fl-muted-1 mb-4 font-mono text-sm leading-relaxed">
            {state.error ?? 'Ocorreu um erro inesperado. Tente de novo.'}
          </p>
          <button
            type="button"
            onClick={() => void controller.reload()}
            className="border-fl-border text-fl-muted-1 hover:text-fl-fg hover:border-fl-border-2 flex items-center gap-2 border px-4 py-2 font-mono text-xs tracking-widest uppercase transition-colors"
          >
            <RefreshCw aria-hidden="true" className="size-3.5" />
            Tentar de novo
          </button>
        </div>
      </div>
    )
  }

  const { snapshot } = state
  if (!snapshot || snapshot.ready) return <>{children}</>

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-4xl space-y-4 p-6">
        <header>
          <div className="mb-2 flex items-center gap-2">
            <span aria-hidden="true" className="text-fl-label text-fl-muted-2">
              ●
            </span>
            <span className="text-fl-muted-1 font-mono text-xs tracking-widest uppercase">
              Configuração inicial
            </span>
          </div>
          <h1 className="text-fl-fg mb-3 font-mono text-2xl font-semibold tracking-tight">
            Ligue as suas chaves de IA
          </h1>
          <p className="text-fl-muted-2 max-w-2xl font-mono text-sm leading-relaxed">
            O Capi Languages corre com a sua conta OpenAI e OpenRouter. Nesta
            instância ainda faltam chaves: sem elas, a conversa, o tutor, a voz
            e as correções não podem funcionar. As chaves são validadas e
            cifradas no servidor — o browser nunca as volta a ver depois de
            guardadas.
          </p>
        </header>

        <div className="border-fl-accent/40 bg-fl-surface flex items-start gap-3 border p-4">
          <ShieldCheck
            aria-hidden="true"
            className="text-fl-accent mt-0.5 size-4 shrink-0"
          />
          <p className="text-fl-muted-2 font-mono text-xs leading-relaxed">
            Configure as duas chaves — OpenAI e OpenRouter. O acesso ao app é
            libertado assim que ambas estiverem validadas.
          </p>
        </div>

        <ProvidersForm controller={controller} />

        <p className="text-fl-hint text-fl-muted-4 font-mono leading-relaxed">
          A precedência é a chave guardada no site; se não existir, vale a
          variável de ambiente da instância. Pode voltar a esta configuração em
          Configurações › Chaves de IA.
        </p>
      </div>
    </div>
  )
}
