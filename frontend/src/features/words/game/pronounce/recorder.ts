/**
 * Microphone recorder of the optional pronunciation step (ROADMAP §4.5, T6.5).
 *
 * `MediaRecorder` gives the browser's compressed format (Opus/WebM on Chrome and
 * Firefox, AAC/MP4 on Safari); the backend only accepts the ADR-006 WAV (PCM16
 * 16 kHz mono), so the recording is decoded and re-encoded locally before the
 * upload. The component receives this as a `RecorderFactory` port, so tests
 * never open the microphone.
 */

import { encodeWordWav } from './wav'
import type { MicRecorder, RecordedWord, RecorderFactory } from './types'

/** MediaRecorder codecs in order of preference (first supported wins). */
const PREFERRED_MIME_TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']

type AudioContextConstructor = typeof AudioContext

function audioContextConstructor(): AudioContextConstructor | null {
  const scope = globalThis as typeof globalThis & {
    webkitAudioContext?: AudioContextConstructor
  }
  return scope.AudioContext ?? scope.webkitAudioContext ?? null
}

/** Convert any recorded container to the WAV the CAPT path validates. */
export async function decodeToWordWav(blob: Blob): Promise<Blob> {
  const Constructor = audioContextConstructor()
  if (!Constructor || typeof blob.arrayBuffer !== 'function') {
    throw new Error('este navegador não converte a gravação em WAV')
  }
  const context = new Constructor()
  try {
    const buffer = await context.decodeAudioData(await blob.arrayBuffer())
    const channels = Array.from({ length: buffer.numberOfChannels }, (_, index) =>
      buffer.getChannelData(index)
    )
    return encodeWordWav(channels, buffer.sampleRate)
  } finally {
    await context.close()
  }
}

function pickMimeType(): string | undefined {
  if (typeof MediaRecorder === 'undefined') return undefined
  return PREFERRED_MIME_TYPES.find((type) => MediaRecorder.isTypeSupported(type))
}

/** The real recorder: getUserMedia → MediaRecorder → WAV Blob. */
export const createMicRecorder: RecorderFactory = (): MicRecorder => {
  let recorder: MediaRecorder | null = null
  let stream: MediaStream | null = null
  let chunks: BlobPart[] = []
  let startedAt = 0

  const release = () => {
    stream?.getTracks().forEach((track) => track.stop())
    stream = null
    recorder = null
  }

  return {
    async start(): Promise<void> {
      if (recorder) return
      const mediaDevices = globalThis.navigator?.mediaDevices
      if (!mediaDevices?.getUserMedia) {
        throw new Error('microfone indisponível neste navegador')
      }
      stream = await mediaDevices.getUserMedia({ audio: true })
      const mimeType = pickMimeType()
      recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream)
      chunks = []
      recorder.ondataavailable = (event: BlobEvent) => {
        if (event.data.size > 0) chunks.push(event.data)
      }
      startedAt = Date.now()
      recorder.start()
    },

    async stop(): Promise<RecordedWord> {
      const current = recorder
      if (!current) throw new Error('nenhuma gravação em andamento')
      const finished = new Promise<void>((resolve) => {
        current.onstop = () => resolve()
      })
      current.stop()
      await finished
      const durationMs = Math.max(0, Date.now() - startedAt)
      const recorded = new Blob(chunks, { type: current.mimeType || 'audio/webm' })
      const blob = await decodeToWordWav(recorded)
      release()
      return { blob, durationMs }
    },

    cancel(): void {
      if (recorder && recorder.state !== 'inactive') recorder.stop()
      release()
      chunks = []
    },
  }
}
