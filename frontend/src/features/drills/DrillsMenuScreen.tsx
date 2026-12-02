'use client'

import { useCallback, useEffect, useState } from 'react'
import { fetchDrillsMenu, type DrillsMenu } from './api'
import { FactNote } from './ui'

/**
 * "Drills" menu (ROADMAP §7 T6.4).
 *
 * Shows the two exercises with the facts of the canonical files: the shadowing
 * protocol (60–90 s excerpt, 5–8 repetitions, 10–15 min session, last take saved)
 * and the HVPT minimal pairs (≥ 4 voices, then the indicative production). The
 * optional offline CAPT is reported exactly as the backend reports it — off,
 * configured but not wired, or wired — never as a promise.
 */

export interface DrillsMenuPorts {
  menu?: () => Promise<DrillsMenu>
}

export interface DrillsMenuScreenProps {
  ports?: DrillsMenuPorts
  initialMenu?: DrillsMenu
  onSelectShadowing?: () => void
  onSelectMinimalPairs?: () => void
}

export function DrillsMenuScreen({
  ports,
  initialMenu,
  onSelectShadowing,
  onSelectMinimalPairs,
}: DrillsMenuScreenProps) {
  const [menu, setMenu] = useState<DrillsMenu | null>(initialMenu ?? null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    const fetcher = ports?.menu ?? fetchDrillsMenu
    try {
      setMenu(await fetcher())
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }, [ports])

  useEffect(() => {
    if (initialMenu) return
    void load()
  }, [initialMenu, load])

  if (error) {
    return (
      <section className="border-fl-border bg-fl-surface border p-6" role="alert">
        <p className="text-fl-error font-mono text-sm">
          Não foi possível carregar os drills: {error}
        </p>
      </section>
    )
  }
  if (!menu) {
    return (
      <section className="border-fl-border bg-fl-surface border p-6">
        <p className="text-fl-muted-2 font-mono text-sm">Carregando drills…</p>
      </section>
    )
  }

  const { shadowing, minimalPairs, captLocal } = menu
  return (
    <div className="space-y-4">
      <section className="border-fl-border bg-fl-surface border p-4 sm:p-6">
        <h1 className="text-fl-fg mb-1 font-sans text-lg font-semibold">Drills</h1>
        <p className="text-fl-caption text-fl-muted-2 font-sans">
          Prática curta e focada: sombreamento de um trecho nativo e pares mínimos com
          várias vozes. O resultado do drill não entra no placar global de erros.
        </p>
      </section>

      <section className="border-fl-border bg-fl-surface grid gap-4 border p-4 sm:p-6 md:grid-cols-2">
        <article
          className="border-fl-border bg-fl-surface-2 flex flex-col gap-3 border p-4"
          aria-labelledby="drill-shadowing-title"
        >
          <h2 id="drill-shadowing-title" className="text-fl-fg font-sans text-base font-semibold">
            Shadowing
          </h2>
          <dl className="text-fl-caption text-fl-muted-2 space-y-1 font-mono">
            <div className="flex justify-between gap-2">
              <dt>trecho</dt>
              <dd className="text-fl-fg tabular-nums">
                {shadowing.passageSeconds[0]}–{shadowing.passageSeconds[1]} s
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt>repetições</dt>
              <dd className="text-fl-fg tabular-nums">
                {shadowing.repetitions.min}–{shadowing.repetitions.max} por trecho
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt>sessão</dt>
              <dd className="text-fl-fg tabular-nums">
                {shadowing.sessionMinutes[0]}–{shadowing.sessionMinutes[1]} min
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt>última tentativa</dt>
              <dd className="text-fl-fg">
                {shadowing.recordLastTake ? 'gravada' : 'não gravada'}
              </dd>
            </div>
          </dl>
          <FactNote>
            Foco: {shadowing.feedbackFocus.join(', ')}. O contorno é comparado com o
            áudio-guia; não é diagnóstico de fonema isolado.
          </FactNote>
          <button
            type="button"
            onClick={onSelectShadowing}
            className="bg-fl-accent text-fl-accent-fg hover:bg-fl-accent/90 focus-visible:outline-fl-accent mt-auto min-h-11 px-4 py-2 font-sans text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2"
          >
            Abrir shadowing
          </button>
        </article>

        <article
          className="border-fl-border bg-fl-surface-2 flex flex-col gap-3 border p-4"
          aria-labelledby="drill-pairs-title"
        >
          <h2 id="drill-pairs-title" className="text-fl-fg font-sans text-base font-semibold">
            Pares mínimos (HVPT)
          </h2>
          <dl className="text-fl-caption text-fl-muted-2 space-y-1 font-mono">
            <div className="flex justify-between gap-2">
              <dt>vozes por palavra</dt>
              <dd className="text-fl-fg tabular-nums">≥ {minimalPairs.voicesMin}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt>pares no arquivo</dt>
              <dd className="text-fl-fg tabular-nums">{minimalPairs.pairCount}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt>famílias</dt>
              <dd className="text-fl-fg tabular-nums">{minimalPairs.categories.length}</dd>
            </div>
          </dl>
          <ul className="text-fl-caption text-fl-muted-2 flex flex-wrap gap-1 font-mono">
            {minimalPairs.categories.map((category) => (
              <li
                key={category.id}
                className="border-fl-border text-fl-muted-2 border px-2 py-1"
              >
                {category.label}
              </li>
            ))}
          </ul>
          <FactNote>{minimalPairs.productionStepPt}</FactNote>
          <button
            type="button"
            onClick={onSelectMinimalPairs}
            className="bg-fl-accent text-fl-accent-fg hover:bg-fl-accent/90 focus-visible:outline-fl-accent mt-auto min-h-11 px-4 py-2 font-sans text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2"
          >
            Abrir pares mínimos
          </button>
        </article>
      </section>

      <section
        className="border-fl-border bg-fl-surface border p-4 sm:p-6"
        aria-label="Modo offline e placar"
      >
        <h2 className="text-fl-label text-fl-muted-2 mb-2 font-mono tracking-widest uppercase">
          Modo offline (CAPT local)
        </h2>
        <p className="text-fl-caption text-fl-muted-2 font-sans" data-testid="capt-local-note">
          {captLocal.notePt}
        </p>
        <p className="text-fl-caption text-fl-muted-2 mt-3 font-sans" data-testid="scoreboard-note">
          {menu.scoreboardNotePt}
        </p>
      </section>
    </div>
  )
}
