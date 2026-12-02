/**
 * The modified 4/3/2 protocol as constants and pure helpers (ROADMAP T5.3).
 *
 * Canonical source: `content/protocols/four_three_two.yaml` (T0.4, read-only; a
 * parallel agent owns `content/`). The screen never invents timings: the 4/3/2 and
 * 3/2/1 minutes, the 3–5 chunks, the 2–3 corrections and the four rubric criteria
 * are copied here with this comment, and `tests/features/fluency-432` asserts them
 * against the canonical values. Nothing here calls the network.
 */

export const KIND = 'four_three_two'

export type ProtocolMode = 'full' | 'short'

export type RoundNumber = 1 | 2 | 3

export interface RoundSpec {
  readonly round: RoundNumber
  readonly minutes: number
  readonly seconds: number
}

/** Canonical `modes.*.rounds[].seconds` (4/3/2 and the 3/2/1 short day). */
export const ROUND_SECONDS: Readonly<Record<ProtocolMode, readonly [number, number, number]>> = {
  full: [240, 180, 120],
  short: [180, 120, 60],
}

export const ROUNDS: Readonly<Record<ProtocolMode, readonly RoundSpec[]>> = {
  full: [
    { round: 1, minutes: 4, seconds: 240 },
    { round: 2, minutes: 3, seconds: 180 },
    { round: 3, minutes: 2, seconds: 120 },
  ],
  short: [
    { round: 1, minutes: 3, seconds: 180 },
    { round: 2, minutes: 2, seconds: 120 },
    { round: 3, minutes: 1, seconds: 60 },
  ],
}

export const MODE_LABEL_PT: Readonly<Record<ProtocolMode, string>> = {
  full: 'Rodada completa 4/3/2',
  short: 'Modo curto 3/2/1',
}

/** Canonical `pre_chunks`: 3 to 5 formulaic chunks rehearsed out loud once. */
export const CHUNKS_MIN = 3
export const CHUNKS_MAX = 5

/** Canonical `corrections`: between rounds 1 and 2, always 2 or 3 self-repair prompts. */
export const CORRECTIONS_TARGET = 2
export const CORRECTIONS_MAX = 3

/** The time signals while the tutor is silent (proposal for `config/flags.yaml`). */
export const SIGNAL_SECONDS: readonly number[] = [60, 30, 10]

/** Canonical `self_assessment`: four criteria, 1 to 4, after round 3. */
export const SCALE_MIN = 1
export const SCALE_MAX = 4
export const SCALE: readonly number[] = [1, 2, 3, 4]

export interface RubricCriterion {
  readonly id: string
  readonly labelPt: string
  readonly anchorLowPt: string
  readonly anchorHighPt: string
}

/**
 * The four criteria of `content/protocols/four_three_two.yaml`
 * (`self_assessment.criteria[].label_pt` / anchors). The screen shows the anchors,
 * never generic praise: the learner marks what actually happened.
 */
export const RUBRIC_CRITERIA: readonly RubricCriterion[] = [
  {
    id: 'pauses_mid_clause',
    labelPt: 'Pausas no meio da oração',
    anchorLowPt: '1 — paro no meio da oração para buscar palavra em quase toda frase.',
    anchorHighPt: '4 — pauso só em fronteira de oração, e para respirar.',
  },
  {
    id: 'speech_rate',
    labelPt: 'Velocidade (palavras por minuto)',
    anchorLowPt: '1 — mais lento que a rodada anterior; o tempo curto me obriga a cortar conteúdo.',
    anchorHighPt:
      '4 — mesma quantidade de conteúdo em menos tempo, sem acelerar a ponto de perder clareza.',
  },
  {
    id: 'repair_fillers',
    labelPt: 'Fillers e autorreparos',
    anchorLowPt: "1 — muitos 'um/uh' e recomeços para corrigir a própria frase.",
    anchorHighPt: '4 — zero recomeço; quando erro, conserto na palavra seguinte.',
  },
  {
    id: 'target_chunks',
    labelPt: 'Os chunks-alvo saíram inteiros',
    anchorLowPt: '1 — usei 0 ou 1 dos blocos preparados.',
    anchorHighPt: '4 — usei os 3–5 blocos inteiros, no lugar certo.',
  },
]

