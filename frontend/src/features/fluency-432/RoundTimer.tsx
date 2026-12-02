'use client'

import { formatTimer, roundSeconds, timerProgress, type ProtocolMode, type RoundNumber } from './protocol'

/**
 * The visible timer of a delivery (ROADMAP T5.3).
 *
 * While the learner speaks the tutor is silent, so this element is the only live
 * feedback of the round: the remaining time, the progress and the time signals.
 * It is presentational: the controller owns the clock.
 */

export interface RoundTimerProps {
  mode: ProtocolMode
  round: RoundNumber
  elapsedS: number
  remainingS: number
  signal: string | null
  angle?: string
}

export function RoundTimer({ mode, round, elapsedS, remainingS, signal, angle }: RoundTimerProps) {
  const total = roundSeconds(mode, round)
  const progress = timerProgress(elapsedS, total)
  return (
    <div className="border-fl-border space-y-2 border p-4" aria-label="Timer da rodada">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex items-baseline gap-2">
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            Rodada {round} de 3
          </span>
          {angle ? (
            <span className="text-fl-caption text-fl-muted-2">recorte {angle}</span>
          ) : null}
        </div>
        <span
          role="timer"
          aria-live="off"
          className="text-fl-fg font-code text-4xl tabular-nums sm:text-5xl"
        >
          {formatTimer(remainingS)}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={`Progresso da rodada ${round}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(progress * 100)}
        className="bg-fl-surface-2 h-1.5 w-full"
      >
        <div className="bg-fl-accent h-full" style={{ width: `${Math.round(progress * 100)}%` }} />
      </div>
      <p className="text-fl-caption text-fl-muted-2">
        O tutor está em silêncio nesta rodada. Só o sinal de tempo fala.
      </p>
      <p role="status" aria-live="polite" className="text-fl-caption text-fl-accent min-h-5">
        {signal ?? ''}
      </p>
    </div>
  )
}

export default RoundTimer
