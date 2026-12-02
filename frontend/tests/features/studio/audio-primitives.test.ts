import { describe, expect, it, vi } from 'vitest'
import {
  MAX_TAKE_SECONDS,
  RecorderError,
  SingleAudioPlayer,
  TAKE_SAMPLE_RATE,
  TakeRecorder,
  barLevel,
  downsampleLevels,
  formatSpeed,
  levelOf,
  nearestSpeed,
  sortSpeeds,
} from '@/features/_shared/audio'

/**
 * Tests of the shared audio primitives (ROADMAP T6.1, §6.3).
 *
 * The recorder and the player run only through their injected ports: no
 * microphone, no AudioContext and no `<audio>` element — the same fakes the
 * studio component tests reuse.
 */

function levelFrame(value: number): Float32Array {
  return Float32Array.from([value, value, value, value])
}

function recorderHarness() {
  const state = {
    clock: 1_000,
    processor: null as {
      onaudioprocess:
        | ((event: {
            inputBuffer: { getChannelData(channel: number): Float32Array }
          }) => void)
        | null
      connect: () => void
      disconnect: () => void
    } | null,
    stoppedTracks: 0,
    closed: 0,
  }
  const context = {
    sampleRate: 48_000,
    createMediaStreamSource: () => ({ connect: () => undefined }),
    createScriptProcessor: () => {
      const processor = {
        onaudioprocess: null as
          | ((event: {
              inputBuffer: { getChannelData(channel: number): Float32Array }
            }) => void)
          | null,
        connect: () => undefined,
        disconnect: () => undefined,
      }
      state.processor = processor
      return processor
    },
    destination: {},
    close: async () => {
      state.closed += 1
    },
  }
  const createWav = vi.fn(async (samples: Float32Array, sampleRate: number) => {
    void samples
    void sampleRate
    return new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/wav' })
  })
  const recorder = new TakeRecorder({
    getUserMedia: async () => ({
      getTracks: () => [{ stop: () => (state.stoppedTracks += 1) }],
    }),
    createContext: () => context,
    createWav,
    now: () => state.clock,
    maxSeconds: MAX_TAKE_SECONDS,
  })
  return {
    recorder,
    createWav,
    get clock() {
      return state.clock
    },
    advance(milliseconds: number) {
      state.clock += milliseconds
    },
    speak(level = 0.5) {
      state.processor?.onaudioprocess?.({
        inputBuffer: { getChannelData: () => levelFrame(level) },
      })
    },
    get stoppedTracks() {
      return state.stoppedTracks
    },
    get closed() {
      return state.closed
    },
  }
}

describe('audio levels and waveform', () => {
  it('measures the RMS of a frame', () => {
    expect(levelOf(levelFrame(0))).toBe(0)
    expect(levelOf(levelFrame(0.5))).toBeCloseTo(0.5)
    expect(levelOf(new Float32Array())).toBe(0)
  })

  it('turns a level into a usable bar height', () => {
    expect(barLevel(0)).toBe(0)
    expect(barLevel(Number.NaN)).toBe(0)
    expect(barLevel(0.01)).toBeGreaterThanOrEqual(0.08)
    expect(barLevel(1)).toBe(1)
  })

  it('downsamples the levels into the requested number of bars', () => {
    const bars = downsampleLevels([0, 0.5, 0.5, 0.2], 4)

    expect(bars).toHaveLength(4)
    expect(bars[0]).toBe(0)
    expect(bars[1]).toBeGreaterThan(0)
  })

  it('keeps the peaks and handles an empty recording', () => {
    expect(downsampleLevels([], 3)).toEqual([0, 0, 0])
    const bars = downsampleLevels([0, 0.9, 0, 0.1], 2)
    expect(bars[0]).toBeGreaterThan(bars[1])
  })
})

describe('guided speeds', () => {
  it('formats a speed in pt-BR', () => {
    expect(formatSpeed(0.75)).toBe('0,75x')
    expect(formatSpeed(1)).toBe('1,0x')
    expect(formatSpeed(1.15)).toBe('1,15x')
  })

  it('sorts and deduplicates the canonical speeds', () => {
    expect(sortSpeeds([1.15, 0.75, 1, 1.15, 1.0])).toEqual([0.75, 1, 1.15])
  })

  it('falls back to the nearest rendered clip', () => {
    expect(nearestSpeed([0.75, 1.15], 1.0)).toBe(1.15)
    expect(nearestSpeed([0.75, 1.15], 1.2)).toBe(1.15)
    expect(nearestSpeed([], 1.0)).toBeNull()
  })
})

