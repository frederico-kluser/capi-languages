'use client'

import Link from 'next/link'
import { WordBankPanel } from '@/features/words'

/** Vocabulary bank (ROADMAP T3.6 · T4.6). Entry point of the words area. */
export default function WordsPage() {
  return (
    <main className="mx-auto max-w-4xl space-y-6 p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-fl-fg text-xl font-semibold">Banco de palavras</h1>
        <nav className="flex gap-3 text-sm">
          <Link className="text-fl-accent underline-offset-4 hover:underline" href="/words/game">
            Jogar
          </Link>
          <Link
            className="text-fl-accent underline-offset-4 hover:underline"
            href="/words/ranking"
          >
            Ranking
          </Link>
        </nav>
      </header>
      <WordBankPanel />
    </main>
  )
}
