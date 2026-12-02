import { describe, expect, it, vi } from 'vitest'
import {
  EXT_TAKES_PATH,
  StudioApiError,
  fetchStudio,
  fetchTakeHistory,
  newIdempotencyKey,
  submitTake,
} from '@/features/studio/api'

/**
 * Tests of the Take Studio API client (ROADMAP T6.1, §3.7).
 *
 * A fake `fetch` verifies the wire contract of `GET /takes/{card_id}`,
 * `GET /takes/{card_id}/history` and `POST /takes` (multipart fields, the
 * `Idempotency-Key` header) and that the snake_case payload becomes the camelCase
 * contract of the studio.
 */

const CARD_ID = '11111111-1111-1111-1111-111111111111'
const TAKE_ID = '22222222-2222-2222-2222-222222222222'
const ATTEMPT_ID = '33333333-3333-3333-3333-333333333333'

const WIRE_AUDIT = {
  sentence: 'The ship left.',
  words: [
    {
      index: 0,
      token: 'The',
      word: 'the',
      score: 100,
      mark: 'none',
      expected_ipa: 'ðə',
      heard_ipa: 'ðə',
      taxonomy: null,
      rule: null,
      pb_hint: null,
    },
    {
      index: 1,
      token: 'ship',
      word: 'ship',
      score: 42,
      mark: 'red',
      expected_ipa: 'ʃɪp',
      heard_ipa: 'ʃip',
      taxonomy: 'vowel_collapse',
      rule: 'vowel_i_ih_merge',
      pb_hint: 'Tensa é longa e espalhada.',
    },
  ],
  deviations: [
    {
      taxonomy: 'vowel_collapse',
      word: 'ship',
      expected_ipa: 'ɪ',
      heard_ipa: 'i',
      score: 40,
      rule: 'vowel_i_ih_merge',
      pb_hint: 'Tensa é longa e espalhada.',
    },
  ],
  tips: ['Tensa é longa e espalhada.'],
  overall: {
    accuracy_score: 72,
    fluency_score: 88,
    completeness_score: 100,
    prosody_score: 81,
    pron_score: 78.4,
  },
}

const WIRE_TAKE = {
  take_id: TAKE_ID,
  card_id: CARD_ID,
  attempt_id: ATTEMPT_ID,
  register: 'casual',
  guide_speed: 0.75,
  score: 72,
  best_score: 72,
  is_best: true,
  target_reached: false,
  created_at: '2026-12-01T18:00:00Z',
  latency_ms: 820,
  requests: 2,
  audio_url: 'https://minio.test/takes/a/take.wav',
  audit: WIRE_AUDIT,
}

const WIRE_HISTORY = {
  takes: [
    {
      take_id: TAKE_ID,
      score: 72,
      register: 'casual',
      guide_speed: 0.75,
      created_at: '2026-12-01T18:00:00Z',
      latency_ms: 820,
      is_best: true,
    },
  ],
  count: 1,
  best_score: 72,
  best_take_id: TAKE_ID,
}

const WIRE_PROGRESSION = {
  guide_speeds: [0.75, 1.0, 1.15],
  target_score: 80,
  next_speed: 0.75,
  min_reps: 5,
  max_reps: 8,
  reps: 1,
  fatigue: false,
  suggest_other_passage: false,
  can_take_more: true,
  target_reached: false,
}

const WIRE_STUDIO = {
  card: {
    card_id: CARD_ID,
    status: 'active',
    prompt_cue: 'Peça o prazo revisado',
    target_sentence: 'The ship left.',
    target_ipa: 'ðə ʃɪp lɛft',
    pb_trap_tip: "'ship' — não 'sheep'.",
  },
  variants: [
    {
      register: 'target',
      text: 'The ship left.',
      audio: [{ speed: 1, url: 'https://minio.test/cards/a/target_1.mp3' }],
    },
    {
      register: 'casual',
      text: 'The ship took off.',
      audio: [
        { speed: 1, url: 'https://minio.test/cards/a/casual_1.mp3' },
        { speed: 0.75, url: 'https://minio.test/cards/a/casual_0.75.mp3' },
      ],
    },
  ],
  attempt_id: ATTEMPT_ID,
  history: WIRE_HISTORY,
  progression: WIRE_PROGRESSION,
  latest: WIRE_TAKE,
}

