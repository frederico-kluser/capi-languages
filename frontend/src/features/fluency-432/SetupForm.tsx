'use client'

import { useState } from 'react'
import {
  CHUNKS_MAX,
  CHUNKS_MIN,
  MODE_LABEL_PT,
  validatePlan,
  type ProtocolMode,
  type ProtocolPlan,
} from './protocol'
import type { FluencyEngine } from './useFluency432'

/**
 * Setup of the protocol (steps 1 of `content/protocols/four_three_two.yaml`).
 *
 * The learner declares the professional topic, its three angles (A → B → C, the
 * interleaving rule) and the 3–5 chunks rehearsed out loud once. Nothing here is
 * generated from content files: the canonical list of chunks is the learner's
 * domain vocabulary, as the protocol requires.
 */

export interface SetupFormProps {
  mode: ProtocolMode
  engine: FluencyEngine
  busy?: boolean
  onMode: (mode: ProtocolMode) => void
  onEngine: (engine: FluencyEngine) => void
  onStart: (plan: ProtocolPlan) => void
}

const INITIAL_CHUNKS = ['', '', '']

export function SetupForm({
  mode,
  engine,
  busy = false,
  onMode,
  onEngine,
  onStart,
}: SetupFormProps) {
  const [topic, setTopic] = useState('')
  const [angles, setAngles] = useState<[string, string, string]>(['', '', ''])
  const [chunks, setChunks] = useState<string[]>(INITIAL_CHUNKS)
  const [error, setError] = useState<string | null>(null)

  function updateAngle(index: number, value: string) {
    setAngles((previous) => {
      const next: [string, string, string] = [...previous] as [string, string, string]
      next[index] = value
      return next
    })
  }

  function submit() {
    const plan: ProtocolPlan = { topic, angles, chunks }
    const invalid = validatePlan(plan)
    if (invalid) {
      setError(invalid)
      return
    }
    setError(null)
    onStart(plan)
  }

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault()
        submit()
      }}
    >
      <fieldset className="space-y-2">
        <legend className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Protocolo
        </legend>
        <div className="flex flex-wrap gap-2">
          {(['full', 'short'] as const).map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={mode === option}
              onClick={() => onMode(option)}
              className={`border-fl-border text-fl-caption border px-3 py-1.5 ${
                mode === option ? 'bg-fl-accent text-fl-accent-fg' : 'text-fl-fg-2'
              }`}
            >
              {MODE_LABEL_PT[option]}
            </button>
          ))}
        </div>
        <label className="text-fl-caption text-fl-fg-2 flex flex-wrap items-center gap-2">
          <span>Motor:</span>
          <select
            value={engine}
            onChange={(event) => onEngine(event.target.value as FluencyEngine)}
            className="border-fl-border bg-fl-surface text-fl-caption text-fl-fg border px-2 py-1"
            aria-label="Motor da sessão"
          >
            <option value="cascade">cascata (Modo A)</option>
            <option value="realtime">realtime (Modo B)</option>
          </select>
        </label>
        <p className="text-fl-caption text-fl-muted-2">
          O Modo B só roda com o perfil de orçamento que habilita realtime e com a chave no
          worker; sem elas, o worker cai para a cascata.
        </p>
      </fieldset>

      <label className="text-fl-caption text-fl-fg-2 block space-y-1">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Tema profissional
        </span>
        <input
          value={topic}
          onChange={(event) => setTopic(event.target.value)}
          placeholder="ex.: negociação de prazo com o cliente"
          className="border-fl-border bg-fl-surface text-fl-caption text-fl-fg w-full border px-2 py-1.5"
        />
      </label>

      <fieldset className="space-y-2">
        <legend className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Três recortes (A, B, C)
        </legend>
        {angles.map((angle, index) => (
          <input
            key={`angle-${index}`}
            value={angle}
            onChange={(event) => updateAngle(index, event.target.value)}
            aria-label={`Recorte ${String.fromCharCode(65 + index)}`}
            placeholder={
              index === 0 ? 'ex.: escopo' : index === 1 ? 'ex.: risco' : 'ex.: recomendação'
            }
            className="border-fl-border bg-fl-surface text-fl-caption text-fl-fg w-full border px-2 py-1.5"
          />
        ))}
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Chunks ({CHUNKS_MIN}–{CHUNKS_MAX})
        </legend>
        {chunks.map((chunk, index) => (
          <div key={`chunk-${index}`} className="flex gap-2">
            <input
              value={chunk}
              onChange={(event) =>
                setChunks((previous) =>
                  previous.map((item, position) => (position === index ? event.target.value : item))
                )
              }
              aria-label={`Chunk ${index + 1}`}
              placeholder="ex.: the trade-off is"
              className="border-fl-border bg-fl-surface text-fl-caption text-fl-fg w-full border px-2 py-1.5"
            />
            {chunks.length > CHUNKS_MIN ? (
              <button
                type="button"
                onClick={() =>
                  setChunks((previous) => previous.filter((_, position) => position !== index))
                }
                className="border-fl-border text-fl-caption text-fl-muted-2 border px-2"
                aria-label={`Remover chunk ${index + 1}`}
              >
                −
              </button>
            ) : null}
          </div>
        ))}
        {chunks.length < CHUNKS_MAX ? (
          <button
            type="button"
            onClick={() => setChunks((previous) => [...previous, ''])}
            className="border-fl-border text-fl-caption text-fl-fg-2 border px-3 py-1.5"
          >
            Adicionar chunk
          </button>
        ) : null}
      </fieldset>

      {error ? (
        <p role="alert" className="text-fl-caption text-fl-error-fg">
          {error}
        </p>
      ) : null}

      <button
        type="submit"
        disabled={busy}
        className="bg-fl-accent text-fl-accent-fg text-fl-caption px-4 py-2 disabled:opacity-50"
      >
        Começar rodada 1
      </button>
    </form>
  )
}

export default SetupForm
