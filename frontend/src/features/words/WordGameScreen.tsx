'use client'

import { useCallback, useEffect, useMemo } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import {
  modeDurationS,
  useWordGame,
  type WordGameController,
  type WordGamePorts,
} from './useWordGame'
import { PronounceStep } from './game/pronounce'
import type { PronouncePort, RecorderFactory } from './game/pronounce'
import type { GameMode, GameStep, Round } from './api'

/**
 * Game screen of the vocabulary minigame (ROADMAP §4.5, T4.6).
 *
 * Step 1 plays the word with a randomly drawn voice and shows four written
 * options; step 2 shows the word and asks for the Portuguese translation. The
 * clock is always visible, `espaço` repeats the audio, `0,75x` replays it slower,
 * `1–4` pick an option and `enter` continues — and every control also works by
 * touch, because the screen is mobile-first.
 *
 * The feedback is **factual** (§4.5): right or wrong, the reaction time, the right
 * answer with its IPA/translation/example and how many words the error waits for.
 * No generic praise.
 *
 * The pronunciation step of §4.5 step 3 is the optional upgrade of T6.5 and only
 * exists when both the screen flag (`pronunciationEnabled`, the canonical
 * `word_game.pronunciation.enabled`) and the round payload announce it. It comes
 * **after** the translation step, is always skippable, and its note is
 * indicative (ADR-012): the rest of the game is untouched when the flag is off.
 */

export const DEFAULT_MODES: GameMode[] = [
  'endless',
  'time_attack_60',
  'time_attack_120',
]

const MODE_LABELS: Record<GameMode, string> = {
  endless: 'Infinito',
  time_attack_60: 'Contra o relógio · 60 s',
  time_attack_120: 'Contra o relógio · 120 s',
}

const QUEUE_NOTE: Partial<Record<Round['queue'], string>> = {
  error: 'voltou de um erro',
  due: 'vencida',
  new: 'nova',
  free: 'prática livre',
}

export function formatClock(milliseconds: number): string {
  const total = Math.max(0, Math.round(milliseconds / 1000))
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
}

export function formatSeconds(rtMs: number | null | undefined): string {
  if (rtMs === null || rtMs === undefined || !Number.isFinite(rtMs)) return '—'
  return `${(rtMs / 1000).toFixed(2).replace('.', ',')} s`
}

export interface WordGameScreenProps {
  ports?: WordGamePorts
  controller?: WordGameController
  modes?: GameMode[]
  /** §4.5 step 3 — T6.5 owns it; false removes the step entirely. */
  pronunciationEnabled?: boolean
  /** Test seam of the optional pronunciation step (mic, upload and result). */
  pronouncePort?: PronouncePort
  recorderFactory?: RecorderFactory
}

