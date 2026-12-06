'use client'

import { useEffect, useMemo, useState } from 'react'
import { Anchor } from 'capi-animation-engine/render/Anchor'
import type { CharacterId } from 'capi-animation-engine/contracts/character'
import type { OutfitInput } from 'capi-animation-engine/contracts/outfit'

import { compileGesturePlan, moodFor, MOOD_LABEL_PT } from './gesture-plan'
import { useCapiVoiceOptional } from './CapiVoiceProvider'
import { useCapiLipSync, type CapiAudioSource } from './useCapiLipSync'
import { CAPI_LIPSYNC_FPS } from './useCapiLipSync'

/** Seconds per acting plan; a new seeded plan starts every `PLAN_ROTATE_MS`. */
const PLAN_ROTATE_MS = 20000

export interface CapiAvatarProps {
  /** Audio source when used outside <CapiVoiceProvider>. */
  source?: CapiAudioSource
  /** Engine character (9 ids); the product mascot is `capybara`. */
  character?: CharacterId
  /** Engine outfit preset or explicit pieces. */
  outfit?: OutfitInput
  /** Room for the avatar frame. */
  className?: string
  /** Deterministic seed of the acting plans; `time` rotation adds variation. */
  seed?: number
  /** Show the live viseme/mood badge (used by the preview screen). */
  showStatus?: boolean
  /** Accessible title of the stage. */
  title?: string
}

/**
 * The Capi tutor avatar: the engine renders the capybara (poses, expressions,
 * breathing, blinking) and this component feeds it two independent streams:
 *
 * - **mouth:** the live viseme classified from the playing audio (lipsync.ts);
 * - **body:** a seeded gesture plan (gesture-plan.ts) that changes with the mood
 *   of the scene and rotates every 20 s so the acting never repeats.
 */
export function CapiAvatar({
  source = null,
  character = 'capybara',
  outfit = { preset: 'mundodev' },
  className,
  seed = 7,
  showStatus = false,
  title = 'Capi',
}: CapiAvatarProps) {
  const shared = useCapiVoiceOptional()
  const local = useCapiLipSync(shared ? null : source)
  const lipSync = shared ?? local
  const { frame: speech } = lipSync

  const [nowMs, setNowMs] = useState(0)
  const [silenceMs, setSilenceMs] = useState(99999)

  useEffect(() => {
    let raf = 0
    const started = performance.now()
    const tick = () => {
      setNowMs(performance.now() - started)
      raf = window.requestAnimationFrame(tick)
    }
    raf = window.requestAnimationFrame(tick)
    return () => window.cancelAnimationFrame(raf)
  }, [])

  useEffect(() => {
    if (speech.speaking) {
      setSilenceMs(0)
      return
    }
    const id = window.setInterval(() => setSilenceMs((value) => Math.min(value + 250, 60000)), 250)
    return () => window.clearInterval(id)
  }, [speech.speaking])

  const mood = moodFor({ speaking: speech.speaking, silenceMs, energy: speech.intensity })
  const planSeed = seed + Math.floor(nowMs / PLAN_ROTATE_MS) * 131
  const plan = useMemo(() => compileGesturePlan({ mood, seed: planSeed }), [mood, planSeed])
  const durationMs = Math.max(1000, plan.durationMs)
  const timeInPlan = nowMs % durationMs
  const frame = Math.floor((timeInPlan / 1000) * CAPI_LIPSYNC_FPS)

  return (
    <div className={className} data-capi-avatar="true" data-capi-mood={mood}>
      <Anchor
        character={character}
        outfit={outfit}
        timeline={plan}
        frame={frame}
        fps={CAPI_LIPSYNC_FPS}
        speech={{ viseme: speech.viseme, intensity: speech.intensity }}
        auto={{ blink: true, breath: true, sway: true, micro: true }}
        width="100%"
        height="100%"
        title={title}
      />
      {showStatus ? (
        <div
          aria-live="off"
          className="text-fl-caption text-fl-muted-2 font-code mt-2 flex items-center gap-3 uppercase"
        >
          <span>viseme: {speech.viseme}</span>
          <span>intensidade: {speech.intensity.toFixed(2)}</span>
          <span>{MOOD_LABEL_PT[mood]}</span>
        </div>
      ) : null}
    </div>
  )
}
