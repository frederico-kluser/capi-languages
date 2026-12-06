import { describe, expect, it } from 'vitest'

import {
  compileGesturePlan,
  createRandom,
  moodFor,
  planGestureTimeline,
} from '@/features/capi-avatar/gesture-plan'

describe('Capi gesture plans', () => {
  it('is deterministic for the same seed and differs for another seed', () => {
    const first = planGestureTimeline({ mood: 'explaining', seed: 11 })
    const same = planGestureTimeline({ mood: 'explaining', seed: 11 })
    const other = planGestureTimeline({ mood: 'explaining', seed: 12 })
    expect(JSON.stringify(first)).toBe(JSON.stringify(same))
    expect(JSON.stringify(first)).not.toBe(JSON.stringify(other))
  })

  it('builds pose, expression, look and head tracks with a duration', () => {
    const plan = planGestureTimeline({ mood: 'explaining', seed: 3, beats: 8, holdMs: 2000 })
    expect(plan.durationMs).toBe(16_700)
    const kinds = plan.tracks.map((track) => track.kind)
    expect(kinds).toEqual(expect.arrayContaining(['pose', 'expression', 'look', 'head']))
    const poseTrack = plan.tracks.find((track) => track.kind === 'pose')
    expect(poseTrack && 'cues' in poseTrack ? poseTrack.cues.length : 0).toBe(9)
    if (poseTrack && 'cues' in poseTrack) {
      const last = poseTrack.cues[poseTrack.cues.length - 1]
      expect(last.atMs).toBe(16_000)
      expect(last.pose).toBe('idle')
    }
  })

  it('compiles a memoised engine timeline', () => {
    const first = compileGesturePlan({ mood: 'listening', seed: 5 })
    const second = compileGesturePlan({ mood: 'listening', seed: 5 })
    expect(first).toBe(second)
    expect(first.durationMs).toBeGreaterThan(0)
    expect(first.__compiled).toBe(true)
  })

  it('picks the mood from what the audio is doing', () => {
    expect(moodFor({ speaking: true, silenceMs: 0, energy: 0.4 })).toBe('explaining')
    expect(moodFor({ speaking: true, silenceMs: 0, energy: 0.99 })).toBe('celebrating')
    expect(moodFor({ speaking: false, silenceMs: 500, energy: 0 })).toBe('listening')
    expect(moodFor({ speaking: false, silenceMs: 9000, energy: 0 })).toBe('idle')
  })

  it('produces a uniform deterministic random sequence', () => {
    const random = createRandom(42)
    const values = Array.from({ length: 5 }, () => random())
    expect(values.every((value) => value >= 0 && value < 1)).toBe(true)
    const replay = createRandom(42)
    expect(values).toEqual(Array.from({ length: 5 }, () => replay()))
  })
})