export function WordGameScreen({
  ports,
  controller,
  modes = DEFAULT_MODES,
  pronunciationEnabled = false,
  pronouncePort,
  recorderFactory,
}: WordGameScreenProps) {
  const local = useWordGame(ports)
  const game = controller ?? local
  const { state, start, answer, next, replay, reportAmbiguous, stop } = game
  const round = state.round
  const step: GameStep = state.step
  const options = useMemo(
    () =>
      round
        ? (round.steps.find((item) => item.step === step)?.options ?? [])
        : [],
    [round, step]
  )
  const playing = state.status === 'listen' || state.status === 'translate'
  const showingFeedback = state.status === 'feedback'
  const showPronounce =
    pronunciationEnabled &&
    showingFeedback &&
    round?.pronunciation.enabled === true &&
    state.feedback?.step === 'translate' &&
    state.feedback.isCorrect
  const duration = modeDurationS(state.mode)

  const choose = useCallback(
    (index: number) => {
      if (!playing) return
      void answer(index)
    },
    [answer, playing]
  )

  const advance = useCallback(() => {
    if (showingFeedback) {
      void next()
      return
    }
    if (state.status === 'idle' || state.status === 'finished')
      void start(state.mode)
  }, [next, showingFeedback, start, state.mode, state.status])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.repeat) return
      if (event.key === ' ') {
        event.preventDefault()
        if (round && (playing || showingFeedback)) void replay()
        return
      }
      if (event.key === 'Enter') {
        // While the optional pronunciation step is on screen, "enter" belongs to
        // it (continue only after the result): the screen must not advance twice.
        if (showPronounce) return
        event.preventDefault()
        advance()
        return
      }
      const digit = Number(event.key)
      if (Number.isInteger(digit) && digit >= 1 && digit <= 4) {
        event.preventDefault()
        choose(digit - 1)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [advance, choose, playing, replay, round, showingFeedback, showPronounce])

  return (
    <section
      className="border-fl-border bg-fl-surface border p-6"
      aria-label="Minigame de palavras"
    >
      <header className="border-fl-border mb-4 flex flex-wrap items-center gap-2 border-b pb-4">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Minigame de palavras
        </span>
        <span
          className="text-fl-label text-fl-muted-2 ml-auto font-mono tabular-nums"
          aria-label={state.remainingMs === null ? 'Cronômetro' : 'Restante'}
        >
          {formatClock(state.remainingMs ?? state.elapsedMs)}
        </span>
      </header>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        {modes.map((mode) => (
          <button
            key={mode}
            type="button"
            className="border-fl-border px-3 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-50"
            aria-pressed={state.mode === mode}
            onClick={() => void start(mode)}
            disabled={state.status === 'starting' || state.status === 'loading'}
          >
            {MODE_LABELS[mode] ?? mode}
          </button>
        ))}
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 ml-auto px-3 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-50"
          onClick={() => void stop()}
          disabled={!state.session || state.status === 'finished'}
        >
          Encerrar
        </button>
      </div>

      <dl className="text-fl-caption text-fl-muted-2 mb-4 flex flex-wrap gap-4 font-mono">
        <div>
          <dt className="inline">palavras </dt>
          <dd className="inline tabular-nums">{state.wordsSeen}</dd>
        </div>
        <div>
          <dt className="inline">certas </dt>
          <dd className="inline tabular-nums">{state.wordsCorrect}</dd>
        </div>
        <div>
          <dt className="inline">sequência </dt>
          <dd className="inline tabular-nums">{state.streak}</dd>
        </div>
        <div>
          <dt className="inline">recorde </dt>
          <dd className="inline tabular-nums">{state.bestStreak}</dd>
        </div>
        <div>
          <dt className="inline">mediana </dt>
          <dd className="inline tabular-nums">
            {formatSeconds(state.medianRtMs)}
          </dd>
        </div>
      </dl>

      {state.error ? (
        <p className="text-fl-caption text-fl-error mb-3" role="alert">
          {state.error}
        </p>
      ) : null}
      {state.notice ? (
        <p className="text-fl-caption text-fl-muted-2 mb-3" role="status">
          {state.notice}
        </p>
      ) : null}
      {state.ambiguous ? (
        <p className="text-fl-caption text-fl-muted-2 mb-3" role="status">
          {state.ambiguous}
        </p>
      ) : null}

      {state.status === 'idle' ? (
        <div className="space-y-2">
          <p className="text-fl-caption text-fl-muted-2">
            Escolha um modo para começar. O tempo de reação conta na nota.
          </p>
          <button
            type="button"
            className="border-fl-border bg-fl-surface-2 px-4 py-2 font-mono text-xs tracking-widest uppercase"
            onClick={() => void start(state.mode)}
          >
            Iniciar
          </button>
        </div>
      ) : null}

      {state.status === 'starting' || state.status === 'loading' ? (
        <p
          className="text-fl-caption text-fl-muted-2 font-mono uppercase"
          role="status"
        >
          Carregando…
        </p>
      ) : null}

      {state.status === 'finished' ? (
        <div className="space-y-1" role="status">
          <p className="text-fl-body">Partida encerrada.</p>
          <p className="text-fl-caption text-fl-muted-2">
            {state.wordsCorrect} de {state.wordsSeen} palavras certas · mediana{' '}
            {formatSeconds(state.medianRtMs)}
          </p>
        </div>
      ) : null}

      {round && (playing || showingFeedback) ? (
        <div className="mt-2 space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-fl-label text-fl-muted-2 font-mono uppercase">
              {step === 'listen'
                ? 'Etapa 1 · ouça e escolha a palavra'
                : 'Etapa 2 · tradução'}
            </span>
            <span className="text-fl-caption text-fl-muted-2 font-mono">
              {QUEUE_NOTE[round.queue] ?? ''}
            </span>
            {duration === null ? null : (
              <span className="text-fl-caption text-fl-muted-2 font-mono">
                modo {duration} s
              </span>
            )}
          </div>

          {step === 'listen' ? (
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="border-fl-border bg-fl-surface-2 px-4 py-2 font-mono text-xs tracking-widest uppercase"
                onClick={() => void replay()}
                aria-label="Ouvir"
              >
                Ouvir
              </button>
              <button
                type="button"
                className="border-fl-border px-4 py-2 font-mono text-xs tracking-widest uppercase"
                onClick={() => void replay(true)}
                aria-label="Ouvir em 0,75x"
              >
                0,75x
              </button>
              <span className="text-fl-caption text-fl-muted-2 font-mono">
                voz {round.audio.accent || round.audio.voice}
              </span>
              <span className="text-fl-caption text-fl-muted-2 font-mono">
                repetições {state.replays}
              </span>
            </div>
          ) : (
            <p className="text-fl-body">
              <TargetLanguageText
                languageCode="en-GB"
                className="font-sans text-xl"
              >
                {state.word?.term ?? ''}
              </TargetLanguageText>
            </p>
          )}

          <ul className="grid gap-2 md:grid-cols-2">
            {options.map((option, index) => (
              <li
                key={`${step}-${option}-${index}`}
                className="flex items-stretch gap-1"
              >
                <button
                  type="button"
                  className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface flex w-full touch-manipulation items-center gap-3 border px-4 py-3 text-left disabled:opacity-50"
                  onClick={() => choose(index)}
                  disabled={!playing}
                >
                  <span
                    className="text-fl-muted-2 font-mono text-xs"
                    aria-hidden="true"
                  >
                    {index + 1}
                  </span>
                  <TargetLanguageText
                    languageCode={step === 'listen' ? 'en-GB' : 'pt-BR'}
                    className="font-sans"
                  >
                    {option}
                  </TargetLanguageText>
                </button>
                <button
                  type="button"
                  className="border-fl-border text-fl-muted-2 px-2 font-mono text-[10px] uppercase"
                  aria-label={`Opção ambígua: ${option}`}
                  onClick={() => void reportAmbiguous(option)}
                  disabled={!playing}
                >
                  !
                </button>
              </li>
            ))}
          </ul>

          {showingFeedback && state.feedback ? (
            <div
              className="border-fl-border space-y-2 border-t pt-4"
              role="status"
            >
              <p className="text-fl-body font-mono">
                {state.feedback.isCorrect ? 'Certo' : 'Errado'} ·{' '}
                <span data-testid="reaction-time">
                  {formatSeconds(state.lastRtMs)}
                </span>
              </p>
              <p className="text-fl-caption text-fl-muted-2">
                Resposta certa: {state.feedback.correctOption}
              </p>
              {state.feedback.word ? (
                <div className="text-fl-caption text-fl-muted-2 space-y-1">
                  <p>
                    <TargetLanguageText
                      languageCode="en-GB"
                      className="font-sans"
                    >
                      {state.feedback.word.term}
                    </TargetLanguageText>
                    {state.feedback.word.ipa
                      ? ` ${state.feedback.word.ipa}`
                      : ''}
                    {state.feedback.word.translationMain
                      ? ` — ${state.feedback.word.translationMain}`
                      : ''}
                  </p>
                  {state.feedback.word.exampleEn ? (
                    <p>
                      <TargetLanguageText
                        languageCode="en-GB"
                        className="font-sans"
                      >
                        {state.feedback.word.exampleEn}
                      </TargetLanguageText>
                      {state.feedback.word.examplePt
                        ? ` — ${state.feedback.word.examplePt}`
                        : ''}
                    </p>
                  ) : null}
                  {state.feedback.word.falseFriendNote ? (
                    <p>{state.feedback.word.falseFriendNote}</p>
                  ) : null}
                </div>
              ) : null}
              {state.feedback.requeueAfter ? (
                <p className="text-fl-caption text-fl-muted-2">
                  Esta palavra volta depois de {state.feedback.requeueAfter}{' '}
                  outras.
                </p>
              ) : null}
              {state.feedback.review ? (
                <p className="text-fl-caption text-fl-muted-2 font-mono">
                  nota {state.feedback.review.entry} · estabilidade{' '}
                  {state.feedback.review.stability === null
                    ? '—'
                    : `${state.feedback.review.stability.toFixed(1)} d`}
                </p>
              ) : null}
              {showPronounce && round ? (
                <PronounceStep
                  sessionId={state.session?.sessionId ?? ''}
                  wordId={round.wordId}
                  term={state.feedback.word?.term ?? state.word?.term ?? ''}
                  port={pronouncePort}
                  recorderFactory={recorderFactory}
                  onSkip={() => void next()}
                  onDone={() => void next()}
                />
              ) : (
                <button
                  type="button"
                  className="border-fl-border bg-fl-surface-2 px-4 py-2 font-mono text-xs tracking-widest uppercase"
                  onClick={() => void next()}
                >
                  Continuar
                </button>
              )}
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}

export default WordGameScreen
