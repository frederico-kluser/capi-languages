'use client'

import { ProgressScreen } from '@/features/progress'

/**
 * "Evolução" (ROADMAP T8.2).
 *
 * Route seam owned by the orchestrator: the feature owns the screen and the
 * backend routes it reads. It lives under `/progress/evolution` as an additive
 * page next to the upstream progress screen.
 */
export default function ProgressEvolutionPage() {
  return (
    <main className="p-4 sm:p-6">
      <ProgressScreen />
    </main>
  )
}
