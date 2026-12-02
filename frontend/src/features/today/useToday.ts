'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { completeActivity as completeActivityRequest, loadToday, TodayError } from './api'
import { hasTodayData, type TodaySnapshot } from './contract'

/**
 * Controller of the "Hoje" screen (ROADMAP §7 T4.4).
 *
 * One load, one manual reload. The screen is read-only in v1: the queue opens in
 * T4.3's screen and activities are completed by T7.1's routes, so nothing here
 * mutates state behind the learner's back.
 */

export type TodayStatus = 'idle' | 'loading' | 'ready' | 'empty' | 'error'

export interface TodayState {
  status: TodayStatus
  snapshot: TodaySnapshot | null
  error: string | null
}

export interface TodayPorts {
  load?: () => Promise<TodaySnapshot>
  /** Complete one activity of the plan (T7.1); the screen reloads afterwards. */
  complete?: (activityId: string, minutesSpent?: number) => Promise<void>
}

export interface TodayController {
  state: TodayState
  reload: () => Promise<void>
  complete: (activityId: string, minutesSpent?: number) => Promise<void>
}

const INITIAL_STATE: TodayState = { status: 'idle', snapshot: null, error: null }

function messageOf(error: unknown): string {
  if (error instanceof TodayError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

export function useToday(ports: TodayPorts = {}): TodayController {
  const [state, setState] = useState<TodayState>(INITIAL_STATE)
  const portsRef = useRef(ports)
  const disposedRef = useRef(false)

  // Refs are written from effects, never during render (`react-hooks/refs`).
  useEffect(() => {
    portsRef.current = ports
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
      const load = portsRef.current.load ?? loadToday
      const snapshot = await load()
      if (disposedRef.current) return
      setState({
        status: hasTodayData(snapshot) ? 'ready' : 'empty',
        snapshot,
        error: null,
      })
    } catch (error) {
      if (disposedRef.current) return
      setState({ status: 'error', snapshot: null, error: messageOf(error) })
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  const complete = useCallback(
    async (activityId: string, minutesSpent?: number) => {
      try {
        const run = portsRef.current.complete ?? completeActivityRequest
        await run(activityId, minutesSpent)
        await reload()
      } catch (error) {
        if (disposedRef.current) return
        setState({
          status: 'error',
          snapshot: null,
          error: messageOf(error),
        })
      }
    },
    [reload]
  )

  return { state, reload, complete }
}
