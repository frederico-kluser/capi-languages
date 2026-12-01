import { float32ToWav } from '@/lib/audio'

/**
 * Recording of one spoken answer (ROADMAP T4.3).
 *
 * The measurement the rubric needs is the **speech onset**: the time from the cue
 * being shown to the first frame of speech, not the time until the learner pressed
 * the button. The recorder therefore samples the microphone level while it
 * records and marks the first frame whose RMS crosses
 * {@link SPEECH_ONSET_RMS}; `onsetLatencyMs` is that instant minus the cue
 * timestamp the queue hands over.
 *
 * The clip is rendered the way the rest of the app does it (`@/lib/audio`
 * `float32ToWav`, 16 kHz mono PCM16) because that is what the CAPT pipeline
 * (ADR-006) and the take browser expect. Audio hardware is reached only through
 * {@link RecorderPorts}, so the whole class runs under vitest with fakes.
 */

/** Level (RMS of a ~85 ms frame) above which the learner is considered speaking. */
export const SPEECH_ONSET_RMS = 0.02

/** Hard stop for one answer: a sentence takes a few seconds, not a minute. */
export const MAX_ANSWER_SECONDS = 30

/** Sampling rate of the uploaded clip (§3.9, ADR-006: PCM16 16 kHz mono). */
export const ANSWER_SAMPLE_RATE = 16_000

/** A frame of ~85 ms at 48 kHz; the node size the app already uses. */
const FRAME_SIZE = 4096

export interface AnswerRecording {
  blob: Blob
  /** Cue -> first speech frame, in milliseconds (never negative). */
  onsetLatencyMs: number
  durationMs: number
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
  onsetRms?: number
  maxSeconds?: number
}

function defaultGetUserMedia(
  constraints: MediaStreamConstraints
): Promise<MediaStreamLike> {
  if (
    typeof navigator === 'undefined' ||
    !navigator.mediaDevices?.getUserMedia
  ) {
    return Promise.reject(
      new Error('Este navegador não expõe o microfone (mediaDevices)')
    )
  }
  return navigator.mediaDevices.getUserMedia(
    constraints
  ) as unknown as Promise<MediaStreamLike>
}

function defaultCreateContext(): AudioContextLike {
  const Ctor = (globalThis as { AudioContext?: new () => AudioContextLike })
    .AudioContext
  if (!Ctor)
    throw new Error('Este navegador não expõe a Web Audio API (AudioContext)')
  return new Ctor()
}

/** Resample to {@link ANSWER_SAMPLE_RATE} and wrap the PCM in a WAV container. */
async function defaultCreateWav(
  samples: Float32Array,
  sampleRate: number
): Promise<Blob> {
  let pcm = samples
  if (sampleRate !== ANSWER_SAMPLE_RATE) {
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
      throw new Error('Este navegador não expõe OfflineAudioContext')
    const frames = Math.max(
      1,
      Math.ceil((samples.length * ANSWER_SAMPLE_RATE) / sampleRate)
    )
    const offline = new OfflineCtor(1, frames, ANSWER_SAMPLE_RATE) as {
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
  return new Blob([float32ToWav(pcm, ANSWER_SAMPLE_RATE)], {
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

function rms(frame: Float32Array): number {
  let total = 0
  for (let index = 0; index < frame.length; index += 1) {
    total += frame[index] * frame[index]
  }
  return frame.length === 0 ? 0 : Math.sqrt(total / frame.length)
}

export class AnswerRecorder {
  private readonly ports: Required<RecorderPorts>
  private stream: MediaStreamLike | null = null
  private context: AudioContextLike | null = null
  private processor: ProcessorLike | null = null
  private chunks: Float32Array[] = []
  private cueShownAtMs = 0
  private startedAtMs = 0
  private onsetAtMs: number | null = null

  constructor(ports: RecorderPorts = {}) {
    this.ports = {
      getUserMedia: ports.getUserMedia ?? defaultGetUserMedia,
      createContext: ports.createContext ?? defaultCreateContext,
      createWav: ports.createWav ?? defaultCreateWav,
      now: ports.now ?? (() => Date.now()),
      onsetRms: ports.onsetRms ?? SPEECH_ONSET_RMS,
      maxSeconds: ports.maxSeconds ?? MAX_ANSWER_SECONDS,
    }
  }

  get recording(): boolean {
    return this.processor !== null
  }

  /** True when the microphone never crossed the speech level. */
  get heardSpeech(): boolean {
    return this.onsetAtMs !== null
  }

  /**
   * Ask for the microphone and start capturing.
   *
   * ``cueShownAtMs`` is the instant the cue became visible: the onset latency is
   * measured from it, so it must be captured by the caller, not here.
   */
  async start(cueShownAtMs: number): Promise<void> {
    if (this.processor) return
    this.cueShownAtMs = cueShownAtMs
    this.chunks = []
    this.onsetAtMs = null
    const stream = await this.ports.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    })
    this.stream = stream
    const context = this.ports.createContext()
    this.context = context
    this.startedAtMs = this.ports.now()
    const source = context.createMediaStreamSource(
      stream as unknown as MediaStream
    )
    const processor = context.createScriptProcessor(FRAME_SIZE, 1, 1)
    processor.onaudioprocess = (event) => {
      const frame = event.inputBuffer.getChannelData(0)
      this.chunks.push(new Float32Array(frame))
      if (this.onsetAtMs === null && rms(frame) >= this.ports.onsetRms) {
        this.onsetAtMs = this.ports.now()
      }
      const elapsed = (this.ports.now() - this.startedAtMs) / 1000
      if (elapsed >= this.ports.maxSeconds) this.stop().catch(() => undefined)
    }
    source.connect(processor)
    processor.connect(context.destination)
    this.processor = processor
  }

  /** Stop capturing and render the clip; ``null`` when nothing was recorded. */
  async stop(): Promise<AnswerRecording | null> {
    const processor = this.processor
    if (!processor) return null
    this.processor = null
    processor.onaudioprocess = null
    processor.disconnect()
    const context = this.context
    this.context = null
    const sampleRate = context?.sampleRate ?? ANSWER_SAMPLE_RATE
    const stoppedAtMs = this.ports.now()
    if (context) await context.close().catch(() => undefined)
    this.stream?.getTracks().forEach((track) => track.stop())
    this.stream = null
    if (this.chunks.length === 0) return null
    const samples = concat(this.chunks)
    this.chunks = []
    const blob = await this.ports.createWav(samples, sampleRate)
    // Without a detected onset the recording start is the honest lower bound.
    const onsetAt = this.onsetAtMs ?? this.startedAtMs
    return {
      blob,
      onsetLatencyMs: Math.max(0, Math.round(onsetAt - this.cueShownAtMs)),
      durationMs: Math.max(0, Math.round(stoppedAtMs - this.startedAtMs)),
    }
  }

  /** Drop the microphone without producing a clip (navigation, unmount). */
  cancel(): void {
    const processor = this.processor
    this.processor = null
    if (processor) {
      processor.onaudioprocess = null
      processor.disconnect()
    }
    const context = this.context
    this.context = null
    if (context) void context.close().catch(() => undefined)
    this.stream?.getTracks().forEach((track) => track.stop())
    this.stream = null
    this.chunks = []
  }
}
