import { describe, expect, it } from 'vitest'
import type { AudioFeatures } from 'capi-animation-engine/core/speech/dsp'

import {
  CAPI_REST_FRAME,
  classifyFrame,
  holdViseme,
  intensityOf,
  levelWindow,
  pushLevel,
  quantile,
} from '@/features/capi-avatar/lipsync'

function features(partial: Partial<Record<keyof AudioFeatures, number>>): AudioFeatures {
  const base = {
    db: -20,
    voicing: 0.9,
    zcr: 0.02,
    hfr: 0.01,
    lfr: 0.9,
    flux: 0.1,
  }
  const value = { ...base, ...partial }
  const one = (n: number) => Float32Array.from([n])
  return {
    sampleRate: 48_000,
    hopMs: 10,
    frames: 1,
    durationMs: 10,
    db: one(value.db),
    voicing: one(value.voicing),
    f0: one(200),
    hfr: one(value.hfr),
    lfr: one(value.lfr),
    zcr: one(value.zcr),
    flux: one(value.flux),
    change: one(0.2),
    refDb: -16,
    floorDb: -60,
  }
}

const WINDOW = { floorDb: -50, refDb: -15 }

describe('Capi lipsync classifier', () => {
  it('closes the mouth on silence', () => {
    const frame = classifyFrame(features({ db: -120, voicing: 0, lfr: 0, hfr: 0 }), 0, WINDOW)
    expect(frame).toMatchObject({ viseme: 'rest', speaking: false, intensity: 0 })
  })

  it('maps a sibilant fricative to SZ', () => {
    const frame = classifyFrame(features({ voicing: 0, hfr: 0.7, zcr: 0.3, lfr: 0.05 }), 0, WINDOW)
    expect(frame.viseme).toBe('SZ')
  })

  it('maps a dark vowel to U and a mid vowel to A', () => {
    expect(classifyFrame(features({ lfr: 0.95, hfr: 0.01 }), 0, WINDOW).viseme).toBe('U')
    expect(classifyFrame(features({ lfr: 0.72, hfr: 0.05 }), 0, WINDOW).viseme).toBe('A')
  })

  it('maps a mid-open vowel to E and a bright one to the engine E viseme', () => {
    expect(classifyFrame(features({ lfr: 0.45, hfr: 0.05 }), 0, WINDOW).viseme).toBe('E')
    expect(classifyFrame(features({ lfr: 0.2, hfr: 0.25 }), 0, WINDOW).viseme).toBe('E')
  })

  it('uses the adaptive level window for mouth opening', () => {
    const quiet = intensityOf(-50, WINDOW)
    const loud = intensityOf(-15, WINDOW)
    expect(quiet).toBe(0)
    expect(loud).toBe(1)
    expect(levelWindow([-120, -60, -40, -30, -20]).floorDb).toBeLessThanOrEqual(-40)
  })

  it('keeps a viseme for the hold time and closes immediately on silence', () => {
    const first = holdViseme({ frame: CAPI_REST_FRAME, sinceMs: 0 }, CAPI_REST_FRAME, 0)
    const speaking = { ...CAPI_REST_FRAME, viseme: 'A' as const, speaking: true, intensity: 0.8 }
    const held = holdViseme(first, speaking, 10)
    expect(held.frame.viseme).toBe('A')
    const flicker = holdViseme(held, { ...speaking, viseme: 'E' }, 30)
    expect(flicker.frame.viseme).toBe('A')
    const closed = holdViseme(held, CAPI_REST_FRAME, 20)
    expect(closed.frame.viseme).toBe('rest')
  })

  it('bounds the dBFS history', () => {
    let history: number[] = []
    for (let index = 0; index < 200; index += 1) history = pushLevel(history, -index, 10)
    expect(history).toHaveLength(10)
    expect(quantile(history, 0.5)).toBeLessThan(0)
  })
})
