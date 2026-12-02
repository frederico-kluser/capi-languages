'use client'

import { useCallback, useEffect } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import { usePronounce, type PronounceController } from './usePronounce'
import type {
  PronounceHint,
  PronouncePort,
  PronounceResult,
  PronounceVerdict,
  RecorderFactory,
} from './types'

/**
 * Optional step 3 of the word round (ROADMAP §4.5, T7 T6.5): after the
 * translation step the learner **says the word** and the scripted CAPT of T5.1
 * shows the expected vs heard IPA plus the PB→EN hint. The note is indicative:
 * it never reschedules the FSRS preset `words` (ADR-012).
 *
 * Mobile-first and keyboard-friendly: `r` records/stops, `Enter` continues, every
 * control is a real button that also works by touch. The component is a pure
 * seam — the recorder and the API are ports, and `enabled=false` removes the step
 * entirely (the flag `word_game.pronunciation.enabled`).
 */

const VERDICT_LABELS: Record<PronounceVerdict, string> = {
  clear: 'Claro',
  attention: 'Precisa de atenção',
  unmeasured: 'Não medido',
}

const INDICATIVE_NOTE =
  'Nota indicativa: não altera o agendamento (FSRS) até a precisão por palavra do golden set atingir o limiar (ADR-012).'

const MIC_STATUS: Record<string, string> = {
  requesting: 'Pedindo acesso ao microfone…',
  recording: 'Gravando… toque em "Parar e avaliar".',
  submitting: 'Avaliando a pronúncia…',
}

export function verdictLabel(verdict: PronounceVerdict): string {
  return VERDICT_LABELS[verdict] ?? VERDICT_LABELS.unmeasured
}

export function formatAccuracy(score: number | null | undefined): string {
  if (score === null || score === undefined || !Number.isFinite(score)) return '—'
  return `${Math.round(score)}/100`
}

export function formatIpa(ipa: string | null | undefined): string {
  return typeof ipa === 'string' && ipa.trim() ? ipa : '—'
}

export function hintLine(hint: PronounceHint): string {
  const parts = [hint.labelPt || hint.taxonomy]
  if (hint.tipPt) parts.push(hint.tipPt)
  const pair = `${formatIpa(hint.expectedIpa)} → ${formatIpa(hint.heardIpa)}`
  return `${parts.join(': ')} (${pair})`
}

export interface PronounceStepProps {
  sessionId: string
  wordId: string
  term: string
  port?: PronouncePort
  recorderFactory?: RecorderFactory
  /** Flag gate: false removes the step without touching the rest of the game. */
  enabled?: boolean
  onSkip?: () => void
  onDone?: (result: PronounceResult) => void
  /** Injectable controller for integration tests of the surrounding screen. */
  controller?: PronounceController
}

