'use client'

import { useEffect, useMemo } from 'react'
import { CueCard } from './CueCard'
import { QueueProgress } from './QueueProgress'
import { RevealPanel } from './RevealPanel'
import {
  shortcutFor,
  shouldIgnoreKeyEvent,
  type KeyEventLike,
} from './keyboard'
import { useReviewQueue, type ReviewPorts } from './useReviewQueue'

/**
 * Screen of the oral review queue (ROADMAP T4.3, §3.4).
 *
 * Cue → answer → reveal, one card at a time, mobile-first (full-width buttons and
 * `min-h-12` targets by default). The keyboard drives the whole flow: Espaço
 * records, Enter evaluates/advances, R replays the native audio and 1–4 adjust the
 * rating. Nothing here talks to a provider: the ports default to the client in
 * `./queue` (backend + the app's STT route) and the recorder in `./recorder`.
 *
 * The page that mounts it (a shared navigation seam, added by the orchestrator)
 * passes the active `studyPlanId`, because the STT route is study-plan owned
 * (ROADMAP §3.1).
 */

export interface ReviewQueueProps {
  /** Active study plan of the learner (required for the STT route). */
  studyPlanId?: number
  ports?: ReviewPorts
  limit?: number
  languageCode?: string
  className?: string
}

export function ReviewQueue({
  studyPlanId,
  ports,
  limit,
  languageCode = 'en-GB',
  className = '',
}: ReviewQueueProps) {
  const controller = useReviewQueue({ studyPlanId, ports, limit })
  const { state, run } = controller

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onKeyDown = (event: KeyboardEvent) => {
      const like: KeyEventLike = event
      if (shouldIgnoreKeyEvent(like)) return
      const action = shortcutFor(event.key, state.phase)
      if (!action) return
      event.preventDefault()
      run(action)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [run, state.phase])

  const last = useMemo(
    () => state.total > 0 && state.answered >= state.total,
    [state.answered, state.total]
  )

  if (state.phase === 'loading') {
    return (
      <section
        className={`border-fl-border bg-fl-surface border p-6 ${className}`}
        aria-busy="true"
        aria-label="Fila de revisão oral"
      >
        <p className="text-fl-caption text-fl-muted-2">Carregando a fila…</p>
      </section>
    )
  }

  if (state.phase === 'error' && !state.card) {
    return (
      <section
        className={`border-fl-border bg-fl-surface border p-6 ${className}`}
        aria-label="Fila de revisão oral"
      >
        <p className="text-fl-caption text-fl-error" role="alert">
          {state.error}
        </p>
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 mt-3 min-h-12 px-4 py-3 font-mono text-xs tracking-widest uppercase"
          onClick={() => void controller.reload()}
        >
          Tentar de novo
        </button>
      </section>
    )
  }

  if (state.phase === 'finished') {
    return (
      <section
        className={`border-fl-border bg-fl-surface space-y-4 border p-4 sm:p-6 ${className}`}
        aria-label="Fila de revisão oral"
      >
        <QueueProgress
          position={state.position}
          total={state.total}
          remaining={state.remaining}
          doneToday={state.progress.doneToday}
          newRemaining={state.progress.newRemaining}
          newLimit={state.progress.newLimit}
        />
        <p className="text-fl-fg text-base">
          {state.total === 0
            ? 'Nada vencido agora. A fila volta quando um card fizer sentido.'
            : 'Fila concluída.'}
        </p>
        <p className="text-fl-caption text-fl-muted-2">
          {state.progress.dueTotal > 0
            ? `${state.progress.dueTotal} cards ainda vencidos na base.`
            : 'Sem cards vencidos na base.'}
        </p>
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-12 px-4 py-3 font-mono text-xs tracking-widest uppercase"
          onClick={() => void controller.reload()}
        >
          Atualizar fila
        </button>
      </section>
    )
  }

  return (
    <div
      className={`space-y-4 ${className}`}
      role="region"
      aria-label="Fila de revisão oral"
    >
      <QueueProgress
        position={state.position}
        total={state.total}
        remaining={state.remaining}
        doneToday={state.progress.doneToday}
        newRemaining={state.progress.newRemaining}
        newLimit={state.progress.newLimit}
      />

      {state.error ? (
        <p className="text-fl-caption text-fl-error" role="alert">
          {state.error}
        </p>
      ) : null}
      {state.notice ? (
        <p className="text-fl-caption text-fl-warning" role="status">
          {state.notice}
        </p>
      ) : null}

      {state.reveal && state.logged ? (
        <RevealPanel
          reveal={state.reveal}
          semantic={state.semantic}
          logged={state.logged}
          override={state.override}
          onRate={(rating) => void controller.override(rating)}
          onReplay={(speed) => controller.replay(speed)}
          onNext={controller.next}
          last={last}
          languageCode={languageCode}
        />
      ) : state.card ? (
        <CueCard
          card={state.card}
          phase={state.phase}
          recording={state.recording}
          onRecord={() =>
            state.phase === 'recording'
              ? void controller.stopRecording()
              : void controller.startRecording()
          }
          onSubmit={() => void controller.submit()}
        />
      ) : null}

      <p className="text-fl-hint text-fl-muted-3 font-mono">
        Espaço grava · Enter avalia e avança · R repete o áudio · 1–4 ajustam a
        nota
      </p>
    </div>
  )
}

export default ReviewQueue
