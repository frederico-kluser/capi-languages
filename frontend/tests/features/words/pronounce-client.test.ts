import { describe, expect, it, vi } from 'vitest'
import {
  mapPronounce,
  mapPronounceActivity,
  mapPronounceHint,
  pronounceWord,
} from '@/features/words/game/pronounce'
import {
  EXT_WORD_GAME_PATH,
  WordGameError,
  type Fetcher,
} from '@/features/words'

/**
 * Tests of the typed client of `POST /api/ext/word-game/pronounce` (T6.5).
 *
 * The fetch is a fake `Fetcher` (the same seam of `features/words/api.ts`), so the
 * tests inspect the multipart request and the snake_case → camelCase mapping
 * without a network; the error contract maps `detail` + status to `WordGameError`.
 */

const WIRE = {
  answer_id: 9,
  session_id: 'session-1',
  word_id: 'word-1',
  term: 'ship',
  expected_ipa: 'ʃɪp',
  heard_ipa: 'ʃip',
  accuracy_score: 42.5,
  is_correct: false,
  verdict: 'attention',
  indicative: true,
  affects_rating: false,
  engine: 'capt_primary',
  hints: [
    {
      taxonomy: 'vowel_collapse',
      label_pt: 'Colapso vocálico',
      tip_pt: 'Diferencie /ɪ/ de /i/.',
      expected_ipa: 'ɪ',
      heard_ipa: 'i',
      rule: 'vowel_i_ih_merge',
      activities: ['minimal_pairs'],
    },
  ],
  deviations: [],
  rt_ms: null,
  pronounced_at: '2026-12-01T12:00:00Z',
  latency_ms: 40,
  requests: 1,
  already_answered: false,
  rating_note: 'Nota indicativa (ADR-012).',
  practice_activity: {
    activity_id: 'activity-1',
    type: 'minimal_pairs',
    title: 'Pares mínimos: ship',
    strand: 'study',
    why_pt: 'Abaixo do limiar em 2 tentativas.',
  },
}

function fetcher(response: Response): { fetch: Fetcher; init: () => RequestInit | undefined } {
  let captured: RequestInit | undefined
  const fetch: Fetcher = vi.fn(async (_url, init) => {
    captured = init
    return response
  })
  return { fetch, init: () => captured }
}

function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('mapPronounce', () => {
  it('maps the wire payload and its hint', () => {
    const result = mapPronounce(WIRE)
    expect(result.answerId).toBe(9)
    expect(result.term).toBe('ship')
    expect(result.expectedIpa).toBe('ʃɪp')
    expect(result.heardIpa).toBe('ʃip')
    expect(result.accuracyScore).toBe(42.5)
    expect(result.isCorrect).toBe(false)
    expect(result.verdict).toBe('attention')
    expect(result.indicative).toBe(true)
    expect(result.affectsRating).toBe(false)
    expect(result.engine).toBe('capt_primary')
    expect(result.rtMs).toBeNull()
    expect(result.ratingNote).toBe('Nota indicativa (ADR-012).')
    expect(result.hints).toHaveLength(1)
    expect(result.hints[0].labelPt).toBe('Colapso vocálico')
    expect(result.hints[0].activities).toEqual(['minimal_pairs'])
    expect(result.practiceActivity).toMatchObject({
      activityId: 'activity-1',
      type: 'minimal_pairs',
      title: 'Pares mínimos: ship',
      strand: 'study',
    })
  })

  it('is defensive with a missing or malformed payload', () => {
    const result = mapPronounce({})
    expect(result.term).toBe('')
    expect(result.expectedIpa).toBeNull()
    expect(result.accuracyScore).toBeNull()
    expect(result.verdict).toBe('unmeasured')
    expect(result.hints).toEqual([])
    expect(result.practiceActivity).toBeNull()
  })

  it('only accepts the activity types the step can propose', () => {
    expect(mapPronounceActivity(null)).toBeNull()
    expect(
      mapPronounceActivity({
        activity_id: 'a',
        type: 'four_three_two',
        title: 't',
        strand: 'fluency',
        why_pt: 'w',
      })
    ).toBeNull()
  })

  it('maps a hint without optional fields', () => {
    const hint = mapPronounceHint({ taxonomy: 'vowel_collapse' })
    expect(hint.taxonomy).toBe('vowel_collapse')
    expect(hint.labelPt).toBe('')
    expect(hint.activities).toEqual([])
  })
})

describe('pronounceWord', () => {
  it('posts the WAV as multipart with the session and word ids', async () => {
    const audio = new Blob(['wav-bytes'], { type: 'audio/wav' })
    const { fetch, init } = fetcher(json(WIRE))
    const result = await pronounceWord(
      { sessionId: 'session-1', wordId: 'word-1', audio },
      fetch
    )
    expect(result.answerId).toBe(9)
    const options = init()
    expect(options?.method).toBe('POST')
    expect(options?.credentials).toBe('include')
    const body = options?.body as FormData
    expect(body).toBeInstanceOf(FormData)
    expect(body.get('session_id')).toBe('session-1')
    expect(body.get('word_id')).toBe('word-1')
    expect(body.get('rt_ms')).toBeNull()
    const sent = body.get('audio') as File
    expect(sent).toBeInstanceOf(Blob)
    expect(sent.type).toBe('audio/wav')
    expect(fetch).toHaveBeenCalledWith(
      `${EXT_WORD_GAME_PATH}/pronounce`,
      expect.objectContaining({ method: 'POST' })
    )
  })

  it('sends rt_ms when the caller measured one', async () => {
    const { fetch, init } = fetcher(json(WIRE))
    await pronounceWord(
      {
        sessionId: 'session-1',
        wordId: 'word-1',
        audio: new Blob(['wav']),
        rtMs: 1234,
      },
      fetch
    )
    expect((init()?.body as FormData).get('rt_ms')).toBe('1234')
  })

  it('maps a flagged error response to WordGameError', async () => {
    const { fetch } = fetcher(
      json({ detail: 'a etapa de pronúncia está desligada' }, 403)
    )
    await expect(
      pronounceWord(
        {
          sessionId: 'session-1',
          wordId: 'word-1',
          audio: new Blob(['wav']),
        },
        fetch
      )
    ).rejects.toMatchObject({
      message: 'a etapa de pronúncia está desligada',
      status: 403,
    })
  })

  it('falls back to the status text when the body is not JSON', async () => {
    const { fetch } = fetcher(new Response('nope', { status: 502 }))
    await expect(
      pronounceWord(
        {
          sessionId: 'session-1',
          wordId: 'word-1',
          audio: new Blob(['wav']),
        },
        fetch
      )
    ).rejects.toBeInstanceOf(WordGameError)
  })
})
