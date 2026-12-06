'use client'

import { createContext, useContext, useState, type ReactNode } from 'react'

import { useCapiLipSync, type CapiAudioSource, type CapiLipSyncState } from './useCapiLipSync'

/**
 * Shares one live lipsync pipeline between the screen that plays tutor audio and
 * the avatar that renders it. Any component can hand its `<audio>`/MediaStream to
 * `setSource` (`useCapiVoice().setSource(el)`), so players do not know the avatar
 * and the avatar does not know the players.
 */

export interface CapiVoiceValue extends CapiLipSyncState {
  source: CapiAudioSource
  setSource(source: CapiAudioSource): void
}

const CapiVoiceContext = createContext<CapiVoiceValue | null>(null)

export interface CapiVoiceProviderProps {
  children: ReactNode
  /** Initial source (optional; a player can register later). */
  source?: CapiAudioSource
}

export function CapiVoiceProvider({ children, source: initial = null }: CapiVoiceProviderProps) {
  const [source, setSource] = useState<CapiAudioSource>(initial)
  const lipSync = useCapiLipSync(source)
  return (
    <CapiVoiceContext.Provider value={{ ...lipSync, source, setSource }}>
      {children}
    </CapiVoiceContext.Provider>
  )
}

/** The shared voice state; throws when no provider wraps the tree. */
export function useCapiVoice(): CapiVoiceValue {
  const value = useContext(CapiVoiceContext)
  if (!value) {
    throw new Error('useCapiVoice must be used inside <CapiVoiceProvider>')
  }
  return value
}

/** Optional variant for components that can work without the provider. */
export function useCapiVoiceOptional(): CapiVoiceValue | null {
  return useContext(CapiVoiceContext)
}

