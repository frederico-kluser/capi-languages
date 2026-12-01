'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  addSuggestedWord,
  loadSessionReport,
  patchCard,
  ReportNotReadyError,
  SessionReportError,
} from './api'
import {
  applyCardUpdate,
  cardPatchBody,
  cardEditsOf,
  hasFindings,
  type CardEdits,
  type CardPatchBody,
  type CardUpdate,
  type ProposedCard,
  type SessionReport,
  type SuggestedWordView,
} from './contract'

/**
 * Controller of the session report screen (ROADMAP T4.4).
 *
 * Loads the report once per session, then applies the learner's decisions one card
 * at a time: accept (`status: active`), edit (fields only, the card stays
 * `proposed`) or discard (`status: archived`). Nothing enters FSRS before the
 * learner decides, and every action is answered by the backend — the screen never
 * assumes the new state.
 *
 * `ports` is the test seam, as in `features/session/useLiveKitSession.ts`.
 */

export type SessionReportStatus = 'idle' | 'loading' | 'ready' | 'empty' | 'not-ready' | 'error'

export type WordStatus = 'idle' | 'adding' | 'added' | 'duplicate' | 'error'

export interface SessionReportState {
  status: SessionReportStatus
  report: SessionReport | null
  error: string | null
  notice: string | null
  /** Card currently being patched, so its buttons can be disabled. */
  busyCardId: string | null
  /** `suggested_words` already registered in the bank, keyed by term. */
  words: Record<string, WordStatus>
}

export interface SessionReportPorts {
  load?: (sessionId: string) => Promise<SessionReport>
  patchCard?: (cardId: string, body: CardPatchBody) => Promise<CardUpdate>
  addWord?: (term: string, sessionId: string) => Promise<{ created: boolean; term: string }>
}

export interface SessionReportController {
  state: SessionReportState
  reload: () => Promise<void>
  acceptCard: (card: ProposedCard) => Promise<void>
  discardCard: (card: ProposedCard) => Promise<void>
  saveCard: (card: ProposedCard, edits?: CardEdits) => Promise<void>
  addWord: (suggestion: SuggestedWordView) => Promise<void>
}

const INITIAL_STATE: SessionReportState = {
  status: 'idle',
  report: null,
  error: null,
  notice: null,
  busyCardId: null,
  words: {},
}

const NO_REPORT_ID = 'Este card não tem id no servidor: recarregue o relatório.'

function messageOf(error: unknown): string {
  if (error instanceof SessionReportError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}

export function useSessionReport(
  sessionId: string,
  ports: SessionReportPorts = {}
): SessionReportController {
  const [state, setState] = useState<SessionReportState>(INITIAL_STATE)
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
    if (!sessionId) return
    setState((previous) => ({ ...previous, status: 'loading', error: null, notice: null }))
    try {
      const load = portsRef.current.load ?? loadSessionReport
      const report = await load(sessionId)
      if (disposedRef.current) return
      setState((previous) => ({
        ...previous,
        status: hasFindings(report) ? 'ready' : 'empty',
        report,
        error: null,
        notice: null,
      }))
    } catch (error) {
      if (disposedRef.current) return
      setState((previous) => ({
        ...previous,
        status: error instanceof ReportNotReadyError ? 'not-ready' : 'error',
        error: messageOf(error),
      }))
    }
  }, [sessionId])

  useEffect(() => {
    void reload()
  }, [reload])

  const commit = useCallback(
    async (patch: CardPatchBody, card: ProposedCard, notice: string) => {
      if (!card.id) {
        setState((previous) => ({ ...previous, notice: NO_REPORT_ID }))
        return
      }
      setState((previous) => ({ ...previous, busyCardId: card.id, notice: null }))
      try {
        const update = portsRef.current.patchCard ?? patchCard
        const answer = await update(card.id, patch)
        if (disposedRef.current) return
        setState((previous) => ({
          ...previous,
          busyCardId: null,
          notice,
          report: previous.report ? applyCardUpdate(previous.report, answer) : previous.report,
        }))
      } catch (error) {
        if (disposedRef.current) return
        setState((previous) => ({
          ...previous,
          busyCardId: null,
          notice: messageOf(error),
        }))
      }
    },
    []
  )

  const acceptCard = useCallback(
    (card: ProposedCard) =>
      commit({ status: 'active' }, card, 'Cartão aceito: entra na fila de revisão.'),
    [commit]
  )

  const discardCard = useCallback(
    (card: ProposedCard) => commit({ status: 'archived' }, card, 'Cartão descartado.'),
    [commit]
  )

  const saveCard = useCallback(
    (card: ProposedCard, edits?: CardEdits) =>
      commit(cardPatchBody(edits ?? cardEditsOf(card)), card, 'Cartão atualizado.'),
    [commit]
  )

  const addWord = useCallback(
    async (suggestion: SuggestedWordView) => {
      if (!suggestion.term) return
      setState((previous) => ({
        ...previous,
        notice: null,
        words: { ...previous.words, [suggestion.term]: 'adding' },
      }))
      try {
        const add = portsRef.current.addWord ?? addSuggestedWord
        const answer = await add(suggestion.term, sessionId)
        if (disposedRef.current) return
        setState((previous) => ({
          ...previous,
          notice: answer.created
            ? `“${answer.term}” entrou no banco de palavras.`
            : `“${answer.term}” já estava no banco de palavras.`,
          words: { ...previous.words, [suggestion.term]: answer.created ? 'added' : 'duplicate' },
        }))
      } catch (error) {
        if (disposedRef.current) return
        setState((previous) => ({
          ...previous,
          notice: messageOf(error),
          words: { ...previous.words, [suggestion.term]: 'error' },
        }))
      }
    },
    [sessionId]
  )

  return { state, reload, acceptCard, discardCard, saveCard, addWord }
}
