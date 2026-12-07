'use client'

import { useEffect, useState } from 'react'
import { Anchor } from 'capi-animation-engine/render/Anchor'
import type { ExpressionId, VisemeId } from 'capi-animation-engine/contracts/face'

/**
 * Legacy 3D animation names used by the app (chat header, landing bubbles and
 * onboarding tour). They are translated to engine poses/expressions below.
 */
export type CapiAvatarAnimation =
  | 'reposo'
  | 'saludo'
  | 'hablando'
  | 'pensando'
  | 'animando'
  | 'celebracion'
  | (string & {})

const POSES: Record<string, string> = {
  reposo: 'idle',
  saludo: 'openArms',
  hablando: 'explainOneHand',
  pensando: 'thinking',
  animando: 'explainWide',
  celebracion: 'celebrate',
}

const EXPRESSIONS: Record<string, ExpressionId> = {
  reposo: 'friendly',
  saludo: 'friendly',
  hablando: 'confident',
  pensando: 'thinking',
  animando: 'excited',
  celebracion: 'delighted',
}

/** A small viseme cycle so the tour audio visibly moves the mouth. */
const TALKING_VISEMES: readonly VisemeId[] = ['A', 'O', 'E', 'MBP', 'rest', 'U', 'TDNL', 'FV']
const TALKING_STEP_MS = 90
const GESTURE_DURATION_MS = 2200

export interface CapiEngineAvatarProps {
  animation?: CapiAvatarAnimation
  className?: string
  /** Kept for API compatibility with the old 3D avatar; SVG idles forever. */
  loop?: boolean
  title?: string
  onReady?: () => void
  onFinished?: () => void
}

/**
 * The Capi tutor rendered by `capi-animation-engine` (vector SVG, no WebGL, no
 * 3D model): the same capybara the voice conversation and the preview use.
 * Replaces the old `Avatar3D` surfaces with the engine avatar that already
 * ships lipsync.
 */
export function CapiEngineAvatar({
  animation = 'reposo',
  className,
  title = 'Capi',
  onReady,
  onFinished,
}: CapiEngineAvatarProps) {
  const talking = animation === 'hablando'
  const [visemeIndex, setVisemeIndex] = useState(0)
  const [reducedMotion, setReducedMotion] = useState(false)

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return
    const query = window.matchMedia('(prefers-reduced-motion: reduce)')
    setReducedMotion(query.matches)
    const onChange = () => setReducedMotion(query.matches)
    query.addEventListener?.('change', onChange)
    return () => query.removeEventListener?.('change', onChange)
  }, [])

  useEffect(() => {
    onReady?.()
    // `onReady` is a mount notification; re-running it on identity changes is
    // harmless because callers only flip an already-true flag.
  }, [onReady])

  useEffect(() => {
    if (!talking) return
    const id = window.setInterval(
      () => setVisemeIndex((index) => (index + 1) % TALKING_VISEMES.length),
      TALKING_STEP_MS,
    )
    return () => window.clearInterval(id)
  }, [talking])

  useEffect(() => {
    if (!onFinished || talking) return
    if (animation === 'reposo' || animation === 'pensando') return
    const id = window.setTimeout(() => onFinished(), GESTURE_DURATION_MS)
    return () => window.clearTimeout(id)
  }, [animation, onFinished, talking])

  const pose = POSES[animation] ?? 'presentBoth'
  const expression = EXPRESSIONS[animation] ?? 'friendly'

  return (
    <div className={className} role="img" aria-label={title}>
      <Anchor
        character="capybara"
        outfit={{ preset: 'mundodev' }}
        pose={pose}
        expression={expression}
        speech={
          talking
            ? { viseme: TALKING_VISEMES[visemeIndex], intensity: 0.8 }
            : undefined
        }
        auto={reducedMotion ? false : { blink: true, breath: true, sway: true, micro: true }}
        width="100%"
        height="100%"
        title={title}
      />
    </div>
  )
}
