'use client'

import { formatSeconds } from './diff'
import type { ReviewPhase } from './keyboard'
import type { AnswerRecording } from './recorder'
import type { ReviewCue } from './queue'

/**
 * The card **before** the answer (ROADMAP T4.3, criterion 1).
 *
 * Only the situational cue, in Portuguese: no target sentence, no register, no
 * reference audio. Showing any of them here would turn a recall exercise into a
 * reading exercise; the reveal lives in `RevealPanel` and is only mounted after
 * the backend grades the answer.
 */

export interface CueCardProps {
  card: ReviewCue
  phase: ReviewPhase
  recording: AnswerRecording | null
  onRecord: () => void
  onSubmit: () => void
}

const KIND_LABEL: Record<ReviewCue['kind'], string> = {
  new: 'Nova',
  review: 'Revisão',
}

export function CueCard({
  card,
  phase,
  recording,
  onRecord,
  onSubmit,
}: CueCardProps) {
  const isRecording = phase === 'recording'
  const canSubmit = phase === 'recorded'

  return (
    <section
      className="border-fl-border bg-fl-surface border p-4 sm:p-6"
      aria-label="Card de revisão oral"
    >
      <header className="border-fl-border mb-4 flex items-center gap-2 border-b pb-3">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Situação
        </span>
        <span className="text-fl-hint text-fl-muted-2 border-fl-border ml-auto border px-2 py-0.5 font-mono uppercase">
          {KIND_LABEL[card.kind]}
        </span>
      </header>

      <p className="text-fl-fg text-base leading-relaxed sm:text-lg">
        {card.promptCue}
      </p>

      <p className="text-fl-caption text-fl-muted-2 mt-3">
        Responda em inglês, em voz alta, como faria na situação. O alvo aparece
        depois.
      </p>

      <div className="mt-5 flex flex-col gap-2 sm:flex-row sm:items-center">
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-12 w-full px-4 py-3 font-mono text-xs tracking-widest uppercase disabled:opacity-50 sm:w-auto"
          onClick={onRecord}
          disabled={phase === 'grading'}
          aria-pressed={isRecording}
        >
          {isRecording ? 'Parar gravação' : 'Gravar resposta'}
        </button>
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-12 w-full px-4 py-3 font-mono text-xs tracking-widest uppercase disabled:opacity-50 sm:w-auto"
          onClick={onSubmit}
          disabled={!canSubmit}
        >
          {phase === 'grading' ? 'Avaliando…' : 'Avaliar'}
        </button>
      </div>

      <div
        className="text-fl-caption text-fl-muted-2 mt-3 space-y-1"
        aria-live="polite"
      >
        {isRecording ? (
          <p>● Gravando — fale agora. Espaço para parar.</p>
        ) : null}
        {recording ? (
          <p>
            Gravado · {formatSeconds(recording.durationMs)} · fala aos{' '}
            {formatSeconds(recording.onsetLatencyMs)} do estímulo
          </p>
        ) : null}
        {canSubmit ? (
          <p>Enter para avaliar; Espaço grave de novo depois.</p>
        ) : null}
      </div>
    </section>
  )
}

export default CueCard
