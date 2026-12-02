'use client'

import { HumanScreen } from '@/features/human'

/**
 * "Tutor humano" (ROADMAP T7.5).
 *
 * Additive route seam owned by the orchestrator: the feature owns the screen and the
 * route only mounts it.  A nav/i18n entry is a separate orchestrator decision, so no
 * shared layout or translation file changes here.
 */
export default function HumanPage() {
  return <HumanScreen />
}
