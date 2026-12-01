'use client'

/**
 * Persona and scenario picker for the voice session (ROADMAP §7 T3.1, §3.4).
 *
 * Two questions the learner answers before `POST /api/ext/sessions`: which
 * friction persona to talk to and which pragmatics scenario to play. The
 * backend validates both ids against `content/personas.yaml` and
 * `content/scenarios/pragmatics.yaml` (§7 T3.1), so this component is a pure
 * selector: it renders the catalog it is given and reports the choice.
 *
 * The props are structurally compatible with `PersonaOption`/`ScenarioOption`
 * of `./content` (T3.3's parser of the same two YAML files), so the page can
 * pass `SessionContent` straight through; the optional fields below are extra
 * detail used when the caller has it (friction traits, speech-act label, turn
 * cap). The component stays self-contained (React only: no data fetching, no
 * `next-intl`) because the i18n catalogs belong to the upstream frontend —
 * labels default to pt-BR and the page may override any of them.
 */

import { useId } from 'react'

export type PersonaRegister = 'casual' | 'neutral' | 'formal'

/** One persona (`content/personas.yaml`); compatible with `content.PersonaOption`. */
export interface PersonaPickerPersona {
  id: string
  name: string
  rolePt: string
  register: string
  friction_traits?: readonly string[]
}

/** One scenario; compatible with `content.ScenarioOption`. */
export interface PersonaPickerScenario {
  id: string
  persona: string
  title: string
  speechAct: string
  situationPt: string
  speech_act_label_pt?: string
  turns_max?: number
}

/**
 * The current choice. An empty string means "not chosen": the backend then
 * picks deterministically from the `speech_act` (see `start_session`), which is
 * how a learner who does not care still gets a valid role-play.
 */
export interface PersonaPickerSelection {
  personaId: string
  scenarioId: string
}

export interface PersonaPickerLabels {
  legendPersona: string
  legendScenario: string
  register: Record<PersonaRegister, string>
  freeScenario: string
  emptyPersonas: string
  emptyScenarios: string
  turnsSuffix: string
  hint: string
}

const DEFAULT_LABELS: PersonaPickerLabels = {
  legendPersona: 'Interlocutor',
  legendScenario: 'Cenário',
  register: { casual: 'informal', neutral: 'neutro', formal: 'formal' },
  freeScenario: 'Sem cenário — conversa livre',
  emptyPersonas: 'Nenhum interlocutor disponível.',
  emptyScenarios: 'Nenhum cenário para este interlocutor.',
  turnsSuffix: 'turnos',
  hint: 'O tutor não elogia: ele cobra evidência, aponta no máximo um erro por turno e pede o autorreparo.',
}

export interface PersonaPickerProps {
  personas: readonly PersonaPickerPersona[]
  scenarios: readonly PersonaPickerScenario[]
  selection: PersonaPickerSelection
  onChange: (next: PersonaPickerSelection) => void
  disabled?: boolean
  labels?: Partial<PersonaPickerLabels>
}

function optionClass(selected: boolean, disabled: boolean): string {
  const base =
    'block cursor-pointer border px-3 py-2.5 transition-colors focus-within:border-fl-accent'
  if (disabled) {
    return `${base} border-fl-border bg-fl-surface text-fl-muted-4 cursor-not-allowed opacity-60`
  }
  return selected
    ? `${base} border-fl-accent bg-fl-surface-2`
    : `${base} border-fl-border bg-fl-surface hover:border-fl-border-2`
}

function registerLabel(
  register: string,
  labels: PersonaPickerLabels
): string {
  return labels.register[register as PersonaRegister] ?? register
}

function speechActLabel(scenario: PersonaPickerScenario): string {
  if (scenario.speech_act_label_pt) return scenario.speech_act_label_pt
  return scenario.speechAct.replace(/_/g, ' ')
}

