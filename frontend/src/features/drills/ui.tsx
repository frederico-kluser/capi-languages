import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { formatClock, type DrillSessionStatus } from './session'

/**
 * Small presentation pieces shared by the Drills screens (ROADMAP §7 T6.4).
 *
 * The visual system stays sober: `fl-*` tokens, monospace numbers, no praise
 * copy. Feedback is factual ("a sílaba tônica caiu 200 ms depois do original")
 * and the score bands follow the same 70/80 thresholds of the take studio (T6.1):
 * below 70 red, 70–79 amber, ≥ 80 plain.
 */

export type ScoreBand = 'weak' | 'attention' | 'ok'

export function scoreBand(score: number | null): ScoreBand {
  if (score === null || !Number.isFinite(score)) return 'ok'
  if (score < 70) return 'weak'
  if (score < 80) return 'attention'
  return 'ok'
}

export function scoreBandClass(band: ScoreBand): string {
  if (band === 'weak') return 'text-fl-error'
  if (band === 'attention') return 'text-fl-warning'
  return 'text-fl-fg'
}

export function formatScore(score: number | null): string {
  if (score === null || !Number.isFinite(score)) return '—'
  return String(Math.round(score))
}

export function formatSeconds(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return '—'
  return `${value.toFixed(2).replace('.', ',')} s`
}

export function DrillsCard({
  title,
  aside,
  children,
}: {
  title: string
  aside?: ReactNode
  children: ReactNode
}) {
  return (
    <section className="border-fl-border bg-fl-surface border p-4 sm:p-6">
      <header className="border-fl-border mb-3 flex items-center gap-2 border-b pb-3">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          {title}
        </h2>
        {aside ? <div className="ml-auto font-mono text-xs">{aside}</div> : null}
      </header>
      {children}
    </section>
  )
}

export function ScoreLine({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 font-mono text-sm">
      <span className="text-fl-muted-2">{label}</span>
      <span className="text-fl-fg tabular-nums">{value}</span>
    </div>
  )
}

export function FactNote({ children }: { children: ReactNode }) {
  return (
    <p className="text-fl-caption text-fl-muted-2 border-fl-border border-l-2 pl-3 font-sans leading-relaxed">
      {children}
    </p>
  )
}

export function SessionStatusBar({ session }: { session: DrillSessionStatus }) {
  if (session.ended) {
    return (
      <p
        className="border-fl-border bg-fl-surface-2 text-fl-error border p-3 font-mono text-xs"
        data-testid="drill-session-ended"
        role="status"
      >
        Sessão encerrada no teto de duração. Troque de trecho em outra sessão.
      </p>
    )
  }
  if (session.warning) {
    return (
      <p
        className="border-fl-border bg-fl-surface-2 text-fl-warning border p-3 font-mono text-xs"
        data-testid="drill-session-warning"
        role="status"
      >
        Aviso: sessão em {formatClock(session.elapsedMs)} — o protocolo pede 10 a 15
        minutos por sessão. Encerre em breve.
      </p>
    )
  }
  return null
}

export function PrimaryButton({
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      className="bg-fl-accent text-fl-accent-fg hover:bg-fl-accent/90 focus-visible:outline-fl-accent min-h-11 px-4 py-2 font-sans text-sm font-semibold disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2"
      {...props}
    >
      {children}
    </button>
  )
}

export function GhostButton({
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      className="border-fl-border text-fl-muted-2 hover:text-fl-fg min-h-11 border px-4 py-2 font-sans text-sm disabled:opacity-40"
      {...props}
    >
      {children}
    </button>
  )
}
