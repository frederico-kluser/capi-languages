'use client'

import { ReviewQueue } from '@/features/review'
import { useLanguageStore } from '@/store/language'

/**
 * Oral review queue (ROADMAP T4.3).
 *
 * The STT route is study-plan owned (§3.1), so the page hands the active plan to
 * the queue. Without a plan the queue says so instead of recording audio it
 * cannot transcribe.
 */
export default function ReviewPage() {
  const language = useLanguageStore((s) => s.activeLanguage)
  const studyPlanId = useLanguageStore(
    (s) => s.userLanguages.find((l) => l.is_active)?.plan?.id
  )

  return (
    <main className="p-6">
      <ReviewQueue studyPlanId={studyPlanId} languageCode={language?.code} />
    </main>
  )
}
