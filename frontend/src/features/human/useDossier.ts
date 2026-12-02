'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  fetchDossierExport,
  generateDossier,
  HumanFeatureError,
  saveBlob,
  type DossierGenerateOptions,
} from './api'
import {
  hasDossierData,
  type DossierSnapshot,
  type ExportFormat,
} from './contract'

/**
 * Controller of the dossier panel (ROADMAP §7 T7.5).
 *
 * The first load generates (or reuses) the current period's dossier — the backend
 * answers from its period cache, so opening the screen twice does not re-collect the
 * evidence.  `refresh()` is the explicit "gerar de novo" action.  The download uses
 * the authenticated client: a plain link cannot carry the JWT.
 */

export type DossierStatus = 'idle' | 'loading' | 'ready' | 'empty' | 'error'

export interface DossierState {
  status: DossierStatus
  snapshot: DossierSnapshot | null
  error: string | null
}

export interface DossierPorts {
  load?: (options: DossierGenerateOptions) => Promise<DossierSnapshot>
  download?: (periodKey: string, format: ExportFormat) => Promise<void>
}

export interface DossierController {
  state: DossierState
  reload: (options?: DossierGenerateOptions) => Promise<void>
  refresh: () => Promise<void>
  download: (format: ExportFormat) => Promise<void>
}

const INITIAL_STATE: DossierState = {
  status: 'idle',
  snapshot: null,
  error: null,
}

function messageOf(error: unknown): string {
  if (error instanceof HumanFeatureError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

async function defaultDownload(
  periodKey: string,
  format: ExportFormat
): Promise<void> {
  saveBlob(await fetchDossierExport(undefined, periodKey, format))
}

export function useDossier(ports: DossierPorts = {}): DossierController {
  const [state, setState] = useState<DossierState>(INITIAL_STATE)
  const portsRef = useRef(ports)
  const disposedRef = useRef(false)
  const optionsRef = useRef<DossierGenerateOptions>({})

  useEffect(() => {
    portsRef.current = ports
  })

  useEffect(() => {
    disposedRef.current = false
    return () => {
      disposedRef.current = true
    }
  }, [])

  const reload = useCallback(async (options: DossierGenerateOptions = {}) => {
    optionsRef.current = options
    setState((previous) => ({ ...previous, status: 'loading', error: null }))
    try {
      const load =
        portsRef.current.load ?? ((opts) => generateDossier(undefined, opts))
      const snapshot = await load(options)
      if (disposedRef.current) return
      setState({
        status: hasDossierData(snapshot) ? 'ready' : 'empty',
        snapshot,
        error: null,
      })
    } catch (error) {
      if (disposedRef.current) return
      setState({ status: 'error', snapshot: null, error: messageOf(error) })
    }
  }, [])

  const refresh = useCallback(async () => {
    await reload({ ...optionsRef.current, refresh: true })
  }, [reload])

  const download = useCallback(
    async (format: ExportFormat) => {
      const periodKey = state.snapshot?.periodKey
      if (!periodKey) return
      const action = portsRef.current.download ?? defaultDownload
      await action(periodKey, format)
    },
    [state.snapshot]
  )

  useEffect(() => {
    void reload()
  }, [reload])

  return { state, reload, refresh, download }
}
