'use client'

import { TargetLanguageText } from '@/components/TargetLanguageText'
import { AuditedSentence } from './AuditedSentence'
import { GuideBar } from './GuideBar'
import { HistoryPanel } from './HistoryPanel'
import { RegisterSelector } from './RegisterSelector'
import { TakeRecorderButton } from './TakeRecorderButton'
import { TakeScore } from './TakeScore'
import { useTakeStudio, type TakeStudioPorts } from './useTakeStudio'
import type { StudioRegister } from './types'
import {
  REGISTER_LABEL_PT,
  currentTake,
  displayedSentence,
  fatigueNotice,
  formatScore,
  guideClips,
  guideSpeeds,
  selectorVariants,
  targetNotice,
} from './view'

/**
 * "Estúdio de Takes" — the retraining loop of the oral cycle (ROADMAP §7 T6.1).
 *
 * Adapted from the Take Studio of SpeaKoach (MIT; see THIRD_PARTY_NOTICES.txt):
 * the interaction pattern (audited sentence with per-word marks, IPA tooltip, take
 * badge, "Gravar novo take") is transplanted, but the shell was rewritten for
 * Next.js 16 / React 19 and the `fl-*` tokens, the thresholds were re-derived from
 * the ROADMAP bands (amber 70–79, red < 70), and the data comes from our own
 * `acoustic_evidence` (T5.1) instead of the donor's local CAPT.
 *
 * The studio:
 *
 * - renders the audited sentence with amber/red underlines and the expected vs
 *   heard IPA + PB→EN tip of the taxonomy (criterion 1);
 * - offers the three registers, the guide audio at 0,75x/1,0x/1,15x and the
 *   "Gravar novo take" button that re-evaluates synchronously (criterion 2);
 * - keeps the take history with the best score and promotes 0,75x → 1,0x at ≥ 80
 *   (criterion 3);
 * - warns about fatigue and refuses a new take after the 5–8 repetition cap
 *   (criterion 4).
 *
 * Opening it from the review queue on Again/Hard is the {@link shouldOpenTakeStudio}
 * seam (`review-seam.ts`); T4.3 is not modified by this component.
 */

export interface TakeStudioProps {
  /** Spoken card to rehearse (`ep.spoken_cards.id`). */
  cardId: string
  /** Register to open on; defaults to the register of the latest take. */
  initialRegister?: StudioRegister
  languageCode?: string
  ports?: TakeStudioPorts
  onClose?: () => void
  className?: string
}

function latencyText(milliseconds: number): string {
  const seconds = Math.round(milliseconds / 100) / 10
  return `${String(seconds).replace('.', ',')} s`
}

