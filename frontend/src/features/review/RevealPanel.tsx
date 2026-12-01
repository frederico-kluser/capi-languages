'use client'

import { TargetLanguageText } from '@/components/TargetLanguageText'
import {
  RATING_HINT_PT,
  RATING_LABEL_PT,
  decisionLabel,
  diffRows,
  formatInterval,
} from './diff'
import type {
  Rating,
  ReviewLogged,
  ReviewReveal,
  ReviewSemantic,
} from './queue'
import type { ReviewOverride } from './useReviewQueue'

/**
 * The reveal of one card (ROADMAP T4.3, criterion 1 and 2).
 *
 * Everything here is only mounted after `POST /reviews/{card_id}` answered: the
 * target sentence, its registers, the native audio at the guided speeds, the
 * typed difference, the rubric sentence and the rating buttons. The learner's
 * correction ("ajustar nota") is logged as an override, so the screen shows both
 * the rubric suggestion and the final rating.
 */

export interface RevealPanelProps {
  reveal: ReviewReveal
  semantic: ReviewSemantic | null
  logged: ReviewLogged
  override: ReviewOverride | null
  onRate: (rating: Rating) => void
  onReplay: (speed: number) => void
  onNext: () => void
  /** True when this was the last card of the queue. */
  last: boolean
  languageCode?: string
}

const RATINGS: Rating[] = [1, 2, 3, 4]

