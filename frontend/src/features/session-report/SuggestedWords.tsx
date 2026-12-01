'use client'

import { TargetLanguageText } from '@/components/TargetLanguageText'
import type { SuggestedWordView } from './contract'
import type { WordStatus } from './useSessionReport'
import { EvidenceQuote } from './sections'

/**
 * `suggested_words` of the report (ROADMAP §4.1, §4.5, T4.4).
 *
 * Nothing enters the bank by itself: each word carries the reason and the literal
 * evidence, and only "Adicionar ao banco" calls `POST /api/ext/words` (T3.6) with
 * `source: insight`. Words the synthesizer only *mentioned* are never persisted.
 */

export interface SuggestedWordsProps {
  words: SuggestedWordView[]
  statuses: Record<string, WordStatus>
  languageCode: string
  onAdd: (word: SuggestedWordView) => void
}

const BUTTON_LABEL: Record<WordStatus, string> = {
  idle: 'Adicionar ao banco',
  adding: 'Adicionando…',
  added: 'No banco',
  duplicate: 'Já estava no banco',
  error: 'Tentar de novo',
}

export function SuggestedWords({ words, statuses, languageCode, onAdd }: SuggestedWordsProps) {
  if (words.length === 0) return null
  return (
    <ul className="space-y-3">
      {words.map((word, index) => {
        const status = statuses[word.term] ?? 'idle'
        const done = status === 'added' || status === 'duplicate'
        return (
          <li
            key={`${word.term}:${index}`}
            className="border-fl-border border p-3"
            aria-label={`Palavra sugerida: ${word.term}`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <TargetLanguageText
                languageCode={languageCode}
                className="font-sans text-fl-fg text-fl-caption"
              >
                {word.term}
              </TargetLanguageText>
              <button
                type="button"
                className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface ml-auto border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50"
                onClick={() => onAdd(word)}
                disabled={status === 'adding' || done}
              >
                {BUTTON_LABEL[status]}
              </button>
            </div>
            <p className="text-fl-caption text-fl-muted-0 mt-1">{word.reasonPt}</p>
            {word.evidence.map((link, linkIndex) => (
              <div key={`${link.utteranceId}:${linkIndex}`} className="mt-2">
                <EvidenceQuote link={link} languageCode={languageCode} />
              </div>
            ))}
          </li>
        )
      })}
    </ul>
  )
}

export default SuggestedWords
