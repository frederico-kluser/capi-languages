'use client'

import { useMemo, useState } from 'react'
import {
  HUMAN_MODE_LABEL,
  HUMAN_STATUS_LABEL,
  parseTranscriptLines,
  statusSteps,
  type HumanMode,
} from './contract'
import { validateHumanUploadInput } from './api'
import type { HumanUploadController } from './useHumanUpload'

/**
 * Upload panel of a human conversation (ROADMAP §7 T7.5).
 *
 * Three entry paths, one form:
 * * **formulário pós-sessão** — "o que travou" + "correções recebidas";
 * * **transcrição** — one line per turn, prefixed with `eu:` / `outro:`;
 * * **gravação** — the WAV of the conversation (the backend diarises and keeps only
 *   the learner's voice).
 *
 * Consent is mandatory in every mode (the recording/transcript involves another
 * person) and the button stays disabled until it is given.  After the POST the form
 * polls the committed pipeline state and renders the steps the backend reports —
 * never a fake percentage.  A failure shows the backend's PT reason and the retry.
 */

export interface HumanUploadFormProps {
  controller: HumanUploadController
}

const SOURCES = [
  'italki',
  'Toastmasters',
  'Episoden',
  'Reunião',
  'Outro',
] as const

const MODES: HumanMode[] = ['form', 'transcript', 'audio']

