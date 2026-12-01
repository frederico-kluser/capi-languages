'use client'

import Link from 'next/link'
import { WordRankingScreen } from '@/features/words'

/** Words ranking with mastery tiers (ROADMAP T4.6). */
export default function WordRankingPage() {
  return (
    <main className="p-6">
      <div className="mx-auto mb-4 max-w-4xl text-sm">
        <Link className="text-fl-accent underline-offset-4 hover:underline" href="/words">
          ← Banco de palavras
        </Link>
      </div>
      <WordRankingScreen />
    </main>
  )
}
