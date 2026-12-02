'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { loadProgress, ProgressApiError } from './api'
import { hasProgressData, type ProgressView } from './contract'

/**
 * Controller of the evolution panel (ROADMAP §7 T8.2).
 *
 * One load plus one manual reload, like the other read-only screens of the
 * dashboard. Every side effect is injectable (`ports.load`) so the component
 * tests run offline.
 */

export type ProgressStatus = 'idle' | 'loading' | 'ready' | 'empty' | 'error'

export interface ProgressState {
  status: ProgressStatus
  view: ProgressView | null
  error: string | null
}

export interface ProgressPorts {
  load?: (weeks?: number) => Promise<ProgressView>
}

export interface ProgressController {
  state: ProgressState
  reload: () => Promise<void>
}

const INITIAL_STATE: ProgressState = { status: 'idle', view: null, error: null }

function messageOf(error: unknown): string {
  if (error instanceof ProgressApiError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

export function useProgress(ports: ProgressPorts = {}, weeks?: number): ProgressController {
  const [state, setState] = useState<ProgressState>(INITIAL_STATE)
  const portsRef = useRef(ports)
  const disposedRef = useRef(false)
  const weeksRef = useRef(weeks)

  // Refs are written from effects, never during render (`react-hooks/refs`).
  useEffect(() => {
    portsRef.current = ports
    weeksRef.current = weeks
  })

  useEffect(() => {
    disposedRef.current = false
    return () => {
      disposedRef.current = true
    }
  }, [])

  const reload = useCallback(async () => {
    setState((previous) => ({ ...previous, status: 'loading', error: null }))
    try {
      const load = portsRef.current.load ?? loadProgress
      const view = await load(weeksRef.current)
      if (disposedRef.current) return
      setState({
        status: hasProgressData(view) ? 'ready' : 'empty',
        view,
        error: null,
      })
    } catch (error) {
      if (disposedRef.current) return
      setState({ status: 'error', view: null, error: messageOf(error) })
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  return { state, reload }
}