export function PersonaPicker({
  personas,
  scenarios,
  selection,
  onChange,
  disabled = false,
  labels,
}: PersonaPickerProps) {
  const idPrefix = useId()
  const text = { ...DEFAULT_LABELS, ...labels }
  const visibleScenarios = scenarios.filter(
    (scenario) =>
      !selection.personaId || scenario.persona === selection.personaId
  )

  function choosePersona(personaId: string) {
    const stillAvailable = scenarios.some(
      (scenario) =>
        scenario.id === selection.scenarioId && scenario.persona === personaId
    )
    onChange({
      personaId,
      scenarioId: stillAvailable ? selection.scenarioId : '',
    })
  }

  function chooseScenario(scenarioId: string) {
    onChange({ personaId: selection.personaId, scenarioId })
  }

  return (
    <div className="space-y-5" data-testid="persona-picker">
      <fieldset disabled={disabled}>
        <legend className="text-fl-hint text-fl-muted-4 mb-2 font-mono tracking-widest uppercase">
          {text.legendPersona}
        </legend>
        {personas.length === 0 ? (
          <p className="text-fl-muted-2 font-mono text-sm">
            {text.emptyPersonas}
          </p>
        ) : (
          <div className="grid gap-2 sm:grid-cols-2">
            {personas.map((persona) => {
              const checked = selection.personaId === persona.id
              return (
                <label
                  key={persona.id}
                  htmlFor={`${idPrefix}-persona-${persona.id}`}
                  className={optionClass(checked, disabled)}
                >
                  <span className="flex items-baseline justify-between gap-2">
                    <input
                      type="radio"
                      id={`${idPrefix}-persona-${persona.id}`}
                      name={`${idPrefix}-persona`}
                      value={persona.id}
                      checked={checked}
                      onChange={() => choosePersona(persona.id)}
                      className="sr-only"
                    />
                    <span className="text-fl-fg font-mono text-sm font-bold">
                      {persona.name}
                    </span>
                    <span className="text-fl-hint text-fl-muted-4 shrink-0 tracking-widest uppercase">
                      {registerLabel(persona.register, text)}
                    </span>
                  </span>
                  <span className="text-fl-muted-1 mt-1 block font-mono text-xs leading-relaxed">
                    {persona.rolePt}
                  </span>
                  {persona.friction_traits && persona.friction_traits.length > 0 ? (
                    <span className="text-fl-muted-4 mt-1 block font-mono text-xs">
                      {persona.friction_traits.slice(0, 2).join(' · ')}
                    </span>
                  ) : null}
                </label>
              )
            })}
          </div>
        )}
      </fieldset>

      <fieldset disabled={disabled}>
        <legend className="text-fl-hint text-fl-muted-4 mb-2 font-mono tracking-widest uppercase">
          {text.legendScenario}
        </legend>
        {visibleScenarios.length === 0 ? (
          <p className="text-fl-muted-2 font-mono text-sm">
            {text.emptyScenarios}
          </p>
        ) : (
          <div className="space-y-2">
            <label
              htmlFor={`${idPrefix}-scenario-none`}
              className={optionClass(selection.scenarioId === '', disabled)}
            >
              <span className="flex items-center gap-2">
                <input
                  type="radio"
                  id={`${idPrefix}-scenario-none`}
                  name={`${idPrefix}-scenario`}
                  value=""
                  checked={selection.scenarioId === ''}
                  onChange={() => chooseScenario('')}
                  className="sr-only"
                />
                <span className="text-fl-muted-1 font-mono text-sm">
                  {text.freeScenario}
                </span>
              </span>
            </label>
            {visibleScenarios.map((scenario) => {
              const checked = selection.scenarioId === scenario.id
              return (
                <label
                  key={scenario.id}
                  htmlFor={`${idPrefix}-scenario-${scenario.id}`}
                  className={optionClass(checked, disabled)}
                >
                  <span className="flex items-baseline justify-between gap-2">
                    <input
                      type="radio"
                      id={`${idPrefix}-scenario-${scenario.id}`}
                      name={`${idPrefix}-scenario`}
                      value={scenario.id}
                      checked={checked}
                      onChange={() => chooseScenario(scenario.id)}
                      className="sr-only"
                    />
                    <span className="text-fl-fg font-mono text-sm font-bold">
                      {scenario.title}
                    </span>
                    <span className="text-fl-hint text-fl-muted-4 flex shrink-0 items-baseline gap-2 tracking-widest uppercase">
                      <span>{speechActLabel(scenario)}</span>
                      {scenario.turns_max ? (
                        <span className="tabular-nums">
                          {scenario.turns_max} {text.turnsSuffix}
                        </span>
                      ) : null}
                    </span>
                  </span>
                  <span className="text-fl-muted-1 mt-1 block font-mono text-xs leading-relaxed">
                    {scenario.situationPt}
                  </span>
                </label>
              )
            })}
          </div>
        )}
      </fieldset>

      <p className="text-fl-muted-3 border-fl-border border-t pt-3 font-mono text-xs leading-relaxed">
        {text.hint}
      </p>
    </div>
  )
}

export default PersonaPicker
