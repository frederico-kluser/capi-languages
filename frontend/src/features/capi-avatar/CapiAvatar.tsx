'use client'

import { useEffect, useMemo, useState } from 'react'
import { Anchor } from 'capi-animation-engine/render/Anchor'
import type { CharacterId } from 'capi-animation-engine/contracts/character'
import type { OutfitInput } from 'capi-animation-engine/contracts/outfit'

import { compileGesturePlan } from './gesture-plan'
import { useCapiVoiceOptional } from './CapiVoiceProvider'
import { useCapiLipSync, type CapiAudioSource } from './useCapiLipSync'
import { CAPI_LIPSYNC_FPS } from './useCapiLipSync'

/** Beats and hold of the single acting plan: ≈77 s, then it loops seamlessly. */
const PLAN_BEATS = 32
const PLAN_HOLD_MS = 2400

export interface CapiAvatarProps {
  /** Audio source when used outside <CapiVoiceProvider>. */
  source?: CapiAudioSource
  /** Engine character (9 ids); the product mascot is `capybara`. */
  character?: CharacterId
  /** Engine outfit preset or explicit pieces. */
  outfit?: OutfitInput
  /** Room for the avatar frame. */
  className?: string
  /** Deterministic seed of the acting plan (different sessions can vary it). */
  seed?: number
  /** Show the live viseme/intensity badge (used by the preview screen). */
  showStatus?: boolean
  /** Drive the gesture/lipsync clock. Disable it for static or test renders. */
  animated?: boolean
  /** Accessible title of the stage. */
  title?: string
}

/**
 * The Capi tutor avatar: the engine renders the capybara (poses, expressions,
 * breathing, blinking) and this component feeds it two independent streams:
 *
 * - **mouth:** the live viseme classified from the playing audio (lipsync.ts);
 * - **body:** **one** seeded gesture plan for the whole mount (gesture-plan.ts),
 *   looped with an idle return beat.
 *
 * The plan is deliberately stable. Recompiling it when the instantaneous speech
 * energy changed made the body snap to a different pose on every word (the
 * "animation changes all the time" bug); the mouth is the only thing that reacts
 * per audio frame, while the body keeps its timeline transitions.
 */
export function CapiAvatar({
  source = null,
  character = 'capybara',
  outfit = { preset: 'mundodev' },
  className,
  seed = 7,
  showStatus = false,
  animated = true,
  title = 'Capi',
}: CapiAvatarProps) {
  const shared = useCapiVoiceOptional()
  const local = useCapiLipSync(shared ? null : source)
  const lipSync = shared ?? local
  const { frame: speech } = lipSync

  const [nowMs, setNowMs] = useState(0)
  const [reducedMotion, setReducedMotion] = useState(false)

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return
    const query = window.matchMedia('(prefers-reduced-motion: reduce)')
    setReducedMotion(query.matches)
    const onChange = () => setReducedMotion(query.matches)
    query.addEventListener?.('change', onChange)
    return () => query.removeEventListener?.('change', onChange)
  }, [])

  const motionEnabled = animated && !reducedMotion

  useEffect(() => {
    if (!motionEnabled) return
    let raf = 0
    const started = performance.now()
    let lastTick = -1
    const tick = () => {
      const elapsed = performance.now() - started
      const tickIndex = Math.floor(elapsed / (1000 / CAPI_LIPSYNC_FPS))
      if (tickIndex !== lastTick) {
        lastTick = tickIndex
        setNowMs(elapsed)
      }
      raf = window.requestAnimationFrame(tick)
    }
    raf = window.requestAnimationFrame(tick)
    return () => window.cancelAnimationFrame(raf)
  }, [motionEnabled])

  // One plan per mount: built once, never swapped by speech energy or mood.
  const plan = useMemo(
    () =>
      compileGesturePlan({
        mood: 'explaining',
        seed,
        beats: PLAN_BEATS,
        holdMs: PLAN_HOLD_MS,
      }),
    [seed],
  )
  const durationMs = Math.max(1000, plan.durationMs)
  const timeInPlan = motionEnabled ? nowMs % durationMs : 0
  const frame = Math.floor((timeInPlan / 1000) * CAPI_LIPSYNC_FPS)

  return (
    <div className={className} data-capi-avatar="true" data-capi-plan={seed}>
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
          <span>plano: {seed}</span>
        </div>
      ) : null}
    </div>
  )
}
