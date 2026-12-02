'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { generateEpisode, loadEpisode, saveEpisodeNotes } from './api'
import {
  EPISODE_BLOCK,
  episodeSummary,
  pauseLabel,
  type EpisodeSavedNotes,
  type EpisodeSnapshot,
} from './contract'

/**
 * Player of the daily audio episode on "Hoje" (ROADMAP §7 T7.4).
 *
 * Additive to the v1 screen: it is its own block, loads only its own route and
 * never invents a duration, a cost or an episode. When the route is not mounted
 * (404/501) the block says "ainda não disponível neste ambiente"; when the backend
 * skipped the day it shows the factual Portuguese reason and offers the on-demand
 * generation button.
 *
 * The player plays the joined MP3 (the repetition pauses are inside the file) and
 * lists the script with the same pauses marked, so the learner can repeat after
 * each line. The "notas do dia" field is edited here: it is what tomorrow morning's
 * episode weaves besides the due cards.
 */

export interface EpisodePorts {
  load?: () => Promise<EpisodeSnapshot>
  generate?: () => Promise<EpisodeSnapshot>
  saveNotes?: (text: string) => Promise<EpisodeSavedNotes | null>
}

type Status = 'idle' | 'loading' | 'ready' | 'notice' | 'error'

interface State {
  status: Status
  snapshot: EpisodeSnapshot | null
  error: string | null
}

const INITIAL_STATE: State = { status: 'idle', snapshot: null, error: null }
const UNAVAILABLE = 'Episódio de hoje: ainda não disponível neste ambiente.'

function messageOf(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

function formatUsd(value: number): string {
  return `US$ ${value.toFixed(4)}`
}

function NotesEditor({
  saved,
  onSave,
}: {
  saved: EpisodeSnapshot['notesOfDay']
  onSave: (text: string) => Promise<EpisodeSavedNotes | null>
}) {
  const [draft, setDraft] = useState(saved?.text ?? '')
  const [status, setStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>(
    'idle'
  )
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setDraft(saved?.text ?? '')
  }, [saved?.text])

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setStatus('saving')
    setError(null)
    try {
      const stored = await onSave(draft)
      setDraft(stored?.text ?? draft.trim())
      setStatus('saved')
    } catch (caught) {
      setStatus('error')
      setError(messageOf(caught))
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="mt-3 space-y-1">
      <label
        htmlFor="episode-day-notes"
        className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase"
      >
        Notas do dia
      </label>
      <textarea
        id="episode-day-notes"
        value={draft}
        onChange={(event) => {
          setDraft(event.target.value)
          setStatus('idle')
        }}
        rows={3}
        placeholder="O que você trabalhou hoje? O episódio de amanhã costura estas notas."
        className="border-fl-border bg-fl-surface text-fl-fg text-fl-caption w-full border p-2"
      />
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="submit"
          disabled={status === 'saving' || draft.trim().length === 0}
          className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase disabled:opacity-50"
        >
          Salvar notas
        </button>
        {saved?.updatedAt ? (
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            salvo em {saved.updatedAt.slice(0, 10)}
          </span>
        ) : null}
        <span
          role="status"
          aria-live="polite"
          className="text-fl-caption text-fl-muted-2"
        >
          {status === 'saving' ? 'Salvando…' : null}
          {status === 'saved' ? 'Notas salvas.' : null}
          {status === 'error'
            ? `Não foi possível salvar: ${error ?? 'erro'}`
            : null}
        </span>
      </div>
    </form>
  )
}

