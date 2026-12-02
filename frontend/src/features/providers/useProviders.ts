'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  loadProviders,
  ProvidersApiError,
  revokeProviderKey,
  saveProviderKey,
  validateProviderKey,
} from './api'
import {
  VALIDATION_CODES,
  validationFailureText,
  type ProviderId,
  type ProviderStatus,
  type ProviderValidation,
  type ProvidersSnapshot,
  type ValidationCode,
} from './types'

/**
 * Controller of the BYOK setup (plan §1, §5).
 *
 * Loads the instance status once, keeps per-provider pending/message state and
 * exposes the lifecycle the two surfaces share: `save` **validates first** (POST
 * `…/validate`) and only then persists (PUT `…`), so an invalid key never replaces
 * a working one; `revoke` removes the stored key so the environment can apply
 * again. Nothing here ever keeps the typed key after the request resolves.
 */

export type ProvidersStatus = 'idle' | 'loading' | 'ready' | 'error'
export type ProviderAction = 'validating' | 'saving' | 'revoking' | null

export interface ProviderMessage {
  kind: 'success' | 'error'
  text: string
}

export interface ProvidersState {
  status: ProvidersStatus
  snapshot: ProvidersSnapshot | null
  error: string | null
  actions: Record<ProviderId, ProviderAction>
  messages: Record<ProviderId, ProviderMessage | null>
}

export interface ProvidersPorts {
  load?: () => Promise<ProvidersSnapshot>
  validate?: (
    provider: ProviderId,
    apiKey: string
  ) => Promise<ProviderValidation>
  save?: (provider: ProviderId, apiKey: string) => Promise<ProviderStatus>
  revoke?: (provider: ProviderId) => Promise<void>
}

export interface ProvidersController {
  state: ProvidersState
  reload: () => Promise<void>
  /** Validate, then persist. Resolves `true` only when the key was stored. */
  save: (provider: ProviderId, apiKey: string) => Promise<boolean>
  revoke: (provider: ProviderId) => Promise<void>
  clearMessage: (provider: ProviderId) => void
}

function emptyActions(): Record<ProviderId, ProviderAction> {
  return { openai: null, openrouter: null }
}

function emptyMessages(): Record<ProviderId, ProviderMessage | null> {
  return { openai: null, openrouter: null }
}

const INITIAL_STATE: ProvidersState = {
  status: 'idle',
  snapshot: null,
  error: null,
  actions: emptyActions(),
  messages: emptyMessages(),
}

const NETWORK_ERROR_TEXT =
  'Não foi possível contactar o servidor. Verifique a ligação e tente de novo.'
const GENERIC_ERROR_TEXT = 'Não foi possível concluir o pedido. Tente de novo.'
const EMPTY_KEY_TEXT = 'Escreva a chave antes de validar.'

/** Generic PT message for a request failure — never the raw provider body. */
export function describeFailure(error: unknown): string {
  if (!(error instanceof ProvidersApiError)) return NETWORK_ERROR_TEXT
  if (error.status === 0) return NETWORK_ERROR_TEXT
  if (error.status === 429) return validationFailureText('rate_limited')
  const code = error.code as ValidationCode | null
  if (code && VALIDATION_CODES.includes(code) && code !== 'ok') {
    return validationFailureText(code)
  }
  return GENERIC_ERROR_TEXT
}

export function useProviders(ports: ProvidersPorts = {}): ProvidersController {
  const [state, setState] = useState<ProvidersState>(INITIAL_STATE)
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

  const setAction = useCallback(
    (provider: ProviderId, action: ProviderAction) => {
      setState((previous) => ({
        ...previous,
        actions: { ...previous.actions, [provider]: action },
      }))
    },
    []
  )

  const setMessage = useCallback(
    (provider: ProviderId, message: ProviderMessage | null) => {
      setState((previous) => ({
        ...previous,
        messages: { ...previous.messages, [provider]: message },
      }))
    },
    []
  )

  const reload = useCallback(async () => {
    setState((previous) => ({
      ...previous,
      // Keep the current screen while refreshing after a mutation.
      status: previous.snapshot ? previous.status : 'loading',
      error: null,
    }))
    try {
      const load = portsRef.current.load ?? loadProviders
      const snapshot = await load()
      if (disposedRef.current) return
      setState((previous) => ({
        ...previous,
        status: 'ready',
        snapshot,
        error: null,
      }))
    } catch (error) {
      if (disposedRef.current) return
      setState((previous) => ({
        ...previous,
        status: previous.snapshot ? previous.status : 'error',
        error: describeFailure(error),
      }))
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  const save = useCallback(
    async (provider: ProviderId, apiKey: string): Promise<boolean> => {
      const key = apiKey.trim()
      if (!key) {
        setMessage(provider, { kind: 'error', text: EMPTY_KEY_TEXT })
        return false
      }
      setMessage(provider, null)
      setAction(provider, 'validating')
      try {
        const validate = portsRef.current.validate ?? validateProviderKey
        const validation = await validate(provider, key)
        if (disposedRef.current) return false
        if (!validation.ok) {
          setMessage(provider, {
            kind: 'error',
            text: validationFailureText(validation.code),
          })
          return false
        }
        setAction(provider, 'saving')
        const persist = portsRef.current.save ?? saveProviderKey
        await persist(provider, key)
        if (disposedRef.current) return false
        setMessage(provider, {
          kind: 'success',
          text: 'Chave validada e guardada.',
        })
        await reload()
        return true
      } catch (error) {
        if (!disposedRef.current) {
          setMessage(provider, {
            kind: 'error',
            text: describeFailure(error),
          })
        }
        return false
      } finally {
        if (!disposedRef.current) setAction(provider, null)
      }
    },
    [reload, setAction, setMessage]
  )

  const revoke = useCallback(
    async (provider: ProviderId) => {
      setMessage(provider, null)
      setAction(provider, 'revoking')
      try {
        const remove = portsRef.current.revoke ?? revokeProviderKey
        await remove(provider)
        if (disposedRef.current) return
        setMessage(provider, {
          kind: 'success',
          text: 'Chave revogada. A variável de ambiente volta a valer, se existir.',
        })
        await reload()
      } catch (error) {
        if (!disposedRef.current) {
          setMessage(provider, {
            kind: 'error',
            text: describeFailure(error),
          })
        }
      } finally {
        if (!disposedRef.current) setAction(provider, null)
      }
    },
    [reload, setAction, setMessage]
  )

  const clearMessage = useCallback(
    (provider: ProviderId) => setMessage(provider, null),
    [setMessage]
  )

  return { state, reload, save, revoke, clearMessage }
}
