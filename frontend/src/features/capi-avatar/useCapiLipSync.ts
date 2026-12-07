'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { VoiceLipsync } from 'capi-animation-engine/core/live/lipsync'

import { CAPI_REST_FRAME, type CapiSpeechFrame } from './lipsync'

/** Audio that can drive the mouth of the avatar. */
export type CapiAudioSource = HTMLMediaElement | MediaStream | null

/** Frames per second of the live lipsync loop. */
export const CAPI_LIPSYNC_FPS = 30

const FRAME_MS = 1000 / CAPI_LIPSYNC_FPS
const ANALYSER_FFT_SIZE = 2048

interface ElementGraph {
  context: AudioContext
  node: MediaElementAudioSourceNode
  analyser: AnalyserNode
}

const elementGraphs = new WeakMap<HTMLMediaElement, ElementGraph>()

function audioContextClass(): typeof AudioContext | undefined {
  if (typeof window === 'undefined') return undefined
  const candidate =
    window.AudioContext ??
    (window as unknown as { webkitAudioContext?: typeof AudioContext })
      .webkitAudioContext
  return candidate
}

function graphForElement(element: HTMLMediaElement): ElementGraph | null {
  const existing = elementGraphs.get(element)
  if (existing) return existing
  const Context = audioContextClass()
  if (!Context) return null
  const context = new Context()
  const node = context.createMediaElementSource(element)
  const analyser = context.createAnalyser()
  analyser.fftSize = ANALYSER_FFT_SIZE
  node.connect(analyser)
  analyser.connect(context.destination)
  const graph = { context, node, analyser }
  elementGraphs.set(element, graph)
  return graph
}

interface StreamGraph {
  context: AudioContext
  node: MediaStreamAudioSourceNode
  analyser: AnalyserNode
}

function graphForStream(stream: MediaStream): StreamGraph | null {
  const Context = audioContextClass()
  if (!Context) return null
  const context = new Context()
  const node = context.createMediaStreamSource(stream)
  const analyser = context.createAnalyser()
  analyser.fftSize = ANALYSER_FFT_SIZE
  node.connect(analyser)
  // Never connect a microphone source to the destination: that would echo.
  return { context, node, analyser }
}

export interface CapiLipSyncState {
  frame: CapiSpeechFrame
  /** Monotonic frame counter at `CAPI_LIPSYNC_FPS`, for the avatar clock. */
  frameIndex: number
  /** True when a source is attached and the analysis loop is running. */
  active: boolean
  /** Resume the AudioContext from a user gesture (browser autoplay rules). */
  resume(): Promise<void>
}

const REST_STATE: CapiLipSyncState = {
  frame: CAPI_REST_FRAME,
  frameIndex: 0,
  active: false,
  resume: async () => {},
}

/**
 * Analyse a live audio source with the engine's own lipsync core
 * (`VoiceLipsync` / `VoiceMouth`, the same class behind `<AnchorMic>`).
 *
 * Attaching an element routes its sound through the Web Audio graph once (the
 * element keeps playing through `context.destination`); attaching a MediaStream
 * only analyses it (no echo). The loop runs at 30 fps and never touches React
 * state unless a frame changed, so a quiet avatar does not re-render.
 */
export function useCapiLipSync(source: CapiAudioSource): CapiLipSyncState {
  const [state, setState] = useState<CapiSpeechFrame>(CAPI_REST_FRAME)
  const [frameIndex, setFrameIndex] = useState(0)
  const graphRef = useRef<{
    graph: ElementGraph | StreamGraph
    stream: MediaStream | null
  } | null>(null)
  const resumeRef = useRef<() => Promise<void>>(async () => {})

  useEffect(() => {
    if (typeof window === 'undefined') return

    // jsdom (unit tests) has no MediaStream constructor: guard both globals.
    const isMediaElement =
      typeof HTMLMediaElement !== 'undefined' && source instanceof HTMLMediaElement
    const isStream = typeof MediaStream !== 'undefined' && source instanceof MediaStream
    const attached = isMediaElement
      ? { graph: graphForElement(source as HTMLMediaElement), stream: null }
      : isStream
        ? { graph: graphForStream(source as MediaStream), stream: source as MediaStream }
        : null

    graphRef.current =
      attached && attached.graph
        ? { graph: attached.graph, stream: attached.stream }
        : null
    if (!attached?.graph) {
      setState(CAPI_REST_FRAME)
      return
    }

    const graph = attached.graph
    const lipsync = new VoiceLipsync({ sampleRate: graph.context.sampleRate })
    const resume = async () => {
      if (graph.context.state === 'suspended') {
        await graph.context.resume()
      }
    }
    resumeRef.current = resume
    void resume()

    const samples = new Float32Array(graph.analyser.fftSize)
    let raf = 0
    let lastFrameAt = 0
    let frameIndexLocal = 0
    let cancelled = false

    const tick = (now: number) => {
      if (cancelled) return
      raf = window.requestAnimationFrame(tick)
      if (now - lastFrameAt < FRAME_MS) return
      lastFrameAt = now
      frameIndexLocal += 1

      graph.analyser.getFloatTimeDomainData(samples)
      const voice = lipsync.push(samples, now)
      const next: CapiSpeechFrame = {
        viseme: !voice.active
          ? 'rest'
          : voice.round > 0.5
            ? 'O'
            : voice.wide > 0.5
              ? 'E'
              : 'A',
        intensity: voice.open,
        speaking: voice.active,
        voiced: voice.open > 0.05,
        levelDb: voice.floorDb,
        mouth: voice.mouth,
        open: voice.open,
      }

      setFrameIndex(frameIndexLocal)
      setState((previous) =>
        previous.viseme === next.viseme &&
        Math.abs(previous.intensity - next.intensity) < 0.08 &&
        previous.speaking === next.speaking
          ? previous
          : next,
      )
    }

    raf = window.requestAnimationFrame(tick)
    return () => {
      cancelled = true
      window.cancelAnimationFrame(raf)
      graph.analyser.disconnect()
      graph.node.disconnect()
      if (attached.stream) {
        void graph.context.close()
      }
    }
  }, [source])

  const resume = useCallback(() => resumeRef.current(), [])

  const active = source !== null
  if (!active) return REST_STATE
  return { frame: state, frameIndex, active, resume }
}