export function EpisodePlayer({ ports }: { ports?: EpisodePorts }) {
  const [state, setState] = useState<State>(INITIAL_STATE)
  const portsRef = useRef(ports)
  const disposedRef = useRef(false)

  useEffect(() => {
    portsRef.current = ports
  })

  useEffect(() => {
    disposedRef.current = false
    return () => {
      disposedRef.current = true
    }
  }, [])

  const apply = useCallback((snapshot: EpisodeSnapshot) => {
    if (disposedRef.current) return
    const isReady = snapshot.status === 'ready' && snapshot.audioUrl !== null
    setState({ status: isReady ? 'ready' : 'notice', snapshot, error: null })
  }, [])

  const load = useCallback(async () => {
    setState((previous) => ({ ...previous, status: 'loading', error: null }))
    try {
      const snapshot = await (portsRef.current?.load?.() ?? loadEpisode())
      apply(snapshot)
    } catch (caught) {
      if (disposedRef.current) return
      setState({ status: 'error', snapshot: null, error: messageOf(caught) })
    }
  }, [apply])

  const generate = useCallback(async () => {
    setState((previous) => ({ ...previous, status: 'loading', error: null }))
    try {
      const snapshot = await (portsRef.current?.generate?.() ??
        generateEpisode())
      apply(snapshot)
    } catch (caught) {
      if (disposedRef.current) return
      setState({ status: 'error', snapshot: null, error: messageOf(caught) })
    }
  }, [apply])

  const saveNotes = useCallback(async (text: string) => {
    const saver = portsRef.current?.saveNotes
    if (saver) return saver(text)
    return saveEpisodeNotes(text)
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const snapshot = state.snapshot

  return (
    <article className="border-fl-border border p-3" aria-label={EPISODE_BLOCK}>
      <div className="mb-2 flex flex-wrap items-baseline gap-x-2">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          {EPISODE_BLOCK}
        </h2>
        {snapshot?.day ? (
          <span className="text-fl-label text-fl-muted-2 font-mono uppercase">
            {snapshot.day}
          </span>
        ) : null}
        {snapshot && state.status === 'ready' ? (
          <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
            {episodeSummary(snapshot) ?? ''}
          </span>
        ) : null}
      </div>

      {state.status === 'idle' || state.status === 'loading' ? (
        <p aria-busy="true" className="text-fl-caption text-fl-muted-2">
          Carregando o episódio de hoje…
        </p>
      ) : null}

      {state.status === 'error' ? (
        <div className="space-y-2">
          <p
            role="status"
            aria-live="polite"
            className="text-fl-caption text-fl-error-fg"
          >
            Não foi possível carregar o episódio de hoje: {state.error}
          </p>
          <button
            type="button"
            onClick={() => void load()}
            className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase"
          >
            Tentar de novo
          </button>
        </div>
      ) : null}

      {state.status === 'notice' && snapshot ? (
        <div className="space-y-2">
          <p role="status" className="text-fl-caption text-fl-fg-2">
            {snapshot.status === 'unavailable'
              ? UNAVAILABLE
              : (snapshot.detail ?? 'O episódio de hoje ainda não foi gerado.')}
          </p>
          {snapshot.status === 'unavailable' ? null : (
            <button
              type="button"
              onClick={() => void generate()}
              className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase"
            >
              Gerar agora
            </button>
          )}
          {snapshot.status === 'unavailable' ? null : (
            <NotesEditor saved={snapshot.notesOfDay} onSave={saveNotes} />
          )}
        </div>
      ) : null}

      {state.status === 'ready' && snapshot ? (
        <div className="space-y-3">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-fl-caption text-fl-fg">{snapshot.title}</span>
            {snapshot.short ? (
              <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
                episódio curto: poucos cards vencidos
              </span>
            ) : null}
          </div>

          <audio
            controls
            preload="none"
            src={snapshot.audioUrl ?? undefined}
            aria-label="Áudio do episódio de hoje"
            className="w-full"
          />

          <div className="flex flex-wrap items-baseline gap-x-3">
            <a
              href={snapshot.downloadUrl}
              download
              className="border-fl-border text-fl-hint px-3 py-1 font-mono tracking-widest uppercase"
            >
              Baixar MP3
            </a>
            {snapshot.costUsd !== null ? (
              <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                custo de hoje {formatUsd(snapshot.costUsd)}
              </span>
            ) : null}
          </div>

          <ol aria-label="Roteiro do episódio" className="space-y-1">
            {snapshot.segments.map((segment, index) => (
              <li
                key={`${segment.speaker}:${index}`}
                className="border-fl-border border-t pt-1 first:border-t-0 first:pt-0"
              >
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
                    voz {segment.speaker}
                  </span>
                  <span className="text-fl-caption text-fl-fg-2">
                    {segment.text}
                  </span>
                  {segment.chunk ? (
                    <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
                      chunk
                    </span>
                  ) : null}
                  {segment.cards.length > 0 ? (
                    <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">
                      card
                    </span>
                  ) : null}
                </div>
                {pauseLabel(segment.pauseAfterMs) ? (
                  <p className="text-fl-hint text-fl-muted-4 font-mono uppercase">
                    {pauseLabel(segment.pauseAfterMs)}
                  </p>
                ) : null}
              </li>
            ))}
          </ol>

          {snapshot.chunk ? (
            <p className="text-fl-caption text-fl-muted-2">
              Chunk pragmático:{' '}
              <span className="text-fl-fg-2">{snapshot.chunk.text}</span>
              {snapshot.chunk.functionPt
                ? ` — ${snapshot.chunk.functionPt}`
                : null}
            </p>
          ) : null}

          {snapshot.notes.length > 0 ? (
            <div>
              <p className="text-fl-hint text-fl-muted-4 font-mono uppercase">
                notas citadas
              </p>
              <ul className="space-y-1">
                {snapshot.notes.map((note) => (
                  <li
                    key={note.index}
                    className="text-fl-caption text-fl-muted-2"
                  >
                    “{note.quote}”
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <NotesEditor saved={snapshot.notesOfDay} onSave={saveNotes} />
        </div>
      ) : null}
    </article>
  )
}

export default EpisodePlayer
