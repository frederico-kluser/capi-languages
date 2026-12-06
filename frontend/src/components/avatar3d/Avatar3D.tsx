'use client'

import { useEffect, useState, useSyncExternalStore } from 'react'
import dynamic from 'next/dynamic'
import Image from 'next/image'
import { Loader2 } from 'lucide-react'
import type { Avatar3DAnimation } from '@/lib/avatar3d'

export type { Avatar3DAnimation } from '@/lib/avatar3d'

export interface Avatar3DSceneProps {
  animation: Avatar3DAnimation
  loop?: boolean
  onFinished?: () => void
  onReady?: () => void
  onError: () => void
}

function Placeholder({ onReady }: { onReady?: () => void }) {
  useEffect(() => {
    onReady?.()
  }, [onReady])

  return (
    <Image
      src="/logo.png"
      alt=""
      fill
      sizes="(min-width: 768px) 280px, 180px"
      className="object-contain p-2"
    />
  )
}

function Loading() {
  return (
    <Loader2
      aria-hidden="true"
      className="text-fl-muted-2 absolute top-1/2 left-1/2 size-6 -translate-x-1/2 -translate-y-1/2 animate-spin"
    />
  )
}

const Scene = dynamic<Avatar3DSceneProps>(
  () => import('./Avatar3DScene').catch(() => ({ default: Placeholder })),
  { ssr: false, loading: () => <Loading /> }
)

function subscribe(callback: () => void) {
  const query = window.matchMedia('(prefers-reduced-motion: reduce)')
  query.addEventListener('change', callback)
  return () => query.removeEventListener('change', callback)
}

export default function Avatar3D({
  animation,
  loop,
  onFinished,
  onReady,
  className = 'h-44 w-44 sm:h-52 sm:w-52 md:h-80 md:w-full',
}: Omit<Avatar3DSceneProps, 'onError'> & { className?: string }) {
  const [failed, setFailed] = useState(false)
  const reducedMotion = useSyncExternalStore(
    subscribe,
    () => window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    () => null
  )

  return (
    <div aria-hidden="true" className={`relative mx-auto ${className}`}>
      {reducedMotion === null ? null : reducedMotion || failed ? (
        <Placeholder onReady={onReady} />
      ) : (
        <Scene
          animation={animation}
          loop={loop}
          onFinished={onFinished}
          onReady={onReady}
          onError={() => setFailed(true)}
        />
      )}
    </div>
  )
}
