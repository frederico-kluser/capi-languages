import { describe, expect, it } from 'vitest'
import {
  WAV_SAMPLE_RATE,
  downmixToMono,
  encodeWav,
  encodeWordWav,
  resampleLinear,
} from '@/features/words/game/pronounce'

/**
 * Unit tests of the WAV conversion of the optional pronunciation step (T6.5).
 *
 * The backend (T4.2 store, ADR-006) only accepts WAV PCM16 16 kHz mono, while the
 * browser records WebM/Opus or MP4/AAC. These tests prove the header, the
 * downmix, the resampling and the clipping without an `AudioContext`.
 */

function ascii(view: DataView, offset: number, length: number): string {
  let text = ''
  for (let index = 0; index < length; index += 1) {
    text += String.fromCharCode(view.getUint8(offset + index))
  }
  return text
}

describe('encodeWav', () => {
  it('writes the canonical PCM16 16 kHz mono header', () => {
    const samples = new Float32Array([0, 0.5, -0.5, 2, -2])
    const buffer = encodeWav(samples, WAV_SAMPLE_RATE)
    const view = new DataView(buffer)
    expect(ascii(view, 0, 4)).toBe('RIFF')
    expect(view.getUint32(4, true)).toBe(36 + samples.length * 2)
    expect(ascii(view, 8, 4)).toBe('WAVE')
    expect(ascii(view, 12, 4)).toBe('fmt ')
    expect(view.getUint32(16, true)).toBe(16)
    expect(view.getUint16(20, true)).toBe(1) // PCM
    expect(view.getUint16(22, true)).toBe(1) // mono
    expect(view.getUint32(24, true)).toBe(WAV_SAMPLE_RATE)
    expect(view.getUint32(28, true)).toBe(WAV_SAMPLE_RATE * 2)
    expect(view.getUint16(32, true)).toBe(2)
    expect(view.getUint16(34, true)).toBe(16)
    expect(ascii(view, 36, 4)).toBe('data')
    expect(view.getUint32(40, true)).toBe(samples.length * 2)
    expect(buffer.byteLength).toBe(44 + samples.length * 2)
  })

  it('clips samples outside [-1, 1] and keeps the sign', () => {
    const buffer = encodeWav(new Float32Array([0, 0.5, -0.5, 2, -2]), WAV_SAMPLE_RATE)
    const view = new DataView(buffer)
    expect(view.getInt16(44, true)).toBe(0)
    expect(view.getInt16(46, true)).toBe(16383)
    expect(view.getInt16(48, true)).toBe(-16384)
    expect(view.getInt16(50, true)).toBe(32767)
    expect(view.getInt16(52, true)).toBe(-32768)
  })

  it('rejects empty audio and invalid sample rates', () => {
    expect(() => encodeWav(new Float32Array(), WAV_SAMPLE_RATE)).toThrow(/vazia/)
    expect(() => encodeWav(new Float32Array([0.1]), 0)).toThrow(/positiva/)
  })
})

describe('resampleLinear', () => {
  it('returns the same samples when the rate does not change', () => {
    const samples = new Float32Array([0.1, 0.2, 0.3])
    expect(resampleLinear(samples, 16_000, 16_000)).toBe(samples)
  })

  it('downsamples 32 kHz to the 16 kHz of the audit format', () => {
    const samples = new Float32Array(32_000)
    for (let index = 0; index < samples.length; index += 1) {
      samples[index] = index / samples.length
    }
    const resampled = resampleLinear(samples, 32_000, 16_000)
    expect(resampled.length).toBe(16_000)
    expect(resampled[0]).toBeCloseTo(samples[0], 6)
  })

  it('keeps an empty recording empty and rejects impossible rates', () => {
    expect(resampleLinear(new Float32Array(), 44_100, 16_000).length).toBe(0)
    expect(() => resampleLinear(new Float32Array([0.1]), 0, 16_000)).toThrow(/positivas/)
    expect(() => resampleLinear(new Float32Array([0.1]), 44_100, 0)).toThrow(/positivas/)
  })
})

describe('downmixToMono', () => {
  it('averages every channel', () => {
    const mono = downmixToMono([
      new Float32Array([1, 0]),
      new Float32Array([0, 1]),
    ])
    expect(Array.from(mono)).toEqual([0.5, 0.5])
  })

  it('keeps a single channel untouched', () => {
    const channel = new Float32Array([0.25])
    expect(downmixToMono([channel])).toBe(channel)
  })

  it('rejects a recording without channels', () => {
    expect(() => downmixToMono([])).toThrow(/canais/)
  })
})

describe('encodeWordWav', () => {
  it('returns a 16 kHz mono WAV blob', () => {
    const channels = [
      new Float32Array(32_000).fill(0.25),
      new Float32Array(32_000).fill(0.25),
    ]
    const blob = encodeWordWav(channels, 32_000)
    expect(blob.type).toBe('audio/wav')
    expect(blob.size).toBe(44 + 16_000 * 2)
  })
})
