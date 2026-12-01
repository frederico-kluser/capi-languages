'use client'

import { useParams } from 'next/navigation'
import { SessionReport } from '@/features/session-report'
import { useLanguageStore } from '@/store/language'

/**
 * Session report (ROADMAP T4.4): the screen the learner sees after
 * `insights.ready`, with the evidence of every finding and the accept / edit /
 * discard decision on each proposed card.
 */
export default function SessionReportPage() {
  const params = useParams<{ id: string }>()
  const language = useLanguageStore((s) => s.activeLanguage)

  return (
    <main className="p-6">
      <SessionReport sessionId={params.id} languageCode={language?.code} />
    </main>
  )
}