export function PronounceStep({
  sessionId,
  wordId,
  term,
  port,
  recorderFactory,
  enabled = true,
  onSkip,
  onDone,
  controller,
}: PronounceStepProps) {
  const local = usePronounce({ sessionId, wordId, port, recorderFactory })
  const { state, record, stop, reset } = controller ?? local
  const result = state.result

  const continueAfterResult = useCallback(() => {
    if (result) onDone?.(result)
    else onSkip?.()
  }, [onDone, onSkip, result])

  const skip = useCallback(() => {
    reset()
    onSkip?.()
  }, [onSkip, reset])

  const toggle = useCallback(() => {
    if (state.status === 'recording') void stop()
    else if (state.status === 'idle' || state.status === 'error') void record()
  }, [record, state.status, stop])

  useEffect(() => {
    if (!enabled) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.repeat) return
      const target = event.target as HTMLElement | null
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.isContentEditable)
      ) {
        return
      }
      if (event.key === 'r' || event.key === 'R') {
        event.preventDefault()
        toggle()
        return
      }
      if (event.key === 'Enter' && state.status === 'done') {
        event.preventDefault()
        continueAfterResult()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [continueAfterResult, enabled, state.status, toggle])

  if (!enabled) return null

  return (
    <section
      className="border-fl-border space-y-3 border-t pt-4"
      aria-label="Pronúncia da palavra (opcional)"
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Etapa 3 · fale a palavra (opcional)
        </span>
        <span className="text-fl-caption text-fl-muted-2 font-mono">
          microfone
        </span>
      </div>

      <p className="text-fl-body">
        <TargetLanguageText languageCode="en-GB" className="font-sans text-xl">
          {term}
        </TargetLanguageText>
        {result?.expectedIpa ? (
          <span className="text-fl-caption text-fl-muted-2 font-code ml-2">
            {result.expectedIpa}
          </span>
        ) : null}
      </p>

      <p className="text-fl-caption text-fl-muted-2">
        {result?.ratingNote || INDICATIVE_NOTE}
      </p>

      {MIC_STATUS[state.status] ? (
        <p
          className="text-fl-caption text-fl-muted-2 font-mono"
          role="status"
          data-testid="pronounce-status"
        >
          {MIC_STATUS[state.status]}
        </p>
      ) : null}

      {state.error ? (
        <p role="alert" className="text-fl-caption text-fl-error">
          {state.error}
        </p>
      ) : null}

      {result ? (
        <div
          className="border-fl-border space-y-2 border p-3"
          role="status"
          data-testid="pronounce-result"
        >
          <p className="text-fl-body font-mono">
            {verdictLabel(result.verdict)} ·{' '}
            <span data-testid="pronounce-accuracy">
              {formatAccuracy(result.accuracyScore)}
            </span>
            {result.indicative ? (
              <span className="text-fl-caption text-fl-muted-2 ml-2">
                indicativa
              </span>
            ) : null}
          </p>
          <dl className="text-fl-caption text-fl-muted-2 grid gap-1 font-mono sm:grid-cols-2">
            <div>
              <dt className="inline">Esperado: </dt>
              <dd className="inline" data-testid="expected-ipa">
                {formatIpa(result.expectedIpa)}
              </dd>
            </div>
            <div>
              <dt className="inline">Ouvido: </dt>
              <dd className="inline" data-testid="heard-ipa">
                {formatIpa(result.heardIpa)}
              </dd>
            </div>
          </dl>
          {result.hints.length > 0 ? (
            <ul className="text-fl-caption text-fl-muted-2 space-y-1">
              {result.hints.map((hint) => (
                <li key={`${hint.taxonomy}-${hint.rule}`}>{hintLine(hint)}</li>
              ))}
            </ul>
          ) : null}
          {result.practiceActivity ? (
            <p className="text-fl-caption text-fl-muted-2">
              Prática sugerida: {result.practiceActivity.title} —{' '}
              {result.practiceActivity.whyPt}
            </p>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="border-fl-border bg-fl-surface-2 w-full px-4 py-2 font-mono text-xs tracking-widest uppercase sm:w-auto"
              onClick={reset}
            >
              Repetir
            </button>
            <button
              type="button"
              className="border-fl-border bg-fl-surface-2 w-full px-4 py-2 font-mono text-xs tracking-widest uppercase sm:w-auto"
              onClick={continueAfterResult}
            >
              Continuar
            </button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="border-fl-border bg-fl-surface-2 w-full touch-manipulation px-4 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-50 sm:w-auto"
            onClick={() => void record()}
            disabled={state.status !== 'idle' && state.status !== 'error'}
            aria-label="Gravar a palavra"
          >
            Gravar a palavra
          </button>
          <button
            type="button"
            className="border-fl-border bg-fl-surface-2 w-full touch-manipulation px-4 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-50 sm:w-auto"
            onClick={() => void stop()}
            disabled={state.status !== 'recording'}
            aria-label="Parar e avaliar"
          >
            Parar e avaliar
          </button>
          <button
            type="button"
            className="border-fl-border text-fl-muted-2 w-full px-4 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-50 sm:ml-auto sm:w-auto"
            onClick={skip}
            disabled={state.status === 'submitting'}
          >
            Pular
          </button>
        </div>
      )}
    </section>
  )
}

export default PronounceStep