export interface ProtocolPlan {
  readonly topic: string
  readonly angles: readonly [string, string, string]
  readonly chunks: readonly string[]
}

/** Seconds of one round of `mode` (the timer's denominator). */
export function roundSeconds(mode: ProtocolMode, round: RoundNumber): number {
  return ROUND_SECONDS[mode][round - 1]
}

/** `3:07` for remaining time; `+0:12` after the round deadline. */
export function formatTimer(remainingSeconds: number): string {
  const safe = Number.isFinite(remainingSeconds) ? remainingSeconds : 0
  const overrun = safe < 0
  const total = Math.floor(Math.abs(safe))
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  const body = `${minutes}:${String(seconds).padStart(2, '0')}`
  return overrun ? `+${body}` : body
}

/** How much of the round has elapsed, clamped to `0..1` (progress bar). */
export function timerProgress(elapsedSeconds: number, totalSeconds: number): number {
  if (!Number.isFinite(totalSeconds) || totalSeconds <= 0) return 1
  return Math.max(0, Math.min(elapsedSeconds / totalSeconds, 1))
}

/**
 * The time signals crossed between two instants of the same round.
 *
 * The tutor stays silent while the learner speaks, so these are the only moments
 * the screen may say something during a delivery.
 */
export function signalsBetween(
  previousElapsedS: number,
  elapsedS: number,
  totalSeconds: number,
  thresholds: readonly number[] = SIGNAL_SECONDS
): number[] {
  const previous = Math.max(0, previousElapsedS)
  const current = Math.max(previous, elapsedS)
  return thresholds
    .filter((threshold) => {
      const at = totalSeconds - threshold
      return at > previous && at <= current
    })
    .sort((left, right) => right - left)
}

/** `'1 minuto restante'` / `'30 segundos restantes'` (factual, no praise). */
export function formatSignal(thresholdSeconds: number): string {
  if (thresholdSeconds >= 60) {
    const minutes = thresholdSeconds / 60
    return minutes === 1 ? '1 minuto restante' : `${minutes} minutos restantes`
  }
  return `${thresholdSeconds} segundos restantes`
}

/** Validate the setup step; returns the Portuguese reason or `null` when valid. */
export function validatePlan(plan: {
  topic: string
  angles: readonly string[]
  chunks: readonly string[]
}): string | null {
  const topic = plan.topic.trim()
  if (!topic) return 'Escolha um tema do seu domínio profissional.'
  const angles = plan.angles.map((angle) => angle.trim())
  if (angles.length !== 3 || angles.some((angle) => !angle)) {
    return 'Declare os três recortes do tema (A, B e C) antes de começar.'
  }
  if (new Set(angles.map((angle) => angle.toLowerCase())).size !== 3) {
    return 'Os três recortes precisam ser diferentes.'
  }
  const chunks = plan.chunks.map((chunk) => chunk.trim()).filter(Boolean)
  if (chunks.length < CHUNKS_MIN || chunks.length > CHUNKS_MAX) {
    return `Prepare de ${CHUNKS_MIN} a ${CHUNKS_MAX} chunks (você tem ${chunks.length}).`
  }
  if (new Set(chunks.map((chunk) => chunk.toLowerCase())).size !== chunks.length) {
    return 'Os chunks precisam ser diferentes.'
  }
  return null
}

/** Validate the rubric before it is submitted (all four criteria, 1 to 4). */
export function validateAssessment(scores: Readonly<Record<string, number>>): string | null {
  for (const criterion of RUBRIC_CRITERIA) {
    const value = scores[criterion.id]
    if (!Number.isInteger(value) || value < SCALE_MIN || value > SCALE_MAX) {
      return `Marque de ${SCALE_MIN} a ${SCALE_MAX} em todos os critérios (falta: ${criterion.labelPt}).`
    }
  }
  return null
}
