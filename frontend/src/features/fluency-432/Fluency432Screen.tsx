'use client'

import { MetricsTable } from './MetricsTable'
import { RoundTimer } from './RoundTimer'
import { RubricForm } from './RubricForm'
import { SetupForm } from './SetupForm'
import { rubricMean, type RoundMetrics } from './contract'
import { CORRECTIONS_MAX, MODE_LABEL_PT, RUBRIC_CRITERIA } from './protocol'
import { useFluency432, type Fluency432Ports } from './useFluency432'

/**
 * The modified 4/3/2 screen (ROADMAP §3.2 `frontend/src/features/fluency-432/`,
 * §7 T5.3). Mobile-first: one column, the timer is the biggest thing on screen
 * while the learner speaks, and the metrics/comparison are a compact table.
 *
 * It can run two ways:
 *
 * - connected: `createSession` asks the backend for a `four_three_two` room and
 *   the metrics arrive on the room data channel (`subscribeRounds`);
 * - guided: without a room (tests, or LiveKit not configured) the same protocol
 *   runs from the display timer and the rows stay "aguardando verbatim" instead of
 *   inventing numbers.
 */

export interface Fluency432ScreenProps {
  ports?: Fluency432Ports
  /** Rounds already measured (the report or a test can hand them in). */
  initialRounds?: readonly RoundMetrics[]
}

function correctionKey(index: number, quote: string): string {
  return `${index}:${quote}`
}

