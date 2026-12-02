/**
 * Take recorder of the shared audio primitives (ROADMAP T6.1, §6.3).
 *
 * The studio records **one take per press**: a short sentence, rendered as the
 * PCM16 16 kHz mono WAV that the CAPT path (ADR-006) expects. Unlike the review
 * recorder of T4.3 there is no speech-onset measurement here — the studio scores
 * the take, not the latency — but the microphone level is sampled per frame so
 * the screen can draw a live meter and the take row keeps a small waveform.
 *
 * Audio hardware is reached only through {@link RecorderPorts}, so the whole class
 * runs under vitest with fakes.
 */

import { float32ToWav } from '@/lib/audio'
import { levelOf, MAX_TAKE_SECONDS, TAKE_SAMPLE_RATE } from './levels'

/** Frame of ~85 ms at 48 kHz, the node size the app already uses (T4.3). */
const FRAME_SIZE = 4096

export interface TakeRecording {
  blob: Blob
  /** Length of the recording in milliseconds. */
  durationMs: number
  /** RMS level of every captured frame (the waveform of the take). */
  levels: number[]
}

interface ProcessorLike {
  onaudioprocess:
    | ((event: {
        inputBuffer: { getChannelData(channel: number): Float32Array }
      }) => void)
    | null
  connect(node: unknown): void
  disconnect(): void
}

interface SourceLike {
  connect(node: unknown): void
}

export interface AudioContextLike {
  sampleRate: number
  createMediaStreamSource(stream: MediaStream): SourceLike
  createScriptProcessor(
    bufferSize: number,
    channels: number,
    outputs: number
  ): ProcessorLike
  destination: unknown
  close(): Promise<void>
}

export interface MediaStreamLike {
  getTracks(): Array<{ stop(): void }>
}

export interface RecorderPorts {
  getUserMedia?: (
    constraints: MediaStreamConstraints
  ) => Promise<MediaStreamLike>
  createContext?: () => AudioContextLike
  createWav?: (samples: Float32Array, sampleRate: number) => Promise<Blob>
  now?: () => number
  maxSeconds?: number
}

/** A recorder failure the screen can show (microphone denied, unsupported). */
export class RecorderError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'RecorderError'
  }
}

function defaultGetUserMedia(
  constraints: MediaStreamConstraints
): Promise<MediaStreamLike> {
  if (
    typeof navigator === 'undefined' ||
    !navigator.mediaDevices?.getUserMedia
  ) {
    return Promise.reject(
      new RecorderError('Este navegador não expõe o microfone (mediaDevices)')
    )
  }
  return navigator.mediaDevices.getUserMedia(
    constraints
  ) as unknown as Promise<MediaStreamLike>
}

function defaultCreateContext(): AudioContextLike {
  const Ctor = (globalThis as { AudioContext?: new () => AudioContextLike })
    .AudioContext
  if (!Ctor) throw new RecorderError('Este navegador não expõe a Web Audio API')
  return new Ctor()
}

/** Resample the samples to 16 kHz when the context runs at another rate. */
async function defaultCreateWav(
  samples: Float32Array,
  sampleRate: number
): Promise<Blob> {
  let pcm = samples
  if (sampleRate !== TAKE_SAMPLE_RATE) {
    const OfflineCtor = (
      globalThis as {
        OfflineAudioContext?: new (
          channels: number,
          length: number,
          rate: number
        ) => unknown
      }
    ).OfflineAudioContext
    if (!OfflineCtor)
      throw new RecorderError('Este navegador não expõe OfflineAudioContext')
    const frames = Math.max(
      1,
      Math.ceil((samples.length * TAKE_SAMPLE_RATE) / sampleRate)
    )
    const offline = new OfflineCtor(1, frames, TAKE_SAMPLE_RATE) as {
      createBuffer(channels: number, length: number, rate: number): AudioBuffer
      createBufferSource(): {
        buffer: AudioBuffer | null
        connect(node: unknown): void
        start(): void
      }
      startRendering(): Promise<AudioBuffer>
      destination: unknown
    }
    const buffer = offline.createBuffer(1, samples.length, sampleRate)
    buffer.getChannelData(0).set(samples)
    const source = offline.createBufferSource()
    source.buffer = buffer
    source.connect(offline.destination)
    source.start()
    const rendered = await offline.startRendering()
    pcm = rendered.getChannelData(0)
  }
  return new Blob([float32ToWav(pcm, TAKE_SAMPLE_RATE)], {
    type: 'audio/wav',
  })
}

