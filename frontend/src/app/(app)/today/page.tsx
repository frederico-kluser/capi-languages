'use client'

import { TodayScreen } from '@/features/today'

/**
 * "Hoje" (ROADMAP T4.4, v1).
 *
 * Route seam owned by the orchestrator: the feature owns the screen, the plan is
 * T7.1's. Until then the feature says "ainda não disponível" instead of inventing
 * numbers.
 */
export default function TodayPage() {
  return (
    <main className="p-6">
      <TodayScreen />
    </main>
  )
}
