'use client'

import { TargetLanguageText } from '@/components/TargetLanguageText'
import { formatGuideSpeed, formatScore, REGISTER_LABEL_PT } from './view'
import type { TakeHistory } from './types'

/**
 * History of the takes with the best score (ROADMAP T6.1, criterion 3).
 *
 * The rows are the canonical summaries of `GET /takes/{card_id}/history`: score,
 * guided speed, register and the best marker. The best take is the all-time best
 * of the card, not the best of the current attempt — the repetition loop is
 * per attempt, the progress is per card.
 */

export interface HistoryPanelProps {
  history: TakeHistory
}

export function HistoryPanel({ history }: HistoryPanelProps) {
  return (
    <section
      className="border-fl-border border p-3 sm:p-4"
      aria-label="Histórico de takes"
    >
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Histórico
        </h3>
        <p className="text-fl-caption text-fl-muted-2">
          {history.count === 0
            ? 'Nenhum take ainda'
            : `${history.count} take${history.count === 1 ? '' : 's'}`}
          {history.bestScore !== null
            ? ` · melhor nota ${formatScore(history.bestScore)}`
            : ''}
        </p>
      </header>

      {history.takes.length === 0 ? (
        <p className="text-fl-caption text-fl-muted-2 mt-2">
          O primeiro take abre o histórico e a melhor nota deste trecho.
        </p>
      ) : (
        <ol className="mt-3 space-y-1">
          {history.takes.map((take, index) => (
            <li
              key={take.takeId}
              className="border-fl-border flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b py-2 last:border-b-0"
            >
              <span className="text-fl-muted-3 font-code text-xs">
                {String(history.takes.length - index).padStart(2, '0')}
              </span>
              <span className="text-fl-fg font-code text-sm">
                {formatScore(take.score)}
              </span>
              <span className="text-fl-caption text-fl-muted-2">
                {formatGuideSpeed(take.guideSpeed)} ·{' '}
                {REGISTER_LABEL_PT[take.register] ?? take.register}
              </span>
              {take.isBest ? (
                <span className="text-fl-accent font-mono text-xs tracking-widest uppercase">
                  melhor
                </span>
              ) : null}
              {take.latencyMs > 0 ? (
                <span className="text-fl-hint text-fl-muted-3 font-code ml-auto">
                  {String(Math.round(take.latencyMs / 100) / 10).replace(
                    '.',
                    ','
                  )}{' '}
                  s
                </span>
              ) : null}
            </li>
          ))}
        </ol>
      )}
      <p className="text-fl-hint text-fl-muted-3 mt-2">
        <TargetLanguageText languageCode="en-GB">
          A melhor nota fica registrada neste trecho.
        </TargetLanguageText>
      </p>
    </section>
  )
}