describe('TakeRecorder', () => {
  it('records one take as a WAV blob with its levels', async () => {
    const harness = recorderHarness()

    await harness.recorder.start()
    expect(harness.recorder.recording).toBe(true)
    harness.speak(0.4)
    harness.advance(50)
    harness.speak(0.2)
    harness.advance(1_500)
    const recording = await harness.recorder.stop()

    expect(harness.recorder.recording).toBe(false)
    expect(recording).not.toBeNull()
    expect(recording?.blob.type).toBe('audio/wav')
    expect(recording?.blob.size).toBe(3)
    expect(recording?.durationMs).toBe(1_550)
    expect(recording?.levels).toHaveLength(2)
    expect(recording?.levels[0]).toBeCloseTo(0.4, 5)
    expect(recording?.levels[1]).toBeCloseTo(0.2, 5)
    expect(harness.createWav).toHaveBeenCalledTimes(1)
    expect(harness.stoppedTracks).toBe(1)
    expect(harness.closed).toBe(1)
  })

  it('never reports a take without samples', async () => {
    const harness = recorderHarness()
    await harness.recorder.start()

    expect(await harness.recorder.stop()).toBeNull()
  })

  it('stops by itself at the passage cap', async () => {
    const harness = recorderHarness()
    await harness.recorder.start()
    harness.speak(0.5)

    harness.advance(MAX_TAKE_SECONDS * 1_000 + 10)
    harness.speak(0.5)
    await vi.waitFor(async () => {
      expect(harness.recorder.result).not.toBeNull()
    })

    expect(harness.recorder.recording).toBe(false)
    const recording = await harness.recorder.stop()
    expect(recording?.durationMs).toBeGreaterThanOrEqual(
      MAX_TAKE_SECONDS * 1_000
    )
  })

  it('wraps a refused microphone in a typed error', async () => {
    const recorder = new TakeRecorder({
      getUserMedia: async () => {
        throw new Error('Permission denied')
      },
    })

    await expect(recorder.start()).rejects.toBeInstanceOf(RecorderError)
  })

  it('cancels without producing a take', async () => {
    const harness = recorderHarness()
    await harness.recorder.start()
    harness.speak(0.3)

    harness.recorder.cancel()
    await vi.waitFor(() => {
      expect(harness.stoppedTracks).toBe(1)
    })
    expect(harness.recorder.recording).toBe(false)
    expect(await harness.recorder.stop()).not.toBeNull()
  })

  it('targets the canonical 16 kHz pipeline', () => {
    expect(TAKE_SAMPLE_RATE).toBe(16_000)
  })
})

describe('SingleAudioPlayer', () => {
  function playerHarness() {
    const states: Array<{ url: string | null; playing: boolean }> = []
    const errors: string[] = []
    const elements: Array<{
      url: string
      played: number
      paused: number
      play: () => Promise<void>
      pause: () => void
    }> = []
    let rejectNext = false
    const player = new SingleAudioPlayer({
      createAudio: (url) => {
        const element = {
          url,
          played: 0,
          paused: 0,
          play: async () => {
            if (rejectNext) {
              rejectNext = false
              throw new Error('autoplay refused')
            }
            element.played += 1
          },
          pause: () => {
            element.paused += 1
          },
        }
        elements.push(element)
        return element
      },
      onStateChange: (state) => states.push(state),
      onError: (url) => errors.push(url),
    })
    return {
      player,
      states,
      errors,
      elements,
      refuseNextPlay() {
        rejectNext = true
      },
    }
  }

  it('plays one clip at a time', async () => {
    const harness = playerHarness()

    expect(await harness.player.play('https://minio.test/a_0.75.mp3')).toBe(
      true
    )
    expect(harness.player.current).toEqual({
      url: 'https://minio.test/a_0.75.mp3',
      playing: true,
    })

    expect(await harness.player.play('https://minio.test/a_1.0.mp3')).toBe(true)
    expect(harness.elements[0].paused).toBe(1)
    expect(harness.elements[1].played).toBe(1)
    expect(harness.states.at(-1)).toEqual({
      url: 'https://minio.test/a_1.0.mp3',
      playing: true,
    })
  })

  it('toggles the clip that is already playing', async () => {
    const harness = playerHarness()
    await harness.player.play('https://minio.test/a_1.0.mp3')

    expect(await harness.player.toggle('https://minio.test/a_1.0.mp3')).toBe(
      false
    )
    expect(harness.player.current.playing).toBe(false)
  })

  it('reports a refused playback and stays silent', async () => {
    const harness = playerHarness()
    harness.refuseNextPlay()

    expect(await harness.player.play('https://minio.test/a_1.15.mp3')).toBe(
      false
    )
    expect(harness.errors).toEqual(['https://minio.test/a_1.15.mp3'])
    expect(harness.player.current).toEqual({ url: null, playing: false })
  })
})
