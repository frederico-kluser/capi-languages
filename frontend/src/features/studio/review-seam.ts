/**
 * Seam between the oral review queue (T4.3) and the Take Studio (T6.1).
 *
 * ROADMAP §7 T6.1 asks the studio to open **automatically when the oral review
 * gives Again or Hard**. T4.3 is already merged and its reveal screen
 * (`frontend/src/features/review/RevealPanel.tsx`) is not rewritten by this task:
 * the contract between the two features is this pure module.
 *
 * How the review queue mounts the studio (documented seam, no T4.3 edit):
 *
 * ```tsx
 * import { shouldOpenTakeStudio } from '@/features/studio'
 * import { TakeStudio } from '@/features/studio'
 *
 * const finalRating = override?.rating ?? logged.rating
 * if (shouldOpenTakeStudio(finalRating)) {
 *   // navigate to the studio page (or mount it in a panel/drawer) with:
 *   //   <TakeStudio cardId={logged.cardId} initialRegister="casual" />
 * }
 * ```
 *
 * The mapping is the FSRS rating scale of ADR-011: `1` (Again) and `2` (Hard)
 * require a new take; `3` (Good) and `4` (Easy) do not. Nothing here imports the
 * review feature, so the dependency direction stays review → studio.
 */

/** FSRS ratings of the spoken card (T4.3, ADR-011). */
export type ReviewRating = 1 | 2 | 3 | 4

/** Again — the rubric asks for a new take. */
export const RATING_AGAIN: ReviewRating = 1

/** Hard — the rubric asks for a new take. */
export const RATING_HARD: ReviewRating = 2

/** The ratings whose review opens the studio (ROADMAP T6.1 criterion 5). */
export const STUDIO_TRIGGER_RATINGS: readonly ReviewRating[] = [
  RATING_AGAIN,
  RATING_HARD,
]

/** True when a final review rating must open the Take Studio. */
export function shouldOpenTakeStudio(
  rating: number | null | undefined
): boolean {
  if (rating === null || rating === undefined) return false
  return STUDIO_TRIGGER_RATINGS.includes(rating as ReviewRating)
}

/**
 * The trigger the review feature can hold on to while navigating.
 *
 * `register` is the register of the reviewed sentence, so the studio opens on the
 * take the learner just rehearsed instead of the default variant.
 */
export interface TakeStudioTrigger {
  cardId: string
  rating: ReviewRating
  register?: 'casual' | 'native' | 'formal'
}

/** The trigger of a review, or `null` when the studio must stay closed. */
export function takeStudioTrigger(
  cardId: string,
  rating: number | null | undefined,
  register?: 'casual' | 'native' | 'formal'
): TakeStudioTrigger | null {
  if (!shouldOpenTakeStudio(rating)) return null
  return {
    cardId,
    rating: rating as ReviewRating,
    ...(register ? { register } : {}),
  }
}
