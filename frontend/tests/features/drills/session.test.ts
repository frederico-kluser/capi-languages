import { describe, expect, it, vi, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import {
  createRecorder,
  formatClock,
  mediaRecorderSupported,
  RecorderError,
  repetitionStatus,
  sessionStatus,
  useDrillSession,
} from '@/features/drills'

/** Duration and repetition rules of the drills (content/protocols/shadowing.yaml). */

afterEach(() => {
  vi.useRealTimers()
})

describe('drill session rules', () => {
  it('formats the elapsed time as minutes and seconds', () => {
    expect(formatClock(0)).toBe('0:00')
    expect(formatClock(90_000)).toBe('1:30')
    expect(formatClock(-5)).toBe('0:00')
  })

  it('warns at 10 minutes and ends at 15', () => {
    const session: [number, number] = [10, 15]
    expect(sessionStatus(9 * 60_000, session).warning).toBe(false)
    expect(sessionStatus(10 * 60_000, session).warning).toBe(true)
    expect(sessionStatus(14 * 60_000, session).ended).toBe(false)
    expect(sessionStatus(15 * 60_000, session).ended).toBe(true)
    expect(sessionStatus(15 * 60_000, session).warning).toBe(false)
  })

  it('flags the 5–8 repetition window', () => {
    expect(repetitionStatus(4, 5, 8)).toEqual({
      count: 4,
      atCap: false,
      belowMinimum: true,
    })
    expect(repetitionStatus(5, 5, 8).belowMinimum).toBe(false)
    expect(repetitionStatus(8, 5, 8).atCap).toBe(true)
    expect(repetitionStatus(9, 5, 8).atCap).toBe(true)
  })

  it('tracks elapsed time and repetitions with an injected clock', () => {
    vi.useFakeTimers()
    let current = 1_000_000
    const now = () => current
    const { result } = renderHook(() =>
      useDrillSession({
        sessionMinutes: [10, 15],
        minRepetitions: 5,
        maxRepetitions: 8,
        now,
        tickMs: 1_000,
      })
    )
    act(() => result.current.start())
    expect(result.current.started).toBe(true)

    for (let index = 0; index < 8; index += 1) {
      act(() => result.current.registerRepetition())
    }
    expect(result.current.count).toBe(8)
    expect(result.current.atCap).toBe(true)

    current += 10 * 60_000
    act(() => {
      vi.advanceTimersByTime(1_000)
    })
    expect(result.current.warning).toBe(true)
    expect(result.current.ended).toBe(false)

    current += 5 * 60_000
    act(() => {
      vi.advanceTimersByTime(1_000)
    })
    expect(result.current.ended).toBe(true)

    act(() => result.current.reset())
    expect(result.current.started).toBe(false)
    expect(result.current.count).toBe(0)
    expect(result.current.elapsedMs).toBe(0)
  })

  it('does not start before the learner begins', () => {
    const { result } = renderHook(() =>
      useDrillSession({ sessionMinutes: [10, 15], maxRepetitions: 8 })
    )
    expect(result.current.started).toBe(false)
    expect(result.current.elapsedMs).toBe(0)
    expect(result.current.warning).toBe(false)
  })
})

describe('recorder port', () => {
  it('reports MediaRecorder as unavailable in a plain jsdom environment', () => {
    expect(mediaRecorderSupported()).toBe(false)
  })

  it('rejects with a typed error instead of touching an absent microphone', async () => {
    const recorder = createRecorder()
    await expect(recorder.start()).rejects.toBeInstanceOf(RecorderError)
  })
})
