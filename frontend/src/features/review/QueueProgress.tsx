/**
 * Counters of the review session (ROADMAP T4.3: "mostra progresso
 * (restantes/feitos)" and "respeita o limite diário de novos cards").
 *
 * Reads only what the backend counted (`GET /reviews/due`), plus the local
 * position inside the queue of this screen.
 */

export interface QueueProgressProps {
  position: number
  total: number
  remaining: number
  doneToday: number
  newRemaining: number
  newLimit: number
}

export function QueueProgress({
  position,
  total,
  remaining,
  doneToday,
  newRemaining,
  newLimit,
}: QueueProgressProps) {
  const answered = Math.max(0, total - remaining)
  const percent =
    total === 0 ? 0 : Math.round((Math.min(answered, total) / total) * 100)

  return (
    <div className="border-fl-border bg-fl-surface-2 border p-3 sm:p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          Fila de hoje
        </span>
        <span className="text-fl-caption text-fl-muted-0 font-mono">
          {total === 0 ? '—' : `${Math.min(position, total)} de ${total}`}
        </span>
      </div>

      <div
        className="border-fl-border mt-2 h-1.5 w-full overflow-hidden border"
        role="progressbar"
        aria-label="Progresso da fila de revisão"
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={Math.min(answered, total)}
        aria-valuetext={`${answered} de ${total} respondidos`}
      >
        <div
          className="bg-fl-accent h-full transition-[width] duration-300"
          style={{ width: `${percent}%` }}
        />
      </div>

      <dl className="text-fl-caption mt-3 grid grid-cols-3 gap-2 font-mono">
        <div>
          <dt className="text-fl-muted-2 uppercase">Restantes</dt>
          <dd className="text-fl-fg">{remaining}</dd>
        </div>
        <div>
          <dt className="text-fl-muted-2 uppercase">Feitas hoje</dt>
          <dd className="text-fl-fg">{doneToday}</dd>
        </div>
        <div>
          <dt className="text-fl-muted-2 uppercase">Novas</dt>
          <dd className="text-fl-fg">
            {newRemaining}
            <span className="text-fl-muted-3">/{newLimit}</span>
          </dd>
        </div>
      </dl>
    </div>
  )
}

export default QueueProgress
