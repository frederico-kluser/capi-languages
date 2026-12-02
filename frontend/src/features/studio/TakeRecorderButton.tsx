'use client'

import {
  downsampleLevels,
  MAX_TAKE_SECONDS,
  WAVEFORM_BARS,
} from '@/features/_shared/audio'
import type { LiveRecording } from './useTakeStudio'

/**
 * "Gravar novo take" with the live level meter (ROADMAP T6.1, criterion 2).
 *
 * One button drives the whole loop: idle it records, while recording it stops and
 * immediately submits the clip for the synchronous re-evaluation ("Gravar novo
 * take" with fast re-evaluation). Mobile-first: a full-width target of at least
 * 48 px, `aria-pressed` to announce the state and the elapsed time as text, never
 * only as a moving meter.
 */

export interface TakeRecorderButtonProps {
  phase: 'ready' | 'recording' | 'evaluating'
  recording: LiveRecording | null
  disabled: boolean
  onRecord: () => void
}

function seconds(ms: number): string {
  return `${Math.round(ms / 100) / 10}`.replace('.', ',')
}

export function TakeRecorderButton({
  phase,
  recording,
  disabled,
  onRecord,
}: TakeRecorderButtonProps) {
  const recordingNow = phase === 'recording'
  const evaluating = phase === 'evaluating'
  const bars = downsampleLevels(recording?.levels ?? [], WAVEFORM_BARS)
  const label = recordingNow
    ? 'Parar e avaliar'
    : evaluating
      ? 'Avaliando o take…'
      : 'Gravar novo take'
  return (
    <div>
      <button
        type="button"
        disabled={disabled || evaluating}
        aria-pressed={recordingNow}
        className={`min-h-12 w-full border px-4 py-3 font-mono text-sm tracking-widest uppercase disabled:opacity-60 ${
          recordingNow
            ? 'border-fl-error text-fl-fg bg-fl-surface-2'
            : 'border-fl-accent text-fl-fg bg-fl-surface-2 hover:bg-fl-surface'
        }`}
        onClick={onRecord}
      >
        {label}
      </button>

      {recordingNow ? (
        <div className="mt-3">
          <div
            aria-hidden="true"
            className="bg-fl-surface-2 border-fl-border flex h-10 items-end gap-[2px] border p-1"
            data-testid="take-studio-meter"
          >
            {bars.map((height, index) => (
              <span
                key={index}
                className="bg-fl-accent w-full"
                style={{ height: `${Math.max(4, Math.round(height * 100))}%` }}
              />
            ))}
          </div>
          <p className="text-fl-caption text-fl-muted-2 mt-2" role="status">
            Gravando… {seconds(recording?.durationMs ?? 0)} s de{' '}
            {MAX_TAKE_SECONDS} s. Toque no botão para parar e avaliar.
          </p>
        </div>
      ) : null}

      {evaluating ? (
        <p className="text-fl-caption text-fl-muted-2 mt-2" role="status">
          Reavaliando o take com o CAPT síncrono…
        </p>
      ) : null}
    </div>
  )
}
