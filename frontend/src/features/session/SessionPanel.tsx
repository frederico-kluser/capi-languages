'use client'

import { useMemo, useState } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import type { PersonaOption, ScenarioOption } from './content'
import { useLiveKitSession, type VoiceSessionPorts } from './useLiveKitSession'
import type { VoiceEngine } from './livekit'

/**
 * Session panel of the voice feature (ROADMAP T3.3, §3.2).
 *
 * Persona, scenario and engine selectors plus the session lifecycle buttons. The
 * options come from `content/personas.yaml` and `content/scenarios/pragmatics.yaml`
 * (parsed by `./content`), the engine switch is A (cascade, T3.3) or B
 * (full-duplex, a stub until T4.1) and the connection is driven by
 * `useLiveKitSession`, whose ports are injected in tests.
 *
 * The learner-facing copy is Portuguese; learned-language content (the persona
 * name and its opening line) goes through `TargetLanguageText`, per the project's
 * visual conventions. Nothing here talks to a provider: the backend owns the
 * token and the engine.
 */

export interface SessionPanelProps {
  personas: PersonaOption[]
  scenarios: ScenarioOption[]
  ports?: VoiceSessionPorts
  /** Called once a room is live, so the page can mount its own audio element. */
  onStarted?: (sessionId: string) => void
  onEnded?: () => void
}

const STATUS_LABEL: Record<string, string> = {
  idle: 'Pronto',
  requesting: 'Criando a sessão…',
  connecting: 'Entrando na sala…',
  live: 'Ao vivo',
  ending: 'Encerrando…',
  ended: 'Encerrada',
  error: 'Erro',
}

const MICROPHONE_LABEL = (enabled: boolean) => (enabled ? 'Microfone ligado' : 'Microfone desligado')

export function SessionPanel({
  personas,
  scenarios,
  ports,
  onStarted,
  onEnded,
}: SessionPanelProps) {
  const { state, start, end, toggleMicrophone, selectEngine, interrupt } = useLiveKitSession(ports)
  const [personaId, setPersonaId] = useState(personas[0]?.id ?? '')
  const [scenarioId, setScenarioId] = useState(scenarios[0]?.id ?? '')

  const persona = useMemo(
    () => personas.find((item) => item.id === personaId) ?? null,
    [personaId, personas]
  )
  const scenario = useMemo(
    () => scenarios.find((item) => item.id === scenarioId) ?? null,
    [scenarioId, scenarios]
  )

  const busy = state.status === 'requesting' || state.status === 'connecting'
  const live = state.status === 'live'

  return (
    <section className="border-fl-border bg-fl-surface border p-6" aria-label="Sessão de voz">
      <header className="border-fl-border mb-4 flex items-center gap-2 border-b pb-4">
        <span className="text-fl-label text-fl-muted-2">●</span>
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Sessão de voz
        </span>
        <span className="text-fl-label text-fl-muted-2 ml-auto font-mono uppercase">
          {STATUS_LABEL[state.status] ?? state.status}
        </span>
      </header>

      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-2">
          <label
            className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase"
            htmlFor="session-persona"
          >
            Persona
          </label>
          <select
            id="session-persona"
            className="border-fl-border bg-fl-surface-2 w-full border px-3 py-2"
            value={personaId}
            onChange={(event) => setPersonaId(event.target.value)}
            disabled={busy || live}
          >
            {personas.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
          {persona ? (
            <p className="text-fl-caption text-fl-muted-2">
              <TargetLanguageText languageCode="en-US" className="font-sans">
                {persona.name}
              </TargetLanguageText>{' '}
              — {persona.rolePt}
            </p>
          ) : null}
        </div>

        <div className="space-y-2">
          <label
            className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase"
            htmlFor="session-scenario"
          >
            Cenário
          </label>
          <select
            id="session-scenario"
            className="border-fl-border bg-fl-surface-2 w-full border px-3 py-2"
            value={scenarioId}
            onChange={(event) => setScenarioId(event.target.value)}
            disabled={busy || live}
          >
            {scenarios.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
          {scenario ? (
            <p className="text-fl-caption text-fl-muted-2">
              {scenario.situationPt || scenario.title}
              {scenario.speechAct ? ` · ${scenario.speechAct}` : ''}
            </p>
          ) : null}
        </div>
      </div>

      <fieldset className="mt-4" disabled={busy || live}>
        <legend className="text-fl-label text-fl-muted-2 mb-2 font-mono tracking-widest uppercase">
          Motor
        </legend>
        <div className="flex flex-wrap gap-4">
          {(
            [
              ['cascade', 'A · cascata (STT → LLM → TTS)'],
              ['realtime', 'B · full-duplex (T4.1)'],
            ] as Array<[VoiceEngine, string]>
          ).map(([value, label]) => (
            <label key={value} className="text-fl-caption flex items-center gap-2">
              <input
                type="radio"
                name="session-engine"
                value={value}
                checked={state.engine === value}
                onChange={() => selectEngine(value)}
              />
              {label}
            </label>
          ))}
        </div>
      </fieldset>

      {state.notice ? (
        <p className="text-fl-caption text-fl-warning mt-3" role="status">
          {state.notice}
        </p>
      ) : null}

      <div className="mt-5 flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface px-4 py-2 font-mono text-xs uppercase tracking-widest disabled:opacity-50"
          onClick={() => {
            void start({ persona: personaId || null, scenario: scenarioId || null }).then(() => {
              onStarted?.(state.session?.sessionId ?? '')
            })
          }}
          disabled={busy || live || !personaId}
        >
          Iniciar
        </button>
        <button
          type="button"
          className="border-fl-border bg-fl-surface hover:bg-fl-surface-2 px-4 py-2 font-mono text-xs uppercase tracking-widest disabled:opacity-50"
          onClick={() => {
            void end().then(() => onEnded?.())
          }}
          disabled={!live}
        >
          Encerrar
        </button>
        <button
          type="button"
          className="border-fl-border px-4 py-2 font-mono text-xs uppercase tracking-widest disabled:opacity-50"
          onClick={() => void toggleMicrophone()}
          disabled={!live}
          aria-pressed={state.microphone}
        >
          {MICROPHONE_LABEL(state.microphone)}
        </button>
        <button
          type="button"
          className="border-fl-border px-4 py-2 font-mono text-xs uppercase tracking-widest disabled:opacity-50"
          onClick={interrupt}
          disabled={!live}
        >
          Interromper
        </button>
      </div>

      {state.error ? (
        <p className="text-fl-caption text-fl-error mt-3" role="alert">
          {state.error}
        </p>
      ) : null}
      {state.session ? (
        <p className="text-fl-caption text-fl-muted-2 mt-3">
          Sala <span className="font-code">{state.session.room}</span> ·{' '}
          {state.session.dispatched ? 'agente despachado' : 'agente por regra de dispatch'}
        </p>
      ) : null}
    </section>
  )
}

export default SessionPanel
