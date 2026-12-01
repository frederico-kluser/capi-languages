'use client'

import { useCallback, useEffect, useState } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import {
  fetchRanking,
  patchWord,
  type BankWord,
  type RankItem,
  type RankingReport,
  type Tier,
} from './api'

/**
 * Ranking screen (ROADMAP §4.5, T4.6).
 *
 * The list is ordered by mastery and grouped in the four tiers §4.5 names:
 * **Dominada** (stability ≥ 21 days), **Consolidando** (3–21 days), **Aprendendo**
 * (< 3 days) and **Nova** (never played). The top shows how many words are in each
 * tier plus the personal records (words per minute, best streak, median reaction
 * time), and every row can be edited, suspended or archived without losing the
 * review history (§3.5).
 */

export interface WordRankingPorts {
  ranking?: () => Promise<RankingReport>
  patch?: (wordId: string, patch: Record<string, unknown>) => Promise<BankWord>
}

export const TIER_LABELS: Record<Tier, string> = {
  mastered: 'Dominada',
  consolidating: 'Consolidando',
  learning: 'Aprendendo',
  new: 'Nova',
}

const TIER_ORDER: Tier[] = ['mastered', 'consolidating', 'learning', 'new']

export function formatPercent(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return '—'
  return `${Math.round(value * 100)}%`
}

export function formatRt(rtMs: number | null): string {
  if (rtMs === null || !Number.isFinite(rtMs)) return '—'
  return `${(rtMs / 1000).toFixed(2).replace('.', ',')} s`
}

export interface WordRankingScreenProps {
  ports?: WordRankingPorts
  initialReport?: RankingReport
}

export function WordRankingScreen({
  ports,
  initialReport,
}: WordRankingScreenProps) {
  const [report, setReport] = useState<RankingReport | null>(
    initialReport ?? null
  )
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const reload = useCallback(async () => {
    const load = ports?.ranking ?? (() => fetchRanking())
    try {
      setReport(await load())
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }, [ports])

  useEffect(() => {
    if (initialReport) return
    void reload()
  }, [initialReport, reload])

  const change = useCallback(
    async (item: RankItem, patch: Record<string, unknown>) => {
      setBusy(true)
      setError(null)
      try {
        const update = ports?.patch ?? patchWord
        await update(item.wordId, patch)
        await reload()
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
      } finally {
        setBusy(false)
      }
    },
    [ports, reload]
  )

  const counts = report?.counts ?? {
    mastered: 0,
    consolidating: 0,
    learning: 0,
    new: 0,
  }
  const records = report?.records ?? null
  const attention = new Set(report?.needsAttention ?? [])

  return (
    <section
      className="border-fl-border bg-fl-surface border p-6"
      aria-label="Ranking de palavras"
    >
      <header className="border-fl-border mb-4 flex items-center gap-2 border-b pb-4">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Ranking de palavras
        </span>
        <span className="text-fl-label text-fl-muted-2 ml-auto font-mono tabular-nums">
          {report?.items.length ?? 0}
        </span>
      </header>

      <ul className="mb-4 grid grid-cols-2 gap-2 md:grid-cols-4">
        {TIER_ORDER.map((tier) => (
          <li
            key={tier}
            className="border-fl-border bg-fl-surface-2 border p-3"
          >
            <p className="text-fl-label text-fl-muted-2 font-mono uppercase">
              {TIER_LABELS[tier]}
            </p>
            <p
              className="text-fl-body font-mono tabular-nums"
              data-testid={`count-${tier}`}
            >
              {counts[tier]}
            </p>
          </li>
        ))}
      </ul>

      {records ? (
        <dl className="text-fl-caption text-fl-muted-2 mb-4 flex flex-wrap gap-4 font-mono">
          <div>
            <dt className="inline">palavras/min </dt>
            <dd className="inline tabular-nums">
              {records.wordsPerMinute === null
                ? '—'
                : records.wordsPerMinute.toFixed(2)}
            </dd>
          </div>
          <div>
            <dt className="inline">melhor sequência </dt>
            <dd className="inline tabular-nums">{records.bestStreak}</dd>
          </div>
          <div>
            <dt className="inline">mediana </dt>
            <dd className="inline tabular-nums">
              {formatRt(records.medianRtMs)}
            </dd>
          </div>
          <div>
            <dt className="inline">partidas </dt>
            <dd className="inline tabular-nums">{records.sessions}</dd>
          </div>
        </dl>
      ) : null}

      {attention.size > 0 ? (
        <p className="text-fl-caption text-fl-warning mb-3" role="status">
          {attention.size} palavra(s) precisam de atenção (acerto baixo nas
          últimas aparições).
        </p>
      ) : null}

      {error ? (
        <p className="text-fl-caption text-fl-error mb-3" role="alert">
          {error}
        </p>
      ) : null}

      {report && report.items.length === 0 ? (
        <p className="text-fl-caption text-fl-muted-2">
          Nenhuma palavra no banco ainda.
        </p>
      ) : null}

      {report && report.items.length > 0 ? (
        <ul className="divide-fl-border divide-y">
          {report.items.map((item) => (
            <li
              key={item.wordId}
              className="flex flex-wrap items-center gap-2 py-3"
            >
              <TargetLanguageText languageCode="en-GB" className="font-sans">
                {item.term}
              </TargetLanguageText>
              <span className="text-fl-caption text-fl-muted-2">
                {item.translationMain ?? '—'}
              </span>
              <span className="text-fl-label text-fl-muted-2 font-mono uppercase">
                {TIER_LABELS[item.tier]}
              </span>
              <span className="text-fl-caption text-fl-muted-2 font-mono tabular-nums">
                {item.stabilityDays === null
                  ? '—'
                  : `${item.stabilityDays.toFixed(1)} d`}
              </span>
              <span className="text-fl-caption text-fl-muted-2 font-mono tabular-nums">
                {formatPercent(item.accuracy)} ({item.appearances})
              </span>
              <span className="text-fl-caption text-fl-muted-2 font-mono tabular-nums">
                {formatRt(item.medianRtMs)}
              </span>
              {attention.has(item.wordId) ? (
                <span className="text-fl-label text-fl-warning font-mono uppercase">
                  atenção
                </span>
              ) : null}
              <span className="ml-auto flex flex-wrap gap-1">
                <button
                  type="button"
                  className="border-fl-border px-3 py-1 font-mono text-[10px] tracking-widest uppercase"
                  disabled={busy}
                  onClick={() =>
                    void change(item, {
                      status:
                        item.status === 'suspended' ? 'ready' : 'suspended',
                    })
                  }
                >
                  {item.status === 'suspended' ? 'Retomar' : 'Suspender'}
                </button>
                <button
                  type="button"
                  className="border-fl-border px-3 py-1 font-mono text-[10px] tracking-widest uppercase"
                  disabled={busy}
                  onClick={() => void change(item, { status: 'archived' })}
                >
                  Arquivar
                </button>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  )
}

export default WordRankingScreen
