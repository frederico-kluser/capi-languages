'use client'

import { useCallback, useEffect, useState } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import { addWord, fetchBank, patchWord, type BankWord } from './api'

/**
 * Vocabulary bank: list and add (ROADMAP §4.5, §3.6/§3.7, T4.6).
 *
 * The learner registers an English word (translation optional) and the backend
 * answers with the enriched row once the T3.6 worker has run; every row can be
 * edited, suspended or archived without losing its history (words are never
 * deleted, §3.5). The screen is presentational: the three network calls arrive as
 * `ports`, so the tests never touch the API.
 */

export interface WordBankPorts {
  list?: (query: string) => Promise<BankWord[]>
  add?: (term: string, translationMain: string | null) => Promise<BankWord>
  patch?: (wordId: string, patch: Record<string, unknown>) => Promise<BankWord>
}

const STATUS_LABELS: Record<string, string> = {
  enriching: 'Enriquecendo',
  needs_review: 'Revisar',
  ready: 'Pronta',
  suspended: 'Suspensa',
  archived: 'Arquivada',
  error: 'Erro',
}

export interface WordBankPanelProps {
  ports?: WordBankPorts
  initialWords?: BankWord[]
}

export function WordBankPanel({ ports, initialWords }: WordBankPanelProps) {
  const [words, setWords] = useState<BankWord[]>(initialWords ?? [])
  const [term, setTerm] = useState('')
  const [translation, setTranslation] = useState('')
  const [query, setQuery] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const reload = useCallback(
    async (search: string = '') => {
      const list =
        ports?.list ?? ((value: string) => fetchBank(undefined, value))
      try {
        setWords(await list(search))
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
      }
    },
    [ports]
  )

  useEffect(() => {
    if (initialWords) return
    void reload('')
  }, [initialWords, reload])

  const submit = useCallback(async () => {
    const value = term.trim()
    if (!value) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const create = ports?.add ?? addWord
      const created = await create(value, translation.trim() || null)
      setWords((previous) => {
        const others = previous.filter((word) => word.id !== created.id)
        return [created, ...others]
      })
      setTerm('')
      setTranslation('')
      setNotice(
        created.status === 'ready'
          ? 'Palavra adicionada.'
          : 'Palavra adicionada; o enriquecimento preenche tradução, IPA e áudio.'
      )
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }, [ports, term, translation])

  const change = useCallback(
    async (word: BankWord, patch: Record<string, unknown>) => {
      setError(null)
      try {
        const update = ports?.patch ?? patchWord
        const updated = await update(word.id, patch)
        setWords((previous) =>
          previous.map((item) => (item.id === updated.id ? updated : item))
        )
        setEditing(null)
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
      }
    },
    [ports]
  )

  return (
    <section
      className="border-fl-border bg-fl-surface border p-6"
      aria-label="Banco de palavras"
    >
      <header className="border-fl-border mb-4 flex items-center gap-2 border-b pb-4">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Banco de palavras
        </span>
        <span className="text-fl-label text-fl-muted-2 ml-auto font-mono tabular-nums">
          {words.length}
        </span>
      </header>

      <form
        className="mb-4 flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault()
          void submit()
        }}
      >
        <label className="text-fl-caption text-fl-muted-2 flex flex-col gap-1">
          Palavra (inglês)
          <input
            className="border-fl-border bg-fl-surface-2 border px-3 py-2 font-sans"
            value={term}
            onChange={(event) => setTerm(event.target.value)}
            maxLength={120}
            required
          />
        </label>
        <label className="text-fl-caption text-fl-muted-2 flex flex-col gap-1">
          Tradução (opcional)
          <input
            className="border-fl-border bg-fl-surface-2 border px-3 py-2 font-sans"
            value={translation}
            onChange={(event) => setTranslation(event.target.value)}
            maxLength={200}
          />
        </label>
        <button
          type="submit"
          className="border-fl-border bg-fl-surface-2 px-4 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-50"
          disabled={busy || !term.trim()}
        >
          Adicionar
        </button>
      </form>

      <form
        className="mb-4 flex items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault()
          void reload(query)
        }}
      >
        <label className="text-fl-caption text-fl-muted-2 flex flex-col gap-1">
          Filtrar
          <input
            className="border-fl-border bg-fl-surface-2 border px-3 py-2 font-sans"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            maxLength={80}
          />
        </label>
        <button
          type="submit"
          className="border-fl-border px-4 py-2 font-mono text-xs tracking-widest uppercase"
        >
          Buscar
        </button>
      </form>

      {error ? (
        <p className="text-fl-caption text-fl-error mb-3" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? (
        <p className="text-fl-caption text-fl-muted-2 mb-3" role="status">
          {notice}
        </p>
      ) : null}

      {words.length === 0 ? (
        <p className="text-fl-caption text-fl-muted-2">
          Nenhuma palavra no banco ainda.
        </p>
      ) : (
        <ul className="divide-fl-border divide-y">
          {words.map((word) => (
            <li key={word.id} className="py-3">
              <div className="flex flex-wrap items-center gap-2">
                <TargetLanguageText languageCode="en-GB" className="font-sans">
                  {word.term}
                </TargetLanguageText>
                {word.ipa ? (
                  <span className="text-fl-caption text-fl-muted-2 font-mono">
                    {word.ipa}
                  </span>
                ) : null}
                <span className="text-fl-caption text-fl-muted-2">
                  {word.translationMain ?? '—'}
                </span>
                <span className="text-fl-label text-fl-muted-2 ml-auto font-mono uppercase">
                  {STATUS_LABELS[word.status] ?? word.status}
                </span>
              </div>

              {editing === word.id ? (
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <input
                    className="border-fl-border bg-fl-surface-2 border px-3 py-2 font-sans"
                    value={draft}
                    aria-label={`Tradução de ${word.term}`}
                    onChange={(event) => setDraft(event.target.value)}
                  />
                  <button
                    type="button"
                    className="border-fl-border px-3 py-2 font-mono text-xs tracking-widest uppercase"
                    onClick={() =>
                      void change(word, { translation_main: draft })
                    }
                  >
                    Salvar
                  </button>
                  <button
                    type="button"
                    className="border-fl-border px-3 py-2 font-mono text-xs tracking-widest uppercase"
                    onClick={() => setEditing(null)}
                  >
                    Cancelar
                  </button>
                </div>
              ) : (
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="border-fl-border px-3 py-1 font-mono text-[10px] tracking-widest uppercase"
                    onClick={() => {
                      setEditing(word.id)
                      setDraft(word.translationMain ?? '')
                    }}
                  >
                    Editar
                  </button>
                  <button
                    type="button"
                    className="border-fl-border px-3 py-1 font-mono text-[10px] tracking-widest uppercase"
                    onClick={() =>
                      void change(word, {
                        status:
                          word.status === 'suspended' ? 'ready' : 'suspended',
                      })
                    }
                  >
                    {word.status === 'suspended' ? 'Retomar' : 'Suspender'}
                  </button>
                  <button
                    type="button"
                    className="border-fl-border px-3 py-1 font-mono text-[10px] tracking-widest uppercase"
                    onClick={() => void change(word, { status: 'archived' })}
                  >
                    Arquivar
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

export default WordBankPanel
