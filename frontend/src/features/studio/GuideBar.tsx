'use client'

import { formatGuideSpeed } from './view'

/**
 * Guided audio of the audited sentence at 0,75x / 1,0x / 1,15x (ROADMAP T6.1,
 * criteria 2 and 3).
 *
 * The clips are the ones the T3.4 worker cached; a speed without a rendered clip
 * is simply not offered (the backend lists only the objects that exist), so the
 * screen never hands the browser a URL that 404s. Selecting a speed also plays its
 * clip: the learner rehearses what they hear, and the take records the speed it was
 * shadowed at.
 */

export interface GuideBarProps {
  clips: { speed: number; url: string }[]
  selectedSpeed: number
  playingUrl: string | null
  onSelectSpeed: (speed: number) => void
  onPlay: (url: string) => void
  disabled?: boolean
}

export function GuideBar({
  clips,
  selectedSpeed,
  playingUrl,
  onSelectSpeed,
  onPlay,
  disabled = false,
}: GuideBarProps) {
  return (
    <section
      className="border-fl-border border p-3 sm:p-4"
      aria-label="Áudio-guia"
    >
      <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
        Áudio-guia
      </h3>
      {clips.length === 0 ? (
        <p className="text-fl-caption text-fl-muted-2 mt-2">
          O áudio-guia deste registro ainda não foi gerado. Grave mesmo assim: a
          comparação não depende dele.
        </p>
      ) : (
        <div className="mt-2 flex flex-wrap gap-2">
          {clips.map((clip) => {
            const playing = playingUrl === clip.url
            const selected = clip.speed === selectedSpeed
            return (
              <button
                key={clip.speed}
                type="button"
                disabled={disabled}
                aria-pressed={selected}
                className={`min-h-12 border px-4 py-2 font-mono text-xs tracking-widest uppercase disabled:opacity-60 ${
                  selected
                    ? 'border-fl-accent text-fl-fg bg-fl-surface-2'
                    : 'border-fl-border hover:bg-fl-surface-2'
                }`}
                onClick={() => {
                  onSelectSpeed(clip.speed)
                  onPlay(clip.url)
                }}
                aria-label={`Ouvir o áudio-guia em ${formatGuideSpeed(clip.speed)}`}
              >
                {formatGuideSpeed(clip.speed)}
                {playing ? ' · tocando' : ''}
              </button>
            )
          })}
        </div>
      )}
      <p className="text-fl-hint text-fl-muted-3 mt-2">
        Comece em 0,75x; quando a nota chegar a 80, o estúdio sobe para 1,0x.
        1,15x é escolha manual.
      </p>
    </section>
  )
}