export function HumanUploadForm({ controller }: HumanUploadFormProps) {
  const { state, submit, reset } = controller
  const [mode, setMode] = useState<HumanMode>('form')
  const [consent, setConsent] = useState(false)
  const [source, setSource] = useState<string>('italki')
  const [blocked, setBlocked] = useState('')
  const [corrections, setCorrections] = useState('')
  const [context, setContext] = useState('')
  const [transcript, setTranscript] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [learnerSpeaker, setLearnerSpeaker] = useState('')
  const [localError, setLocalError] = useState<string | null>(null)

  const busy = state.phase === 'submitting' || state.phase === 'processing'
  const steps = useMemo(
    () =>
      state.session ? statusSteps(state.session.status) : statusSteps('queued'),
    [state.session]
  )

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setLocalError(null)
    try {
      const input = {
        mode,
        consent,
        source: source === 'Outro' ? '' : source,
        context,
        learnerSpeaker,
        notes: mode === 'form' ? { blocked, corrections, context } : undefined,
        turns:
          mode === 'transcript' ? parseTranscriptLines(transcript) : undefined,
        file,
        fileName: file?.name ?? 'conversa.wav',
      }
      validateHumanUploadInput(input)
      await submit(input)
    } catch (error) {
      setLocalError(error instanceof Error ? error.message : String(error))
    }
  }

  return (
    <section
      className="border-fl-border bg-fl-surface border p-4 sm:p-6"
      aria-label="Conversa humana"
    >
      <header className="border-fl-border mb-3 flex flex-wrap items-center gap-2 border-b pb-3">
        <span className="text-fl-label text-fl-muted-2">●</span>
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Conversa humana no ciclo
        </h2>
        <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
          italki · Toastmasters · Episoden
        </span>
      </header>

      <form
        className="space-y-3"
        onSubmit={(event) => void handleSubmit(event)}
      >
        <fieldset className="space-y-2" disabled={busy}>
          <legend className="text-fl-caption text-fl-muted-0">
            Tipo de conversa
          </legend>
          <div className="flex flex-wrap gap-2">
            {MODES.map((value) => (
              <label
                key={value}
                className={`text-fl-caption border px-3 py-1 ${
                  mode === value
                    ? 'border-fl-accent text-fl-fg'
                    : 'border-fl-border text-fl-muted-1'
                }`}
              >
                <input
                  type="radio"
                  name="mode"
                  value={value}
                  checked={mode === value}
                  onChange={() => setMode(value)}
                  className="sr-only"
                />
                {HUMAN_MODE_LABEL[value]}
              </label>
            ))}
          </div>
        </fieldset>

        <div className="grid gap-2 sm:grid-cols-2">
          <label className="text-fl-caption text-fl-muted-0">
            Ferramenta
            <select
              value={source}
              onChange={(event) => setSource(event.target.value)}
              className="border-fl-border bg-fl-bg text-fl-fg-2 text-fl-caption mt-1 w-full border px-2 py-1"
              disabled={busy}
            >
              {SOURCES.map((option) => (
                <option key={option} value={option}>
                  {option}
                </option>
              ))}
            </select>
          </label>
          <label className="text-fl-caption text-fl-muted-0">
            Contexto (opcional)
            <input
              type="text"
              value={context}
              onChange={(event) => setContext(event.target.value)}
              maxLength={1000}
              placeholder="ex.: reunião semanal com o cliente"
              className="border-fl-border bg-fl-bg text-fl-fg-2 text-fl-caption mt-1 w-full border px-2 py-1"
              disabled={busy}
            />
          </label>
        </div>

        {mode === 'form' ? (
          <div className="space-y-2">
            <label className="text-fl-caption text-fl-muted-0 block">
              O que travou (obrigatório)
              <textarea
                value={blocked}
                onChange={(event) => setBlocked(event.target.value)}
                rows={2}
                maxLength={2000}
                className="border-fl-border bg-fl-bg text-fl-fg-2 text-fl-caption mt-1 w-full border px-2 py-1"
                disabled={busy}
              />
            </label>
            <label className="text-fl-caption text-fl-muted-0 block">
              Correções recebidas
              <textarea
                value={corrections}
                onChange={(event) => setCorrections(event.target.value)}
                rows={2}
                maxLength={2000}
                className="border-fl-border bg-fl-bg text-fl-fg-2 text-fl-caption mt-1 w-full border px-2 py-1"
                disabled={busy}
              />
            </label>
          </div>
        ) : null}

        {mode === 'transcript' ? (
          <label className="text-fl-caption text-fl-muted-0 block">
            Transcrição (uma fala por linha: <code>eu:</code> /{' '}
            <code>outro:</code>)
            <textarea
              value={transcript}
              onChange={(event) => setTranscript(event.target.value)}
              rows={6}
              placeholder={
                'eu: is very important to align the scope\noutro: Sure, let us align it.'
              }
              className="border-fl-border bg-fl-bg text-fl-fg-2 text-fl-caption mt-1 w-full border px-2 py-1 font-mono"
              disabled={busy}
            />
          </label>
        ) : null}

        {mode === 'audio' ? (
          <div className="space-y-2">
            <label className="text-fl-caption text-fl-muted-0 block">
              Gravação (WAV PCM16 16 kHz mono)
              <input
                type="file"
                accept=".wav,audio/wav,audio/x-wav"
                onChange={(event) => setFile(event.target.files?.[0] ?? null)}
                className="border-fl-border bg-fl-bg text-fl-fg-2 text-fl-caption mt-1 w-full border px-2 py-1"
                disabled={busy}
              />
            </label>
            <label className="text-fl-caption text-fl-muted-0 block">
              Voz do aluno na gravação (opcional, ex.: A)
              <input
                type="text"
                value={learnerSpeaker}
                onChange={(event) => setLearnerSpeaker(event.target.value)}
                maxLength={16}
                className="border-fl-border bg-fl-bg text-fl-fg-2 text-fl-caption mt-1 w-full border px-2 py-1"
                disabled={busy}
              />
            </label>
            <p className="text-fl-hint text-fl-muted-3">
              Só a sua voz é transcrita e avaliada; a fala do parceiro fica como
              contexto.
            </p>
          </div>
        ) : null}

        <label className="text-fl-caption text-fl-fg-2 flex items-start gap-2">
          <input
            type="checkbox"
            checked={consent}
            onChange={(event) => setConsent(event.target.checked)}
            disabled={busy}
            className="mt-0.5"
          />
          <span>
            Confirmo que todos os participantes consentiram com o uso desta
            conversa para análise pedagógica.
          </span>
        </label>

        {localError ? (
          <p role="alert" className="text-fl-caption text-fl-error-fg">
            {localError}
          </p>
        ) : null}

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="submit"
            disabled={!consent || busy}
            className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase disabled:opacity-50"
          >
            Enviar para o ciclo
          </button>
          {state.phase !== 'idle' ? (
            <button
              type="button"
              onClick={reset}
              className="text-fl-hint text-fl-muted-3 font-mono tracking-widest uppercase underline underline-offset-2"
            >
              Limpar
            </button>
          ) : null}
        </div>
      </form>

      {state.phase === 'submitting' ? (
        <p aria-busy="true" className="text-fl-caption text-fl-muted-2 mt-3">
          Enviando a conversa…
        </p>
      ) : null}

      {state.phase === 'processing' && state.session ? (
        <div role="status" className="mt-3 space-y-2">
          <p className="text-fl-caption text-fl-muted-0">
            {HUMAN_STATUS_LABEL[state.session.status]} ·{' '}
            {state.session.progress.learnerTurns} turno(s) seu(s){' '}
            <span className="text-fl-muted-3 text-fl-hint font-mono">
              {state.session.sessionId.slice(0, 8)}
            </span>
          </p>
          <ol className="space-y-1">
            {steps.map((step) => (
              <li
                key={step.status}
                className="text-fl-hint flex items-center gap-2 font-mono uppercase"
              >
                <span
                  aria-hidden="true"
                  className={
                    step.state === 'done'
                      ? 'text-fl-success'
                      : step.state === 'active'
                        ? 'text-fl-accent'
                        : 'text-fl-muted-4'
                  }
                >
                  {step.state === 'done'
                    ? '●'
                    : step.state === 'active'
                      ? '◐'
                      : '○'}
                </span>
                <span
                  className={
                    step.state === 'pending'
                      ? 'text-fl-muted-4'
                      : 'text-fl-muted-1'
                  }
                >
                  {HUMAN_STATUS_LABEL[step.status]}
                </span>
              </li>
            ))}
          </ol>
        </div>
      ) : null}

      {state.phase === 'ready' && state.session ? (
        <div role="status" className="border-fl-border mt-3 border-t pt-3">
          <p className="text-fl-caption text-fl-success">
            Concluído: a conversa entrou no ciclo.
          </p>
          <p className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            {HUMAN_STATUS_LABEL[state.session.status]} ·{' '}
            {state.session.progress.learnerTurns} turno(s) ·{' '}
            {state.session.progress.insightsReady
              ? 'insights gerados'
              : 'insights pendentes'}
          </p>
        </div>
      ) : null}

      {state.phase === 'failed' || state.phase === 'error' ? (
        <div role="alert" className="mt-3 space-y-1">
          <p className="text-fl-caption text-fl-error-fg">
            {
              HUMAN_STATUS_LABEL[
                state.phase === 'failed' ? 'failed' : 'unknown'
              ]
            }
            : {state.error ?? 'erro desconhecido'}
          </p>
          {state.session ? (
            <p className="text-fl-hint text-fl-muted-3 font-mono uppercase">
              sessão {state.session.sessionId.slice(0, 8)}
            </p>
          ) : null}
          <button
            type="button"
            onClick={reset}
            className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase"
          >
            Tentar de novo
          </button>
        </div>
      ) : null}
    </section>
  )
}

export default HumanUploadForm
