import { formatSpeed, nearestSpeed, sortSpeeds } from '@/features/_shared/audio'
import type {
  GuideVariant,
  Progression,
  Register,
  StudioOpen,
  StudioRegister,
  TakeAudit,
  TakeEvaluation,
  WordAudit,
} from './types'

/**
 * Presentation helpers of the Take Studio (ROADMAP T6.1).
 *
 * Everything whose answer is not a React concern lives here: which sentence is on
 * screen, which guided clip is available, how a score is shown and which text the
 * word tooltip carries. Pure functions keep the component small and the vitest
 * suite honest.
 */

/** The three registers the selector offers, in the order the studio presents them. */
export const REGISTER_ORDER: StudioRegister[] = ['casual', 'native', 'formal']

export const REGISTER_LABEL_PT: Record<Register, string> = {
  target: 'Frase-alvo',
  casual: 'Casual',
  native: 'Nativo',
  formal: 'Formal',
}

export type ScoreTone = 'low' | 'mid' | 'high'

/** The ROADMAP bands as a tone: red below 70, amber 70–79, neutral from 80. */
export function scoreTone(score: number): ScoreTone {
  if (score < 70) return 'low'
  if (score < 80) return 'mid'
  return 'high'
}

/** `72,5` — the pt-BR form of a score with one decimal. */
export function formatScore(score: number): string {
  const rounded = Math.round(score * 10) / 10
  return rounded.toFixed(1).replace('.', ',')
}

/** `0,75x` (re-exported so the screens never format a speed themselves). */
export const formatGuideSpeed = formatSpeed

/** The variants of the studio that actually have text (a manual card has fewer). */
export function selectorVariants(studio: StudioOpen): GuideVariant[] {
  return REGISTER_ORDER.map((register) =>
    studio.variants.find((variant) => variant.register === register)
  ).filter((variant): variant is GuideVariant => variant !== undefined)
}

/** The register the studio opens on: latest take if selectable, else the first. */
export function initialRegister(
  studio: StudioOpen,
  fallback: StudioRegister = 'casual'
): Register {
  const variants = selectorVariants(studio)
  const latest = studio.latest?.register
  if (latest && variants.some((variant) => variant.register === latest))
    return latest
  if (variants.some((variant) => variant.register === fallback)) return fallback
  return variants[0]?.register ?? 'casual'
}

/** One variant by register (`undefined` when the card has no text for it). */
export function variantFor(
  studio: StudioOpen,
  register: Register
): GuideVariant | undefined {
  return studio.variants.find((variant) => variant.register === register)
}

/** The text the learner should rehearse for `register`. */
export function practiceText(studio: StudioOpen, register: Register): string {
  const variant = variantFor(studio, register)
  if (variant) return variant.text
  return studio.card.targetSentence
}

/** The guide clips of one register, ascending, with the fallback of the card target. */
export function guideClips(
  studio: StudioOpen,
  register: Register
): { speed: number; url: string }[] {
  const variant = variantFor(studio, register)
  if (variant && variant.audio.length > 0) return variant.audio
  const target = variantFor(studio, 'target')
  return target?.audio ?? []
}

/** The guided speeds the selector offers (the union of the progression's speeds). */
export function guideSpeeds(studio: StudioOpen, register: Register): number[] {
  const clips = guideClips(studio, register).map((clip) => clip.speed)
  return sortSpeeds(clips.length > 0 ? clips : studio.progression.guideSpeeds)
}

/** Clip URL of one speed, falling back to the closest rendered one. */
export function clipUrl(
  studio: StudioOpen,
  register: Register,
  speed: number
): string | null {
  const clips = guideClips(studio, register)
  if (clips.length === 0) return null
  const resolved = nearestSpeed(
    clips.map((clip) => clip.speed),
    speed
  )
  return clips.find((clip) => clip.speed === resolved)?.url ?? null
}

/**
 * The audited sentence on screen.
 *
 * A take is audited against **one** register, so the marks are shown only when the
 * selected register matches the audit's source (the last evaluation of this
 * session or the latest stored take). Otherwise the plain variant text is shown
 * and the learner records a new take in that register — never a mark borrowed from
 * another sentence.
 */
export interface DisplayedSentence {
  text: string
  audit: TakeAudit | null
  register: Register
  fromTake: boolean
}

export function displayedSentence(
  studio: StudioOpen,
  evaluation: TakeEvaluation | null,
  register: Register
): DisplayedSentence {
  const evaluated =
    evaluation?.take.register === register ? evaluation.take : null
  if (evaluated) {
    return {
      text: evaluated.audit.sentence,
      audit: evaluated.audit,
      register,
      fromTake: true,
    }
  }
  if (studio.latest && studio.latest.register === register) {
    return {
      text: studio.latest.audit.sentence,
      audit: studio.latest.audit,
      register,
      fromTake: true,
    }
  }
  return {
    text: practiceText(studio, register),
    audit: null,
    register,
    fromTake: false,
  }
}

/** The progression of the loop: the fresh evaluation wins over the opening state. */
export function currentProgression(
  studio: StudioOpen,
  evaluation: TakeEvaluation | null
): Progression {
  return evaluation?.progression ?? studio.progression
}

/** The history of the loop: the fresh evaluation wins over the opening state. */
export function currentHistory(
  studio: StudioOpen,
  evaluation: TakeEvaluation | null
) {
  return evaluation?.history ?? studio.history
}

/** The take whose score is shown: the fresh evaluation or the latest stored take. */
export function currentTake(
  studio: StudioOpen,
  evaluation: TakeEvaluation | null
) {
  return evaluation?.take ?? studio.latest
}

/** The speed the next take starts on after an evaluation (0,75x → 1,0x rule). */
export function nextGuideSpeed(
  studio: StudioOpen,
  register: Register,
  evaluation: TakeEvaluation | null
): number {
  const progression = currentProgression(studio, evaluation)
  const speeds = guideSpeeds(studio, register)
  return nearestSpeed(speeds, progression.nextSpeed) ?? progression.nextSpeed
}

/** Short pt-BR tooltip of one marked word: IPA expected vs heard and the PB tip. */
export function wordTooltip(word: WordAudit): string {
  const parts: string[] = [`${word.token}: ${formatScore(word.score ?? 0)}`]
  if (word.expectedIpa || word.heardIpa) {
    parts.push(
      `esperado /${word.expectedIpa ?? '—'}/ · ouvido /${word.heardIpa ?? '—'}/`
    )
  }
  if (word.pbHint) parts.push(word.pbHint)
  return parts.join(' · ')
}

/** The visible title of the tooltip, in Portuguese. */
export function wordTooltipTitle(word: WordAudit): string {
  if (word.mark === 'red') return 'Abaixo de 70 — corrija a pronúncia'
  if (word.mark === 'amber') return 'Entre 70 e 79 — quase lá'
  return 'Palavra auditada'
}

/** The fatigue notice of the repetition loop, or `null` when there is none. */
export function fatigueNotice(progression: Progression): string | null {
  if (!progression.fatigue && progression.reps < progression.maxReps)
    return null
  return (
    `Você repetiu este trecho ${progression.reps} vezes` +
    ` — o protocolo pede ${progression.minReps} a ${progression.maxReps}. ` +
    'Troque de trecho em vez de repetir de novo: repetir além disso cansa e fossiliza.'
  )
}

/** The success notice once the take reaches the rubric target score. */
export function targetNotice(progression: Progression): string | null {
  if (!progression.targetReached) return null
  return `Alvo atingido (${formatScore(progression.targetScore)}). Siga para o próximo trecho.`
}
