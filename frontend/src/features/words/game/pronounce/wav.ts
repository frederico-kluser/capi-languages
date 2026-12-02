/**
 * WAV encoding of one spoken word (ROADMAP §3.9 / ADR-006: PCM16, 16 kHz, mono).
 *
 * The browser captures whatever the microphone/MediaRecorder gives it (Opus in
 * WebM, AAC in MP4…); the CAPT path of T5.1 and the T4.2 object store only accept
 * **WAV PCM16 16 kHz mono**, so the step converts locally before uploading. The
 * functions are pure and tested without an `AudioContext`.
 */

/** Sample rate the backend validates (ADR-006). */
export const WAV_SAMPLE_RATE = 16_000

/** WAV header size of a canonical PCM file. */
const WAV_HEADER_BYTES = 44

/** Mix every channel down to mono by averaging them. */
export function downmixToMono(channels: Float32Array[]): Float32Array {
  if (channels.length === 0) throw new Error('a gravação não tem canais de áudio')
  if (channels.length === 1) return channels[0]
  const length = Math.min(...channels.map((channel) => channel.length))
  const mono = new Float32Array(length)
  for (let index = 0; index < length; index += 1) {
    let sum = 0
    for (const channel of channels) sum += channel[index] ?? 0
    mono[index] = sum / channels.length
  }
  return mono
}

/** Resample with linear interpolation (the recording only feeds a CAPT probe). */
export function resampleLinear(
  samples: Float32Array,
  fromRate: number,
  toRate: number
): Float32Array {
  if (fromRate <= 0 || toRate <= 0) throw new Error('as taxas de amostragem devem ser positivas')
  if (samples.length === 0 || fromRate === toRate) return samples
  const ratio = fromRate / toRate
  const length = Math.max(1, Math.round(samples.length / ratio))
  const resampled = new Float32Array(length)
  for (let index = 0; index < length; index += 1) {
    const position = index * ratio
    const left = Math.floor(position)
    const right = Math.min(left + 1, samples.length - 1)
    const weight = position - left
    resampled[index] = samples[left] * (1 - weight) + samples[right] * weight
  }
  return resampled
}

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let index = 0; index < text.length; index += 1) {
    view.setUint8(offset + index, text.charCodeAt(index))
  }
}

/** PCM16 little-endian WAV of mono samples at `sampleRate`. */
export function encodeWav(
  samples: Float32Array,
  sampleRate: number = WAV_SAMPLE_RATE
): ArrayBuffer {
  if (samples.length === 0) throw new Error('a gravação está vazia')
  if (sampleRate <= 0) throw new Error('a taxa de amostragem deve ser positiva')
  const dataBytes = samples.length * 2
  const buffer = new ArrayBuffer(WAV_HEADER_BYTES + dataBytes)
  const view = new DataView(buffer)
  writeAscii(view, 0, 'RIFF')
  view.setUint32(4, 36 + dataBytes, true)
  writeAscii(view, 8, 'WAVE')
  writeAscii(view, 12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true) // PCM
  view.setUint16(22, 1, true) // mono
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true) // byte rate
  view.setUint16(32, 2, true) // block align
  view.setUint16(34, 16, true) // bits per sample
  writeAscii(view, 36, 'data')
  view.setUint32(40, dataBytes, true)
  let offset = WAV_HEADER_BYTES
  for (const sample of samples) {
    const clamped = Math.max(-1, Math.min(1, sample))
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true)
    offset += 2
  }
  return buffer
}

/** The upload Blob: downmix → resample to 16 kHz → PCM16 WAV. */
export function encodeWordWav(
  channels: Float32Array[],
  sampleRate: number
): Blob {
  const mono = downmixToMono(channels)
  const resampled = resampleLinear(mono, sampleRate, WAV_SAMPLE_RATE)
  return new Blob([encodeWav(resampled, WAV_SAMPLE_RATE)], { type: 'audio/wav' })
}
