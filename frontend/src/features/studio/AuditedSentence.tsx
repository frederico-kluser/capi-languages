'use client'

import { useState } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import { formatScore, wordTooltip, wordTooltipTitle } from './view'
import type { WordAudit } from './types'

/**
 * The audited sentence of the Take Studio (ROADMAP T6.1, criterion 1).
 *
 * Adapted from the inline scored markup and the IPA tooltip of SpeaKoach
 * (`web/src/components/chat/UserBubble.tsx`, MIT — see THIRD_PARTY_NOTICES): the
 * donor paints 0–39/40–69/≥70 in red/amber/green, while the ROADMAP bands are
 * **amber 70–79** and **red < 70**, so the thresholds and the palette were
 * re-derived from our own design tokens instead of copied.
 *
 * Accessibility: every marked word is a real `<button>` (keyboard reachable,
 * `aria-expanded`), the tooltip is exposed as a `role="tooltip"` region with the
 * expected vs heard IPA and the PB→EN tip, and Escape closes it. A plain word is
 * not interactive — there is nothing to open.
 */

export interface AuditedSentenceProps {
  sentence: string
  words: WordAudit[]
  languageCode?: string
}

const MARK_CLASS: Record<WordAudit['mark'], string> = {
  none: '',
  amber:
    'decoration-fl-warning underline decoration-2 underline-offset-4 hover:text-fl-warning focus-visible:text-fl-warning',
  red: 'decoration-fl-error underline decoration-2 underline-offset-4 hover:text-fl-error-fg focus-visible:text-fl-error-fg',
}

export function AuditedSentence({
  sentence,
  words,
  languageCode = 'en-GB',
}: AuditedSentenceProps) {
  const [openIndex, setOpenIndex] = useState<number | null>(null)
  const open = words.find((word) => word.index === openIndex) ?? null

  return (
    <div>
      <p className="text-fl-fg flex flex-wrap gap-x-2 gap-y-1 text-lg leading-relaxed sm:text-2xl">
        <TargetLanguageText languageCode={languageCode} className="font-sans">
          {words.length > 0 ? (
            words.map((word) => {
              if (word.mark === 'none') {
                return (
                  <span key={`${word.index}-${word.token}`} className="mr-2">
                    {word.token}
                  </span>
                )
              }
              const expanded = openIndex === word.index
              return (
                <button
                  key={`${word.index}-${word.token}`}
                  type="button"
                  className={`mr-2 rounded-sm bg-transparent p-0 text-left font-sans ${MARK_CLASS[word.mark]}`}
                  aria-label={wordTooltip(word)}
                  aria-expanded={expanded}
                  onClick={() => setOpenIndex(expanded ? null : word.index)}
                  onFocus={() => setOpenIndex(word.index)}
                  onMouseEnter={() => setOpenIndex(word.index)}
                  title={wordTooltip(word)}
                >
                  {word.token}
                </button>
              )
            })
          ) : (
            <span>{sentence}</span>
          )}
        </TargetLanguageText>
      </p>

      <div aria-live="polite" className="mt-3">
        {open ? (
          <div
            role="tooltip"
            data-testid="take-studio-tooltip"
            className="border-fl-border bg-fl-surface-2 max-w-xl border p-3"
            onKeyDown={(event) => {
              if (event.key === 'Escape') setOpenIndex(null)
            }}
          >
            <p className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
              {wordTooltipTitle(open)} · {open.token}
            </p>
            <dl className="text-fl-caption mt-2 space-y-1">
              <div className="flex flex-wrap gap-x-3">
                <dt className="text-fl-muted-2 font-mono uppercase">
                  Esperado
                </dt>
                <dd className="text-fl-fg font-code">
                  /{open.expectedIpa ?? '—'}/
                </dd>
                <dt className="text-fl-muted-2 ml-3 font-mono uppercase">
                  Ouvido
                </dt>
                <dd className="text-fl-fg font-code">
                  /{open.heardIpa ?? '—'}/
                </dd>
                {open.score !== null ? (
                  <>
                    <dt className="text-fl-muted-2 ml-3 font-mono uppercase">
                      Nota
                    </dt>
                    <dd className="text-fl-fg font-code">
                      {formatScore(open.score)}
                    </dd>
                  </>
                ) : null}
              </div>
              {open.taxonomy ? (
                <div className="flex flex-wrap gap-x-3">
                  <dt className="text-fl-muted-2 font-mono uppercase">
                    Padrão
                  </dt>
                  <dd className="text-fl-fg-2">{open.taxonomy}</dd>
                  {open.rule ? (
                    <dd className="text-fl-muted-2 font-code">{open.rule}</dd>
                  ) : null}
                </div>
              ) : null}
            </dl>
            {open.pbHint ? (
              <p className="text-fl-caption text-fl-fg-2 mt-2">{open.pbHint}</p>
            ) : null}
            <button
              type="button"
              className="border-fl-border hover:bg-fl-surface mt-2 min-h-10 border px-3 py-1 font-mono text-xs tracking-widest uppercase"
              onClick={() => setOpenIndex(null)}
            >
              Fechar dica
            </button>
          </div>
        ) : words.some((word) => word.mark !== 'none') ? (
          <p className="text-fl-hint text-fl-muted-3">
            Toque numa palavra sublinhada para ver o IPA esperado vs. ouvido e a
            dica.
          </p>
        ) : null}
      </div>
    </div>
  )
}
