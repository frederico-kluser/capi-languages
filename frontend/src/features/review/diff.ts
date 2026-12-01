import type { DeviationType, Rating, ReviewDeviation } from './queue'

/**
 * Presentation of the revealed difference (ROADMAP T4.3, criterion 1).
 *
 * The diff is the typed list the semantic grader returned in `review_result`
 * (Apêndice A.4): what the learner said, what the target expects, and the label of
 * the deviation type in Portuguese. It is not a word-level diff on purpose: the
 * rubric accepts natural paraphrases, so a character diff would mark correct
 * answers as wrong.
 */

export const DEVIATION_LABEL_PT: Record<DeviationType, string> = {
  missing_subject: 'sujeito ausente',
  missing_object: 'objeto ausente',
  wrong_preposition: 'preposição',
  literal_translation: 'tradução literal',
  tense_aspect: 'tempo/aspecto',
  missing_collocation: 'colocação',
  register: 'registro',
  other: 'ajuste',
}

export const RATING_LABEL_PT: Record<Rating, string> = {
  1: 'De novo',
  2: 'Difícil',
  3: 'Bom',
  4: 'Fácil',
}

export const RATING_HINT_PT: Record<Rating, string> = {
  1: 'não veio',
  2: 'veio com esforço',
  3: 'veio certo',
  4: 'veio imediato',
}

export interface DiffRow {
  type: DeviationType
  label: string
  quote: string
  expected: string
}

export function diffRows(deviations: ReviewDeviation[]): DiffRow[] {
  return deviations.map((item) => ({
    type: item.type,
    label: DEVIATION_LABEL_PT[item.type] ?? DEVIATION_LABEL_PT.other,
    quote: item.quote,
    expected: item.expected,
  }))
}

/** Portuguese decimal comma for a duration in seconds: `1,2 s`. */
export function formatSeconds(milliseconds: number): string {
  const seconds = Math.max(0, milliseconds) / 1000
  return `${seconds.toFixed(1).replace('.', ',')} s`
}

/** The next interval in the learner's words: `10 min`, `2 d`, `3 semanas`. */
export function formatInterval(seconds: number): string {
  const total = Math.max(0, seconds)
  const minute = 60
  const hour = 60 * minute
  const day = 24 * hour
  if (total < hour) {
    const minutes = Math.max(1, Math.round(total / minute))
    return `${minutes} min`
  }
  if (total < day) {
    const hours = Math.max(1, Math.round(total / hour))
    return `${hours} h`
  }
  const days = Math.round(total / day)
  if (days < 14) return `${days} ${days === 1 ? 'dia' : 'dias'}`
  if (days < 60) {
    const weeks = Math.round(days / 7)
    return `${weeks} ${weeks === 1 ? 'semana' : 'semanas'}`
  }
  const months = Math.round(days / 30)
  return `${months} ${months === 1 ? 'mês' : 'meses'}`
}

/**
 * The rubric's decision in Portuguese, without praise (ROADMAP §7 T4.3 prompt:
 * "sem elogios genéricos"). The backend already sends the factual sentence; this
 * only adds the label of the rule that fired.
 */
export function decisionLabel(matched: string | null): string | null {
  if (!matched) return null
  const labels: Record<string, string> = {
    again: 'rubrica: De novo',
    hard: 'rubrica: Difícil',
    easy: 'rubrica: Fácil',
    good: 'rubrica: Bom',
    default: 'rubrica: nota padrão',
  }
  return labels[matched] ?? null
}
