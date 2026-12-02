import { describe, expect, it, vi } from 'vitest'
import {
  DrillsError,
  evaluateProduction,
  evaluateShadowing,
  fetchDrillsMenu,
  fetchMinimalPairs,
  fetchShadowingExcerpts,
  mapDrillsMenu,
  mapMinimalPairsPage,
  mapProduction,
  mapShadowingEvaluation,
  prepareShadowingAudio,
} from '@/features/drills'
import {
  evaluationFixture,
  menuFixture,
  pageFixture,
  productionFixture,
} from './fixtures'

/** Wire mapping and request shapes of the Drills typed client (T6.4). */

function wireMenu(): Record<string, unknown> {
  return {
    shadowing: {
      activity: 'shadowing',
      strand: 'study',
      passage_seconds: [60, 90],
      repetitions: { min: 5, max: 8 },
      session_minutes: [10, 15],
      warning_minutes: 10,
      record_last_take: true,
      takes_kept: 1,
      feedback_focus: ['rhythm', 'word_stress'],
      feedback_avoid: ['isolated_phoneme_guessing'],
    },
    minimal_pairs: {
      activity: 'minimal_pairs',
      voices_min: 4,
      pair_count: 42,
      categories: [
        { id: 'i_ih', label: '/i–ɪ/', taxonomy: 'vowel_collapse', pair_count: 9 },
      ],
      production_step_pt: 'indicativa',
    },
    capt_local: {
      enabled: false,
      configured: false,
      service_url: null,
      note_pt: 'desligado',
    },
    counts_in_scoreboard: false,
    scoreboard_note_pt: 'não entra no placar',
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('Drills typed client', () => {
  it('maps the snake_case menu into the typed contract', () => {
    const menu = mapDrillsMenu(wireMenu())
    expect(menu.shadowing.passageSeconds).toEqual([60, 90])
    expect(menu.shadowing.repetitions).toEqual({ min: 5, max: 8 })
    expect(menu.shadowing.sessionMinutes).toEqual([10, 15])
    expect(menu.shadowing.warningMinutes).toBe(10)
    expect(menu.shadowing.feedbackFocus).toEqual(['rhythm', 'word_stress'])
    expect(menu.minimalPairs.voicesMin).toBe(4)
    expect(menu.minimalPairs.categories[0].pairCount).toBe(9)
    expect(menu.captLocal.enabled).toBe(false)
    expect(menu.countsInScoreboard).toBe(false)
    expect(menu.scoreboardNotePt).toBe('não entra no placar')
  })

  it('maps one pair page with its clips and priority', () => {
    const page = mapMinimalPairsPage({
      items: [
        {
          id: 'mp_i_01',
          category_id: 'i_ih',
          category_label: '/i–ɪ/',
          taxonomy: 'vowel_collapse',
          kind: 'vowel_contrast',
          perception: true,
          production: true,
          a: { word: 'ship', ipa: '/ʃɪp/', gloss_pt: 'enviar' },
          b: { word: 'sheep', ipa: '/ʃiːp/', gloss_pt: 'ovelha' },
          trap_pt: 'trap',
          sentence: 'We ship it.',
          audio_a: [{ voice: 'v', accent: 'us', speed: 1, url: 'u1' }],
          audio_b: [],
          audio_ready: false,
        },
      ],
      count: 1,
      limit: 8,
      voices_min: 4,
      prioritized_by: [
        { category_id: 'i_ih', label: '/i–ɪ/', taxonomy: 'vowel_collapse', mastery: 0.2 },
      ],
      notice_pt: 'fallback',
      counts_in_scoreboard: false,
      scoreboard_note_pt: 'nota',
    })
    expect(page.items[0].a.ipa).toBe('/ʃɪp/')
    expect(page.items[0].audioA).toHaveLength(1)
    expect(page.items[0].audioReady).toBe(false)
    expect(page.prioritizedBy[0].mastery).toBe(0.2)
    expect(page.noticePt).toBe('fallback')
  })

  it('maps the shadowing evaluation keeping the null prosody', () => {
    const evaluation = mapShadowingEvaluation({
      prosody_score: null,
      accuracy_score: 82.3,
      fluency_score: null,
      unexpected_break: false,
      missing_break: true,
      monotone: false,
      contour: [{ word: 'ship', accuracy_score: 42, offset_ms: 0, duration_ms: 100, error_type: 'mispronunciation' }],
      pauses: [],
      rhythm: { target_seconds: 60, spoken_seconds: 58.2, articulation_rate_wpm: null, ratio: 0.97 },
      takes: 6,
      takes_kept: 1,
      record_last_take: true,
      take_key: 'k.wav',
      take_url: 'https://cdn.test/k.wav',
      counts_in_scoreboard: false,
      scoreboard_note_pt: 'nota',
      note_pt: 'prosódia',
    })
    expect(evaluation.prosodyScore).toBeNull()
    expect(evaluation.contour[0].errorType).toBe('mispronunciation')
    expect(evaluation.rhythm.ratio).toBe(0.97)
    expect(evaluation.countsInScoreboard).toBe(false)
  })

  it('maps the production grade with expected vs heard phonemes', () => {
    const production = mapProduction({
      pair_id: 'mp_i_01',
      target_word: 'ship',
      target_ipa: '/ʃɪp/',
      expected_ipa: '/ʃɪp/',
      heard_ipa: '/ʃip/',
      accuracy_score: 42,
      pron_score: 78.4,
      fluency_score: 88,
      phonemes: [{ phoneme: 'ɪ', score: 40, expected: true, heard: 'i' }],
      deviations: [
        {
          taxonomy: 'vowel_collapse',
          word: 'ship',
          expected_ipa: 'ʃɪp',
          heard_ipa: 'ʃip',
          score: 40,
          rule: 'vowel_i_ih_merge',
        },
      ],
      indicative: true,
      affects_rating: false,
      counts_in_scoreboard: false,
      scoreboard_note_pt: 'nota',
      note_pt: 'indicativa',
    })
    expect(production.phonemes[0].heard).toBe('i')
    expect(production.deviations[0].rule).toBe('vowel_i_ih_merge')
    expect(production.affectsRating).toBe(false)
    expect(production.indicative).toBe(true)
  })

  it('fetches the menu from the documented route', async () => {
    const fetcher = vi.fn(async () => jsonResponse(wireMenu()))
    const menu = await fetchDrillsMenu(fetcher)
    expect(fetcher).toHaveBeenCalledWith('/api/ext/drills', { credentials: 'include' })
    expect(menu.shadowing.repetitions.max).toBe(8)
  })

  it('fetches the pair page with an optional limit', async () => {
    const fetcher = vi.fn(async () =>
      jsonResponse({
        items: [],
        count: 0,
        limit: 4,
        voices_min: 4,
        prioritized_by: [],
        notice_pt: null,
        counts_in_scoreboard: false,
        scoreboard_note_pt: 'nota',
      })
    )
    const page = await fetchMinimalPairs(fetcher, 4)
    expect(fetcher).toHaveBeenCalledWith('/api/ext/drills/minimal-pairs?limit=4', {
      credentials: 'include',
    })
    expect(page.limit).toBe(4)
  })

  it('fetches the built-in excerpts', async () => {
    const fetcher = vi.fn(async () =>
      jsonResponse({
        items: [],
        count: 0,
        passage_seconds: [60, 90],
        repetitions: { min: 5, max: 8 },
        session_minutes: [10, 15],
      })
    )
    const excerpts = await fetchShadowingExcerpts(fetcher)
    expect(fetcher).toHaveBeenCalledWith('/api/ext/drills/shadowing/excerpts', {
      credentials: 'include',
    })
    expect(excerpts.repetitions).toEqual({ min: 5, max: 8 })
  })

  it('posts the reference audio request as JSON', async () => {
    const fetcher = vi.fn(async () =>
      jsonResponse({
        excerpt: {
          id: 'excerpt_standup',
          title_pt: 'Standup',
          text: 'texto',
          sentences: ['texto'],
          estimated_seconds: 72,
          source: 'built_in',
        },
        audio: [],
        reference_audio_url: 'u',
        generated: 0,
        cache_hits: 3,
        cost_usd: 0,
        latency_ms: 1,
        provider: 'cartesia',
        model: 'sonic',
      })
    )
    const audio = await prepareShadowingAudio({ excerptId: 'excerpt_standup' }, fetcher)
    expect(fetcher).toHaveBeenCalledWith(
      '/api/ext/drills/shadowing/audio',
      expect.objectContaining({ method: 'POST' })
    )
    const [, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit]
    expect(JSON.parse(String(init.body))).toEqual({
      excerpt_id: 'excerpt_standup',
      text: null,
    })
    expect(audio.cacheHits).toBe(3)
  })

  it('uploads the last take as multipart form data', async () => {
    const fetcher = vi.fn(async () =>
      jsonResponse({
        prosody_score: 70,
        accuracy_score: 80,
        fluency_score: null,
        unexpected_break: false,
        missing_break: false,
        monotone: false,
        contour: [],
        pauses: [],
        rhythm: { target_seconds: 60, spoken_seconds: 60, ratio: 1 },
        takes: 6,
        takes_kept: 1,
        record_last_take: true,
        take_key: 'k',
        take_url: 'u',
        counts_in_scoreboard: false,
        scoreboard_note_pt: 'nota',
        note_pt: 'prosódia',
      })
    )
    await evaluateShadowing(
      { audio: new Blob(['take'], { type: 'audio/wav' }), takes: 6, excerptId: 'excerpt_standup' },
      fetcher
    )
    const [, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit]
    const form = init.body as FormData
    expect(init.method).toBe('POST')
    expect(form.get('takes')).toBe('6')
    expect(form.get('excerpt_id')).toBe('excerpt_standup')
    expect(form.get('audio')).toBeInstanceOf(Blob)
  })

  it('uploads the production take to the pair route', async () => {
    const fetcher = vi.fn(async () => jsonResponse(productionFixture()))
    await evaluateProduction(
      'mp_i_01',
      new Blob(['take'], { type: 'audio/wav' }),
      fetcher
    )
    expect(fetcher).toHaveBeenCalledWith(
      '/api/ext/drills/minimal-pairs/mp_i_01/production',
      expect.objectContaining({ method: 'POST' })
    )
  })

  it('raises DrillsError with the backend detail and status', async () => {
    const fetcher = vi.fn(async () =>
      jsonResponse({ detail: 'o trecho é estimado em 12.0 s' }, 422)
    )
    await expect(
      prepareShadowingAudio({ text: 'curto' }, fetcher)
    ).rejects.toMatchObject({ name: 'DrillsError', status: 422 })
    await expect(
      prepareShadowingAudio({ text: 'curto' }, fetcher)
    ).rejects.toThrow('o trecho é estimado em 12.0 s')
  })

  it('never marks a drill result as counting in the scoreboard', () => {
    expect(menuFixture().countsInScoreboard).toBe(false)
    expect(pageFixture().countsInScoreboard).toBe(false)
    expect(evaluationFixture().countsInScoreboard).toBe(false)
    expect(productionFixture().countsInScoreboard).toBe(false)
    expect(new DrillsError('x', 503).status).toBe(503)
  })
})
