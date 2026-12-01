import type { Rating } from './queue'

/**
 * Keyboard map of the review queue (ROADMAP T4.3: "atalhos de teclado (gravar,
 * repetir áudio, notas 1–4)").
 *
 * Kept pure and separate from the component so the rules are testable without a
 * DOM: a shortcut is a function of the key and of the phase of the screen.
 *
 * - **Espaço** — record / stop (the answer is captured, never submitted by it);
 * - **Enter** — evaluate the recording, then move to the next card after the
 *   reveal;
 * - **R** — replay the native audio at 1,0x;
 * - **1–4** — log the learner's correction (`ajustar nota`), which is what the
 *   backend records as an override.
 *
 * A key pressed inside a form control or on a focused button is left to the
 * browser (Space activates a button natively), otherwise the page would act twice.
 */

export type ReviewPhase =
  | 'loading'
  | 'ready'
  | 'recording'
  | 'recorded'
  | 'grading'
  | 'revealed'
  | 'finished'
  | 'error'

export type ReviewAction =
  | 'toggle-recording'
  | 'submit'
  | 'replay'
  | 'next'
  | 'rate-1'
  | 'rate-2'
  | 'rate-3'
  | 'rate-4'

const RATE_ACTIONS: Record<string, ReviewAction> = {
  '1': 'rate-1',
  '2': 'rate-2',
  '3': 'rate-3',
  '4': 'rate-4',
}

const INTERACTIVE_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON', 'A'])

export interface KeyEventLike {
  key: string
  ctrlKey?: boolean
  metaKey?: boolean
  altKey?: boolean
  repeat?: boolean
  target?: EventTarget | null
}

/** True for an event the queue must not interpret (modifiers, repeat, a control). */
export function shouldIgnoreKeyEvent(event: KeyEventLike): boolean {
  if (event.ctrlKey || event.metaKey || event.altKey) return true
  if (event.repeat) return true
  const target = event.target as
    (EventTarget & { tagName?: string; isContentEditable?: boolean }) | null
  if (!target) return false
  if (target.isContentEditable) return true
  return (
    typeof target.tagName === 'string' &&
    INTERACTIVE_TAGS.has(target.tagName.toUpperCase())
  )
}

/** The action a key triggers in this phase, or ``null`` when it does nothing. */
export function shortcutFor(
  key: string,
  phase: ReviewPhase
): ReviewAction | null {
  if (key === ' ' || key === 'Spacebar') {
    return phase === 'ready' || phase === 'recording' || phase === 'recorded'
      ? 'toggle-recording'
      : null
  }
  if (key === 'Enter') {
    if (phase === 'recorded') return 'submit'
    if (phase === 'revealed') return 'next'
    return null
  }
  if (key === 'r' || key === 'R') {
    return phase === 'revealed' ? 'replay' : null
  }
  const rate = RATE_ACTIONS[key]
  return rate && phase === 'revealed' ? rate : null
}

export function ratingOfAction(action: ReviewAction): Rating | null {
  switch (action) {
    case 'rate-1':
      return 1
    case 'rate-2':
      return 2
    case 'rate-3':
      return 3
    case 'rate-4':
      return 4
    default:
      return null
  }
}