export function RevealPanel({
  reveal,
  semantic,
  logged,
  override,
  onRate,
  onReplay,
  onNext,
  last,
  languageCode = 'en-GB',
}: RevealPanelProps) {
  const rows = diffRows(semantic?.deviations ?? [])
  const finalRating = override?.rating ?? logged.rating
  const rule = decisionLabel(logged.matched)

  return (
    <section
      className="border-fl-border bg-fl-surface border p-4 sm:p-6"
      aria-label="Resultado da revisão"
    >
      <header className="border-fl-border mb-4 flex flex-wrap items-center gap-2 border-b pb-3">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Alvo
        </span>
        {rule ? (
          <span className="text-fl-hint text-fl-muted-2 ml-auto font-mono uppercase">
            {rule}
          </span>
        ) : null}
      </header>

      <p className="text-fl-fg text-base leading-relaxed sm:text-xl">
        <TargetLanguageText languageCode={languageCode} className="font-sans">
          {reveal.targetSentence}
        </TargetLanguageText>
      </p>

      {reveal.targetIpa ? (
        <p className="text-fl-caption text-fl-muted-2 font-code mt-1">
          {reveal.targetIpa}
        </p>
      ) : null}

      <div className="mt-3 flex flex-wrap gap-2">
        {reveal.audio.map((variant) => (
          <button
            key={variant.speed}
            type="button"
            className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-10 px-3 py-2 font-mono text-xs tracking-widest uppercase"
            onClick={() => onReplay(variant.speed)}
          >
            Ouvir {variant.speed.toString().replace('.', ',')}x
          </button>
        ))}
        {reveal.answerAudioUrl ? (
          <a
            className="border-fl-border text-fl-caption hover:bg-fl-surface-2 flex min-h-10 items-center border px-3 py-2 font-mono tracking-widest uppercase"
            href={reveal.answerAudioUrl}
            target="_blank"
            rel="noreferrer"
          >
            Sua gravação
          </a>
        ) : null}
      </div>

      {reveal.registers.casual ||
      reveal.registers.native ||
      reveal.registers.formal ? (
        <dl className="text-fl-caption mt-4 space-y-1">
          {reveal.registers.casual ? (
            <div className="flex gap-2">
              <dt className="text-fl-muted-2 w-20 shrink-0 font-mono uppercase">
                Casual
              </dt>
              <dd>
                <TargetLanguageText languageCode={languageCode}>
                  {reveal.registers.casual}
                </TargetLanguageText>
              </dd>
            </div>
          ) : null}
          {reveal.registers.native ? (
            <div className="flex gap-2">
              <dt className="text-fl-muted-2 w-20 shrink-0 font-mono uppercase">
                Nativo
              </dt>
              <dd>
                <TargetLanguageText languageCode={languageCode}>
                  {reveal.registers.native}
                </TargetLanguageText>
              </dd>
            </div>
          ) : null}
          {reveal.registers.formal ? (
            <div className="flex gap-2">
              <dt className="text-fl-muted-2 w-20 shrink-0 font-mono uppercase">
                Formal
              </dt>
              <dd>
                <TargetLanguageText languageCode={languageCode}>
                  {reveal.registers.formal}
                </TargetLanguageText>
              </dd>
            </div>
          ) : null}
        </dl>
      ) : null}

      <div className="border-fl-border mt-4 border-t pt-4">
        <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          O que você disse
        </h3>
        <p className="text-fl-caption text-fl-muted-0 mt-1">
          <TargetLanguageText languageCode={languageCode}>
            {reveal.answerTranscript ?? '—'}
          </TargetLanguageText>
        </p>

        {rows.length > 0 ? (
          <ul className="mt-3 space-y-2">
            {rows.map((row, index) => (
              <li key={`${row.type}-${index}`} className="text-fl-caption">
                <span className="text-fl-warning font-mono uppercase">
                  {row.label}
                </span>{' '}
                <span className="text-fl-muted-0 line-through">
                  {row.quote}
                </span>{' '}
                <span aria-hidden="true">→</span>{' '}
                <span className="text-fl-fg">
                  <TargetLanguageText languageCode={languageCode}>
                    {row.expected}
                  </TargetLanguageText>
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-fl-caption text-fl-muted-2 mt-2">
            Nenhum desvio de estrutura, sentido ou colocação.
          </p>
        )}

        <p
          className="text-fl-caption text-fl-fg-2 mt-3"
          data-testid="review-reason"
        >
          {override?.reasonPt ?? logged.reasonPt}
        </p>
        {reveal.pbTrapTip ? (
          <p className="text-fl-caption text-fl-muted-2 mt-2">
            {reveal.pbTrapTip}
          </p>
        ) : null}
        {semantic?.reasonPt ? (
          <p className="text-fl-caption text-fl-muted-3 font-code mt-2">
            {semantic.reasonPt}
          </p>
        ) : null}
      </div>

      <div className="border-fl-border mt-4 border-t pt-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
            Nota
          </h3>
          <p className="text-fl-caption text-fl-muted-2">
            {logged.suggestedRating !== null
              ? `Sugestão: ${RATING_LABEL_PT[logged.suggestedRating]}`
              : null}
            {override
              ? ` · final: ${RATING_LABEL_PT[override.rating]} (ajustada)`
              : null}
          </p>
        </div>

        <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
          {RATINGS.map((rating) => {
            const selected = finalRating === rating
            const suggested = logged.suggestedRating === rating && !override
            return (
              <button
                key={rating}
                type="button"
                className={`min-h-12 border px-3 py-2 font-mono text-xs tracking-widest uppercase ${
                  selected
                    ? 'border-fl-accent text-fl-fg bg-fl-surface-2'
                    : 'border-fl-border hover:bg-fl-surface-2'
                }`}
                onClick={() => onRate(rating)}
                aria-pressed={selected}
              >
                <span className="block">
                  {rating} · {RATING_LABEL_PT[rating]}
                </span>
                <span className="text-fl-muted-2 block normal-case">
                  {suggested ? 'sugerida' : RATING_HINT_PT[rating]}
                </span>
              </button>
            )
          })}
        </div>
        <p className="text-fl-hint text-fl-muted-3 mt-2">
          Teclas 1–4 ajustam a nota e gravam um override; R repete o áudio.
        </p>
      </div>

      <div className="mt-5 flex flex-col gap-2 sm:flex-row sm:items-center">
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-12 w-full px-4 py-3 font-mono text-xs tracking-widest uppercase sm:w-auto"
          onClick={onNext}
        >
          {last ? 'Concluir fila' : 'Próximo card'}
        </button>
        <p className="text-fl-caption text-fl-muted-2">
          Próxima revisão em {formatInterval(logged.intervalSeconds)}
        </p>
      </div>
    </section>
  )
}

export default RevealPanel
