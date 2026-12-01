'use client'

import Link from 'next/link'
import { WordGameScreen } from '@/features/words'

/**
 * Listening minigame (ROADMAP T4.6). Pronunciation (step 3) stays off until T6.5.
 */
export default function WordGamePage() {
  return (
    <main className="p-6">
      <div className="mx-auto mb-4 max-w-3xl text-sm">
        <Link className="text-fl-accent underline-offset-4 hover:underline" href="/words">
          ← Banco de palavras
        </Link>
      </div>
      <WordGameScreen />
    </main>
  )
}
