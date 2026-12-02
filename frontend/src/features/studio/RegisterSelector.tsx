'use client'

import type { GuideVariant, Register } from './types'
import { REGISTER_LABEL_PT } from './view'

/**
 * Selector of the three registers (ROADMAP T6.1, criterion 2).
 *
 * The three canonical variants of a card — casual, native and formal — are the
 * only choices; the base sentence is not a register. Mobile-first: full-width
 * targets of at least 48 px, a real `radiogroup` with `aria-checked`, and the text
 * of the selected variant under the group so the learner rehearses the sentence
 * they picked.
 */

export interface RegisterSelectorProps {
  variants: GuideVariant[]
  selected: Register
  onSelect: (register: Register) => void
  disabled?: boolean
  languageCode?: string
}

export function RegisterSelector({
  variants,
  selected,
  onSelect,
  disabled = false,
  languageCode = 'en-GB',
}: RegisterSelectorProps) {
  if (variants.length === 0) return null
  return (
    <div
      role="radiogroup"
      aria-label="Registro da frase"
      className="flex flex-wrap gap-2"
    >
      {variants.map((variant) => {
        const checked = variant.register === selected
        return (
          <button
            key={variant.register}
            type="button"
            role="radio"
            aria-checked={checked}
            disabled={disabled}
            className={`min-h-12 border px-4 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-60 ${
              checked
                ? 'border-fl-accent text-fl-fg bg-fl-surface-2'
                : 'border-fl-border hover:bg-fl-surface-2'
            }`}
            onClick={() => onSelect(variant.register)}
          >
            {REGISTER_LABEL_PT[variant.register] ?? variant.register}
          </button>
        )
      })}
      <span className="sr-only" lang={languageCode}>
        {variants.find((variant) => variant.register === selected)?.text ?? ''}
      </span>
    </div>
  )
}