function concat(chunks: Float32Array[]): Float32Array {
  const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0)
  const merged = new Float32Array(length)
  let offset = 0
  for (const chunk of chunks) {
    merged.set(chunk, offset)
    offset += chunk.length
  }
  return merged
}

export class TakeRecorder {
  private readonly ports: Required<RecorderPorts>
  private stream: MediaStreamLike | null = null
  private context: AudioContextLike | null = null
  private processor: ProcessorLike | null = null
  private chunks: Float32Array[] = []
  private levels: number[] = []
  private startedAtMs = 0
  private stoppedAtMs = 0
  private autoStop: Promise<TakeRecording | null> | null = null
  private pendingResult: TakeRecording | null = null

  constructor(ports: RecorderPorts = {}) {
    this.ports = {
      getUserMedia: ports.getUserMedia ?? defaultGetUserMedia,
      createContext: ports.createContext ?? defaultCreateContext,
      createWav: ports.createWav ?? defaultCreateWav,
      now: ports.now ?? (() => Date.now()),
      maxSeconds: ports.maxSeconds ?? MAX_TAKE_SECONDS,
    }
  }

  get recording(): boolean {
    return this.processor !== null
  }

  /** RMS of every frame captured so far (a copy: safe to render). */
  get levelHistory(): ReadonlyArray<number> {
    return this.levels
  }

  /** Elapsed seconds of the running take (0 when idle). */
  get elapsedMs(): number {
    if (!this.processor) return 0
    return Math.max(0, this.ports.now() - this.startedAtMs)
  }

  /** The take the recorder stopped by itself at the passage cap, if any. */
  get result(): TakeRecording | null {
    return this.pendingResult
  }

  /** Ask for the microphone and start capturing one take. */
  async start(): Promise<void> {
    if (this.processor) return
    this.chunks = []
    this.levels = []
    this.pendingResult = null
    this.autoStop = null
    let stream: MediaStreamLike
    try {
      stream = await this.ports.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      })
    } catch (error) {
      throw error instanceof RecorderError
        ? error
        : new RecorderError('Não foi possível acessar o microfone')
    }
    let context: AudioContextLike
    try {
      context = this.ports.createContext()
    } catch (error) {
      stream.getTracks().forEach((track) => track.stop())
      throw error instanceof RecorderError
        ? error
        : new RecorderError('Não foi possível abrir a Web Audio API')
    }
    this.stream = stream
    this.context = context
    this.startedAtMs = this.ports.now()
    const source = context.createMediaStreamSource(
      stream as unknown as MediaStream
    )
    const processor = context.createScriptProcessor(FRAME_SIZE, 1, 1)
    processor.onaudioprocess = (event) => {
      const frame = event.inputBuffer.getChannelData(0)
      this.chunks.push(new Float32Array(frame))
      this.levels.push(levelOf(frame))
      const elapsed = this.ports.now() - this.startedAtMs
      if (elapsed >= this.ports.maxSeconds * 1000 && !this.autoStop) {
        this.autoStop = this.release().then((recording) => {
          this.pendingResult = recording
          return recording
        })
      }
    }
    source.connect(processor)
    processor.connect(context.destination)
    this.processor = processor
  }

  /** Stop capturing and render the clip; `null` when nothing was recorded. */
  async stop(): Promise<TakeRecording | null> {
    if (this.autoStop) return this.autoStop
    return this.release()
  }

  /** Drop the microphone without producing a clip (navigation, unmount). */
  cancel(): void {
    void this.release().then((recording) => {
      this.pendingResult = recording
    })
  }

  private async release(): Promise<TakeRecording | null> {
    const processor = this.processor
    if (!processor) return this.pendingResult
    this.processor = null
    processor.onaudioprocess = null
    processor.disconnect()
    const context = this.context
    this.context = null
    const sampleRate = context?.sampleRate ?? TAKE_SAMPLE_RATE
    const stoppedAtMs = this.ports.now()
    this.stoppedAtMs = stoppedAtMs
    if (context) await context.close().catch(() => undefined)
    this.stream?.getTracks().forEach((track) => track.stop())
    this.stream = null
    if (this.chunks.length === 0) return null
    const samples = concat(this.chunks)
    const levels = [...this.levels]
    this.chunks = []
    this.levels = []
    const blob = await this.ports.createWav(samples, sampleRate)
    return {
      blob,
      durationMs: Math.max(0, Math.round(stoppedAtMs - this.startedAtMs)),
      levels,
    }
  }
}