export function TakeStudio({
  cardId,
  initialRegister,
  languageCode = 'en-GB',
  ports,
  onClose,
  className = '',
}: TakeStudioProps) {
  const controller = useTakeStudio(cardId, { initialRegister, ports })
  const { state } = controller
  const studio = state.studio

  if (state.phase === 'loading' && !studio) {
    return (
      <section
        className={`border-fl-border bg-fl-surface border p-6 ${className}`}
        aria-busy="true"
        aria-label="Estúdio de Takes"
      >
        <p className="text-fl-caption text-fl-muted-2">
          Abrindo o estúdio de takes…
        </p>
      </section>
    )
  }

  if (!studio || !controller.progression || !controller.history) {
    return (
      <section
        className={`border-fl-border bg-fl-surface border p-6 ${className}`}
        aria-label="Estúdio de Takes"
      >
        <p className="text-fl-caption text-fl-error" role="alert">
          {state.error ?? 'Não foi possível abrir o estúdio de takes.'}
        </p>
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface mt-3 min-h-12 px-4 py-3 font-mono text-xs tracking-widest uppercase"
          onClick={() => void controller.refresh()}
        >
          Tentar de novo
        </button>
      </section>
    )
  }

  const progression = controller.progression
  const history = controller.history
  const variants = selectorVariants(studio)
  const displayed = displayedSentence(studio, state.evaluation, state.register)
  const take = currentTake(studio, state.evaluation)
  const clips = guideClips(studio, state.register)
  const speeds = guideSpeeds(studio, state.register)
  const selectedSpeed = speeds.includes(state.speed)
    ? state.speed
    : (speeds[0] ?? state.speed)
  const fatigue = fatigueNotice(progression)
  const target = targetNotice(progression)
  const busy = state.phase === 'evaluating'
  const recording = state.phase === 'recording'
  const phase =
    state.phase === 'recording'
      ? 'recording'
      : state.phase === 'evaluating'
        ? 'evaluating'
        : 'ready'

  return (
    <div
      className={`space-y-4 ${className}`}
      role="region"
      aria-label="Estúdio de Takes"
    >
      <header className="border-fl-border bg-fl-surface border p-4 sm:p-6">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
            Estúdio de Takes
          </h2>
          <div className="flex items-center gap-2">
            <span className="text-fl-hint text-fl-muted-3 font-mono">
              {progression.reps}/{progression.maxReps} repetições neste trecho
            </span>
            {onClose ? (
              <button
                type="button"
                className="border-fl-border hover:bg-fl-surface-2 min-h-10 border px-3 py-1 font-mono text-xs tracking-widest uppercase"
                onClick={onClose}
                aria-label="Fechar o estúdio de takes"
              >
                Fechar
              </button>
            ) : null}
          </div>
        </div>
        <p className="text-fl-fg mt-3 text-base leading-relaxed">
          {studio.card.promptCue}
        </p>
        <p className="text-fl-caption text-fl-muted-2 mt-2">
          <span className="font-mono tracking-widest uppercase">
            Frase-alvo:{' '}
          </span>
          <TargetLanguageText languageCode={languageCode}>
            {studio.card.targetSentence}
          </TargetLanguageText>
          {studio.card.targetIpa ? (
            <span className="text-fl-muted-2 font-code">
              {' '}
              · /{studio.card.targetIpa}/
            </span>
          ) : null}
        </p>
        {studio.card.pbTrapTip ? (
          <p className="text-fl-caption text-fl-muted-2 mt-1">
            {studio.card.pbTrapTip}
          </p>
        ) : null}
      </header>

      <RegisterSelector
        variants={variants}
        selected={state.register}
        onSelect={controller.selectRegister}
        disabled={busy || recording}
        languageCode={languageCode}
      />

      <GuideBar
        clips={clips}
        selectedSpeed={state.speed}
        playingUrl={state.playingUrl}
        onSelectSpeed={controller.selectSpeed}
        onPlay={(url) => void controller.playGuide(url)}
        disabled={busy}
      />

      <section
        className="border-fl-border bg-fl-surface border p-4 sm:p-6"
        aria-label="Frase auditada"
      >
        <header className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
            {REGISTER_LABEL_PT[displayed.register] ?? displayed.register}
          </h3>
          <span className="text-fl-hint text-fl-muted-3 font-mono">
            {displayed.audit
              ? 'última avaliação'
              : 'ainda sem take neste registro'}
          </span>
        </header>

        {displayed.audit ? (
          <div className="mt-2">
            <AuditedSentence
              sentence={displayed.text}
              words={displayed.audit.words}
              languageCode={languageCode}
            />
            <div className="mt-3 flex flex-wrap items-center gap-3">
              <TakeScore
                score={displayed.audit.overall.accuracyScore}
                label="acurácia"
              />
              {displayed.audit.overall.fluencyScore !== null ? (
                <span className="text-fl-caption text-fl-muted-2 font-code">
                  fluência {formatScore(displayed.audit.overall.fluencyScore)}
                </span>
              ) : null}
              {displayed.audit.overall.prosodyScore !== null ? (
                <span className="text-fl-caption text-fl-muted-2 font-code">
                  prosódia {formatScore(displayed.audit.overall.prosodyScore)}
                </span>
              ) : null}
            </div>
            {displayed.audit.tips.length > 0 ? (
              <ul className="text-fl-caption text-fl-muted-0 mt-3 space-y-1">
                {displayed.audit.tips.map((tip) => (
                  <li key={tip}>{tip}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : (
          <div className="mt-2">
            <p className="text-fl-fg text-lg leading-relaxed sm:text-2xl">
              <TargetLanguageText languageCode={languageCode}>
                {displayed.text}
              </TargetLanguageText>
            </p>
            <p className="text-fl-caption text-fl-muted-2 mt-2">
              Grave um take neste registro para ver a frase auditada palavra por
              palavra.
            </p>
          </div>
        )}
      </section>

      {state.error ? (
        <div
          className="border-fl-border bg-fl-surface border p-3"
          role="alert"
          aria-label="Erro no estúdio de takes"
        >
          <p className="text-fl-caption text-fl-error">{state.error}</p>
          {state.canRetry ? (
            <button
              type="button"
              className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface mt-2 min-h-10 border px-3 py-1 font-mono text-xs tracking-widest uppercase"
              onClick={() => void controller.retry()}
            >
              Reavaliar o mesmo take
            </button>
          ) : null}
        </div>
      ) : null}

      {state.notice ? (
        <p className="text-fl-caption text-fl-muted-0" role="status">
          {state.notice}
        </p>
      ) : null}

      {fatigue ? (
        <p className="text-fl-caption text-fl-warning" role="status">
          {fatigue}
        </p>
      ) : null}

      {target ? (
        <p className="text-fl-caption text-fl-accent" role="status">
          {target}
        </p>
      ) : null}

      <section
        className="border-fl-border bg-fl-surface border p-4 sm:p-6"
        aria-label="Gravar take"
      >
        <TakeRecorderButton
          phase={phase}
          recording={state.recording}
          disabled={!progression.canTakeMore || busy}
          onRecord={() => void controller.record()}
        />
        <p className="text-fl-hint text-fl-muted-3 mt-2">
          Guia em {String(selectedSpeed).replace('.', ',')}x · o take é
          reavaliado no CAPT síncrono em menos de 2 s.
        </p>
      </section>

      {take ? (
        <section
          className="border-fl-border bg-fl-surface border p-3 sm:p-4"
          aria-label="Último take"
        >
          <div className="flex flex-wrap items-center gap-3">
            <TakeScore
              score={take.score}
              bestScore={history.bestScore}
              label="último take"
            />
            {take.isBest ? (
              <span className="text-fl-accent font-mono text-xs tracking-widest uppercase">
                melhor nota
              </span>
            ) : null}
            {take.targetReached ? (
              <span className="text-fl-accent font-mono text-xs tracking-widest uppercase">
                alvo atingido
              </span>
            ) : null}
          </div>
          <p className="text-fl-caption text-fl-muted-2 mt-2">
            Take {history.count} ·{' '}
            {take.requests === 1
              ? '1 requisição'
              : `${take.requests} requisições`}{' '}
            · reavaliado em {latencyText(take.latencyMs)}
            {take.guideSpeed !== state.speed
              ? ` · gravado em ${String(take.guideSpeed).replace('.', ',')}x`
              : ''}
          </p>
          {take.audioUrl ? (
            <a
              href={take.audioUrl}
              target="_blank"
              rel="noreferrer"
              className="border-fl-border text-fl-caption hover:bg-fl-surface-2 mt-2 inline-flex min-h-10 items-center border px-3 py-1 font-mono tracking-widest uppercase"
            >
              Ouvir sua gravação
            </a>
          ) : null}
        </section>
      ) : null}

      <HistoryPanel history={history} />

      <p className="text-fl-hint text-fl-muted-3 font-mono">
        {progression.targetReached
          ? `Alvo de ${formatScore(progression.targetScore)} atingido — a próxima frase pode subir de velocidade.`
          : `Alvo: ${formatScore(progression.targetScore)} · progressão automática 0,75x → 1,0x · ${progression.minReps}–${progression.maxReps} repetições por trecho.`}
      </p>
    </div>
  )
}

export default TakeStudio