export function Fluency432Screen({ ports, initialRounds }: Fluency432ScreenProps) {
  const resolvedPorts: Fluency432Ports = {
    ...ports,
    rounds: initialRounds ?? ports?.rounds,
  }
  const controller = useFluency432(resolvedPorts)
  const { state } = controller
  const assessmentMean = state.assessment ? rubricMean(state.assessment) : null

  return (
    <div className="mx-auto max-w-2xl space-y-6 p-4 sm:p-6">
      <header className="space-y-1">
        <h1 className="text-fl-fg text-xl font-semibold">4/3/2 modificado</h1>
        <p className="text-fl-caption text-fl-muted-2">
          {MODE_LABEL_PT[state.mode]} · tema intercalado → 3–5 chunks → três entregas
          temporizadas → autoavaliação. As correções entre as rodadas vêm do verbatim do turno
          gravado, nunca do STT do diálogo.
        </p>
      </header>

      {state.error ? (
        <p role="alert" className="text-fl-caption text-fl-error-fg">
          {state.error}
        </p>
      ) : null}
      {state.notice ? (
        <p role="status" className="text-fl-caption text-fl-muted-2">
          {state.notice}
        </p>
      ) : null}

      {state.phase === 'setup' ? (
        <>
          <SetupForm
            mode={state.mode}
            engine={state.engine}
            onMode={controller.selectMode}
            onEngine={controller.selectEngine}
            onStart={(plan) => {
              void controller.start(plan)
            }}
          />
          <MetricsTable rounds={state.metrics} mode={state.mode} />
        </>
      ) : null}

      {state.phase === 'running' ? (
        <>
          <RoundTimer
            mode={state.mode}
            round={state.round}
            elapsedS={state.elapsedS}
            remainingS={state.remainingS}
            signal={state.signal}
            angle={state.plan?.angles[state.round - 1]}
          />
          <p className="text-fl-caption text-fl-muted-2">
            Recorte da entrega: {state.plan?.angles[state.round - 1] || '—'} · ouvinte{' '}
            {state.round}
          </p>
          <button
            type="button"
            onClick={controller.finishRound}
            className="border-fl-border text-fl-caption text-fl-fg-2 border px-4 py-2"
          >
            Encerrar rodada agora
          </button>
          <MetricsTable rounds={state.metrics} mode={state.mode} />
        </>
      ) : null}

      {state.phase === 'corrections' ? (
        <section className="space-y-3" aria-label="Feedback entre as rodadas">
          <h2 className="text-fl-fg text-lg font-semibold">Feedback entre a rodada 1 e a 2</h2>
          <p className="text-fl-caption text-fl-muted-2">
            No máximo {CORRECTIONS_MAX} correções, sempre por prompt de autorreparo e tiradas do
            verbatim da rodada 1. Mais que isso vira aula no meio da tarefa e derruba a fluência
            da rodada 3.
          </p>
          {state.corrections.length === 0 ? (
            <p className="text-fl-caption text-fl-muted-2">
              Sem correções recebidas do verbatim ({state.correctionsSkipped ? 'verbatim pendente' : 'aguardando o worker'}).
              A rodada 2 pode começar; a evidência chega depois.
            </p>
          ) : (
            <ul className="space-y-3">
              {state.corrections.map((correction, index) => (
                <li
                  key={correctionKey(index, correction.quote)}
                  className="border-fl-border border-l-2 pl-3"
                >
                  <blockquote className="text-fl-caption text-fl-fg-2">
                    “{correction.quote}”
                  </blockquote>
                  <p className="text-fl-caption text-fl-fg mt-1">{correction.question}</p>
                  {correction.taxonomy ? (
                    <p className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                      {correction.taxonomy}
                    </p>
                  ) : null}
                </li>
              ))}
            </ul>
          )}
          <button
            type="button"
            onClick={controller.continueAfterCorrections}
            className="bg-fl-accent text-fl-accent-fg text-fl-caption px-4 py-2"
          >
            Começar rodada 2
          </button>
        </section>
      ) : null}

      {state.phase === 'ready' ? (
        <section className="space-y-3" aria-label="Transição para a rodada 3">
          <h2 className="text-fl-fg text-lg font-semibold">Rodada 2 concluída</h2>
          <p className="text-fl-caption text-fl-muted-2">
            O protocolo não tem feedback entre a rodada 2 e a 3: a próxima entrega mede a
            fluência sem aula no meio.
          </p>
          <button
            type="button"
            onClick={controller.startRound3}
            className="bg-fl-accent text-fl-accent-fg text-fl-caption px-4 py-2"
          >
            Começar rodada 3
          </button>
          <MetricsTable rounds={state.metrics} mode={state.mode} />
        </section>
      ) : null}

      {state.phase === 'self_assessment' ? (
        <>
          <h2 className="text-fl-fg text-lg font-semibold">Autoavaliação</h2>
          <RubricForm onSubmit={controller.submitAssessment} />
          <MetricsTable rounds={state.metrics} mode={state.mode} />
        </>
      ) : null}

      {state.phase === 'summary' ? (
        <section className="space-y-4" aria-label="Resumo da sessão">
          <h2 className="text-fl-fg text-lg font-semibold">Resumo</h2>
          <p className="text-fl-caption text-fl-muted-2">
            Protocolo {MODE_LABEL_PT[state.mode]} · tema: {state.plan?.topic || '—'} · chunks
            preparados: {state.plan?.chunks.length ?? 0}.
          </p>
          <MetricsTable rounds={state.metrics} mode={state.mode} title="Métricas e comparação" />
          {state.assessment ? (
            <div className="space-y-1">
              <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
                Rubrica (média {assessmentMean ?? '—'})
              </h3>
              <ul className="space-y-1">
                {RUBRIC_CRITERIA.map((criterion) => (
                  <li
                    key={criterion.id}
                    className="text-fl-caption text-fl-fg-2 flex flex-wrap justify-between gap-2"
                  >
                    <span>{criterion.labelPt}</span>
                    <span className="font-code">{state.assessment?.[criterion.id]}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          <p className="text-fl-caption text-fl-muted-2">
            As atividades de acompanhamento são criadas pelo sintetizador de insights a partir de
            session.ended (T3.5/T7.1); a sessão de voz encerra com o tipo four_three_two.
          </p>
          <button
            type="button"
            onClick={controller.reset}
            className="border-fl-border text-fl-caption text-fl-fg-2 border px-4 py-2"
          >
            Nova sessão
          </button>
        </section>
      ) : null}
    </div>
  )
}

export default Fluency432Screen
