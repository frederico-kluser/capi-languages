import { describe, expect, it, vi } from 'vitest'
import {
  EXT_REVIEWS_PATH,
  EXT_STT_PATH,
  ReviewApiError,
  fetchReviewQueue,
  submitRatingOverride,
  submitReviewAnswer,
  transcribeAnswer,
  type ReviewAudioVariant,
} from '@/features/review/queue'

const WIRE_QUEUE = {
  items: [
    {
      card_id: '11111111-2222-3333-4444-555555555555',
      kind: 'review',
      prompt_cue: 'Recuse o prazo do cliente sem parecer evasivo',
      due_at: '2026-12-01T11:00:00Z',
    },
    {
      card_id: '22222222-3333-4444-5555-666666666666',
      kind: 'new',
      prompt_cue: 'Negocie o escopo do sprint',
      due_at: null,
    },
  ],
  count: 2,
  limit: 20,
  due_total: 5,
  new_remaining: 3,
  new_limit: 10,
  done_today: 4,
  generated_at: '2026-12-01T12:00:00Z',
}

const WIRE_LOGGED = {
  card_id: '11111111-2222-3333-4444-555555555555',
  log_id: 41,
  rating: 3,
  suggested_rating: 3,
  is_override: false,
  mode: 'active_drill',
  status: 'active',
  state: 'review',
  due_at: '2026-12-08T12:00:00Z',
  interval_seconds: 604800,
  matched: 'good',
  reason_pt: 'Estrutura-alvo presente; sentido preservado.',
  semantic: {
    target_structure_present: true,
    meaning_ok: true,
    deviations: [
      {
        type: 'wrong_preposition',
        quote: 'push back in',
        expected: 'push back on',
      },
    ],
    suggested_rating_without_capt: 3,
    reason_pt: 'A estrutura-alvo apareceu e o sentido se manteve.',
  },
  reveal: {
    target_sentence: 'I would push back on that deadline, if I were you.',
    target_ipa: 'aɪ wʊd pʊʃ bæk',
    pb_trap_tip: 'push back on',
    registers: { casual: 'I would', native: 'I would', formal: 'I would' },
    audio: [
      { speed: 0.75, url: 'https://minio.test/cards/x/target_0.75.mp3' },
      { speed: 1, url: 'https://minio.test/cards/x/target_1.mp3' },
    ],
    answer_transcript: 'I would push back in that deadline.',
    answer_audio_url: 'https://minio.test/takes/card/take.wav',
  },
}

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
}

function fetcher(body: unknown, init: ResponseInit = {}) {
  return vi
    .fn<(url: string, init?: RequestInit) => Promise<Response>>()
    .mockResolvedValue(jsonResponse(body, init))
}

describe('fetchReviewQueue', () => {
  it('maps the cue-only queue and the counters of the day', async () => {
    const fake = fetcher(WIRE_QUEUE)

    const queue = await fetchReviewQueue(undefined, fake)

    expect(fake).toHaveBeenCalledWith(`${EXT_REVIEWS_PATH}/due`, {
      credentials: 'include',
    })
    expect(queue.items[0]).toEqual({
      cardId: '11111111-2222-3333-4444-555555555555',
      kind: 'review',
      promptCue: 'Recuse o prazo do cliente sem parecer evasivo',
      dueAt: '2026-12-01T11:00:00Z',
    })
    expect(queue.items[1].kind).toBe('new')
    expect(queue.progress).toEqual({
      dueTotal: 5,
      newRemaining: 3,
      newLimit: 10,
      doneToday: 4,
      pageSize: 20,
    })
    // The client type is the only thing the UI can see: no target sentence.
    expect(JSON.stringify(queue)).not.toContain('I would push back')
  })

  it('sends the limit and surfaces the backend detail', async () => {
    const fake = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockImplementation(async () =>
        jsonResponse({ detail: 'invalid service token' }, { status: 401 })
      )

    await expect(fetchReviewQueue(0, fake)).rejects.toBeInstanceOf(
      ReviewApiError
    )
    expect(fake).toHaveBeenCalledWith(`${EXT_REVIEWS_PATH}/due?limit=0`, {
      credentials: 'include',
    })
    await expect(fetchReviewQueue(0, fake)).rejects.toThrow(
      'invalid service token'
    )
  })
})

describe('submitReviewAnswer', () => {
  it('posts multipart audio, verbatim and the measured onset', async () => {
    const fake = fetcher(WIRE_LOGGED)
    const audio = new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/wav' })

    const logged = await submitReviewAnswer(
      '11111111-2222-3333-4444-555555555555',
      {
        audio,
        transcript: 'I would push back in that deadline.',
        onsetLatencyMs: 1450.6,
      },
      fake
    )

    const [url, init] = fake.mock.calls[0]
    expect(url).toBe(`${EXT_REVIEWS_PATH}/11111111-2222-3333-4444-555555555555`)
    expect(init?.method).toBe('POST')
    const body = init?.body as FormData
    expect(body.get('transcript')).toBe('I would push back in that deadline.')
    expect(body.get('onset_latency_ms')).toBe('1451')
    expect(body.get('audio')).toBeInstanceOf(Blob)

    expect(logged.cardId).toBe(WIRE_LOGGED.card_id)
    expect(logged.rating).toBe(3)
    expect(logged.suggestedRating).toBe(3)
    expect(logged.isOverride).toBe(false)
    expect(logged.matched).toBe('good')
    expect(logged.semantic?.deviations).toEqual([
      {
        type: 'wrong_preposition',
        quote: 'push back in',
        expected: 'push back on',
      },
    ])
    expect(logged.reveal.targetSentence).toBe(
      WIRE_LOGGED.reveal.target_sentence
    )
    expect(
      logged.reveal.audio.map((variant: ReviewAudioVariant) => variant.speed)
    ).toEqual([0.75, 1])
    expect(logged.reveal.answerAudioUrl).toBe(
      WIRE_LOGGED.reveal.answer_audio_url
    )
  })
})

describe('submitRatingOverride', () => {
  it('sends only the override rating', async () => {
    const fake = fetcher({
      ...WIRE_LOGGED,
      rating: 1,
      suggested_rating: null,
      is_override: true,
      semantic: null,
      reason_pt: 'Nota ajustada manualmente por você.',
    })

    const logged = await submitRatingOverride(
      '11111111-2222-3333-4444-555555555555',
      1,
      fake
    )

    const body = fake.mock.calls[0][1]?.body as FormData
    expect([...body.keys()]).toEqual(['override_rating'])
    expect(body.get('override_rating')).toBe('1')
    expect(logged.isOverride).toBe(true)
    expect(logged.suggestedRating).toBeNull()
    expect(logged.semantic).toBeNull()
  })
})

describe('transcribeAnswer', () => {
  it('uses the app STT route with the study plan', async () => {
    const fake = fetcher({ text: ' I would push back on that deadline. ' })
    const audio = new Blob([new Uint8Array([9])], { type: 'audio/wav' })

    const text = await transcribeAnswer(audio, 12, fake)

    const [url, init] = fake.mock.calls[0]
    expect(url).toBe(EXT_STT_PATH)
    const body = init?.body as FormData
    expect(body.get('study_plan_id')).toBe('12')
    expect(text).toBe('I would push back on that deadline.')
  })

  it('refuses an empty transcription', async () => {
    const fake = fetcher({ text: '   ' })
    await expect(transcribeAnswer(new Blob([]), 12, fake)).rejects.toThrow(
      'a transcrição voltou vazia'
    )
  })
})
