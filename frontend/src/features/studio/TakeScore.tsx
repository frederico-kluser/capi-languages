import { formatScore, scoreTone } from './view'

/**
 * Score badge of one take (ROADMAP T6.1, criterion 3).
 *
 * Adapted from the LED badge of SpeaKoach (`web/src/components/PronunciationBadge.tsx`,
 * MIT — see THIRD_PARTY_NOTICES). The donor thresholds (0,4/0,7) are Mandarin-tuned
 * and are **not** reused: the colour follows the ROADMAP bands (red < 70, amber
 * 70–79, neutral from 80), the same bands as the sentence underlines.
 */

export interface TakeScoreProps {
  score: number
  bestScore?: number | null
  /** Short label above the number ("último take", "melhor take"). */
  label?: string
}

const TONE_CLASS = {
  low: 'bg-fl-error',
  mid: 'bg-fl-warning',
  high: 'bg-fl-accent',
} as const

export function TakeScore({
  score,
  bestScore = null,
  label = 'Nota do take',
}: TakeScoreProps) {
  const tone = scoreTone(score)
  return (
    <div className="flex items-center gap-2">
      <span
        aria-hidden="true"
        className={`inline-block h-2.5 w-2.5 rounded-full ${TONE_CLASS[tone]}`}
      />
      <span className="font-code text-fl-fg text-lg leading-none">
        {formatScore(score)}
      </span>
      <span className="text-fl-caption text-fl-muted-2">{label}</span>
      {bestScore !== null ? (
        <span className="text-fl-caption text-fl-muted-2">
          · melhor: {formatScore(Math.max(bestScore, score))}
        </span>
      ) : null}
      <span className="sr-only">
        Nota {formatScore(score)} de 100
        {tone === 'low'
          ? ', abaixo de 70'
          : tone === 'mid'
            ? ', entre 70 e 79'
            : ''}
      </span>
    </div>
  )
}