const WIRE_EVALUATION = {
  take: WIRE_TAKE,
  history: WIRE_HISTORY,
  progression: WIRE_PROGRESSION,
  evidence: { engine: 'azure', mode: 'scripted' },
  idempotent_replay: false,
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

describe('fetchStudio', () => {
  it('maps the opening payload to the studio contract', async () => {
    const fetcher = vi.fn(async () => jsonResponse(WIRE_STUDIO))

    const studio = await fetchStudio(CARD_ID, fetcher)

    expect(fetcher).toHaveBeenCalledWith(`${EXT_TAKES_PATH}/${CARD_ID}`, {
      credentials: 'include',
    })
    expect(studio.card.targetIpa).toBe('ðə ʃɪp lɛft')
    expect(studio.card.pbTrapTip).toContain('ship')
    expect(studio.attemptId).toBe(ATTEMPT_ID)
    expect(studio.variants[1].register).toBe('casual')
    expect(studio.variants[1].audio.map((clip) => clip.speed)).toEqual([
      0.75, 1,
    ])
    expect(studio.progression.nextSpeed).toBe(0.75)
    expect(studio.history.bestScore).toBe(72)
    expect(studio.latest?.audit.words[1].expectedIpa).toBe('ʃɪp')
    expect(studio.latest?.audit.words[1].mark).toBe('red')
    expect(studio.latest?.audit.overall.accuracyScore).toBe(72)
    expect(studio.latest?.audit.deviations[0].expectedIpa).toBe('ɪ')
  })

  it('turns an error body into a typed StudioApiError', async () => {
    const fetcher = vi.fn(async () =>
      jsonResponse({ detail: 'spoken card not found' }, 404)
    )

    await expect(fetchStudio(CARD_ID, fetcher)).rejects.toMatchObject({
      name: 'StudioApiError',
      status: 404,
      message: 'spoken card not found',
    })
    await expect(fetchStudio(CARD_ID, fetcher)).rejects.toBeInstanceOf(
      StudioApiError
    )
  })
})

describe('fetchTakeHistory', () => {
  it('maps the history with the best score', async () => {
    const fetcher = vi.fn(async () => jsonResponse(WIRE_HISTORY))

    const history = await fetchTakeHistory(CARD_ID, fetcher)

    expect(fetcher).toHaveBeenCalledWith(
      `${EXT_TAKES_PATH}/${CARD_ID}/history`,
      {
        credentials: 'include',
      }
    )
    expect(history.count).toBe(1)
    expect(history.bestTakeId).toBe(TAKE_ID)
    expect(history.takes[0].isBest).toBe(true)
    expect(history.takes[0].guideSpeed).toBe(0.75)
  })
})

describe('submitTake', () => {
  it('posts the recording as multipart with the canonical fields', async () => {
    const fetcher = vi.fn(async () => jsonResponse(WIRE_EVALUATION))
    const audio = new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/wav' })

    const evaluation = await submitTake(
      CARD_ID,
      {
        audio,
        attemptId: ATTEMPT_ID,
        register: 'casual',
        guideSpeed: 0.75,
        idempotencyKey: 'studio-1',
      },
      fetcher
    )

    expect(fetcher).toHaveBeenCalledTimes(1)
    const [url, init] = fetcher.mock.calls[0] as unknown as [
      string,
      RequestInit,
    ]
    expect(url).toBe(EXT_TAKES_PATH)
    expect(init.method).toBe('POST')
    expect((init.headers as Record<string, string>)['Idempotency-Key']).toBe(
      'studio-1'
    )
    const form = init.body as FormData
    expect(form.get('card_id')).toBe(CARD_ID)
    expect(form.get('attempt_id')).toBe(ATTEMPT_ID)
    expect(form.get('register')).toBe('casual')
    expect(form.get('guide_speed')).toBe('0.75')
    expect((form.get('audio') as File).type).toBe('audio/wav')

    expect(evaluation.take.audit.words[1].pbHint).toContain('Tensa')
    expect(evaluation.progression.canTakeMore).toBe(true)
    expect(evaluation.evidence).toEqual({ engine: 'azure', mode: 'scripted' })
    expect(evaluation.idempotentReplay).toBe(false)
  })

  it('omits the optional fields of a plain take', async () => {
    const fetcher = vi.fn(async () => jsonResponse(WIRE_EVALUATION))

    await submitTake(CARD_ID, { audio: new Blob(['x']) }, fetcher)

    const [, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit]
    const form = init.body as FormData
    expect(form.get('attempt_id')).toBeNull()
    expect(form.get('register')).toBeNull()
    expect(form.get('guide_speed')).toBeNull()
    expect(form.get('audio')).toBeInstanceOf(File)
  })

  it('raises the backend detail when the evaluation fails', async () => {
    const fetcher = vi.fn(async () =>
      jsonResponse(
        { detail: 'the take limit of this passage was reached' },
        409
      )
    )

    await expect(
      submitTake(CARD_ID, { audio: new Blob(['x']) }, fetcher)
    ).rejects.toMatchObject({
      name: 'StudioApiError',
      status: 409,
      message: 'the take limit of this passage was reached',
    })
  })
})

describe('newIdempotencyKey', () => {
  it('returns a non-empty unique key', () => {
    const first = newIdempotencyKey()
    const second = newIdempotencyKey()

    expect(first.length).toBeGreaterThan(8)
    expect(first).not.toBe(second)
  })
})
