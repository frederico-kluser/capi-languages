import type {
  WireReportCard,
  WireSessionReport,
} from '@/features/session-report/contract'
import type { WirePlanToday, WireReviewQueue } from '@/features/today/contract'

/**
 * Fictional session used by the report and "Hoje" tests.
 *
 * It mirrors the real payloads of `backend/app/ext/api/reviews.py` (insights
 * document + evidence map + persisted cards/activities) and of the T7.1 planner
 * (`/plan/today`). Nothing here talks to a provider, a bucket or the network: the
 * fetchers below answer `Response` objects in memory.
 */

export const SESSION_ID = '8f14e45f-ceea-467f-a1c1-2b3d4e5f6a70'
export const CARD_ID = 'c1a2b3c4-d5e6-4f70-8a9b-0c1d2e3f4a5b'
export const CARD_ID_2 = 'd2b3c4d5-e6f7-4a80-9b0c-1d2e3f4a5b6c'
export const ACTIVITY_ID = 'e3c4d5e6-f7a8-4b90-8c1d-2e3f4a5b6c7d'

export const INSIGHTS_WIRE = {
  session_id: SESSION_ID,
  version: 1,
  model: 'anthropic/claude-sonnet-4.5',
  created_at: '2026-12-01T18:30:00Z',
  insights: {
    session_id: SESSION_ID,
    summary_pt:
      'Você defendeu o escopo, mas a recusa ao prazo soou evasiva e o expletivo it caiu duas vezes.',
    strengths: [
      {
        text: 'Você sustentou a posição de escopo sem recuar na terceira objeção.',
        evidence: ['utt_03'],
      },
    ],
    error_patterns: [
      {
        taxonomy: 'pro_drop_syntax',
        pattern_key: 'missing_dummy_it',
        evidence: [
          { utterance_id: 'utt_07', quote: 'is very important to align the scope first' },
          { utterance_id: 'utt_09', quote: 'is not what the client asked for' },
        ],
        correction: "It's very important to align the scope first.",
        explanation_pt:
          'O português deixa o sujeito de fora; o inglês exige o expletivo it antes do verbo.',
        severity: 2,
        is_recurring: true,
        matched_error_node_id: null,
      },
    ],
    collocations_missed: [
      {
        user_said: 'make a fast decision',
        better: {
          casual: 'make a quick call on it',
          native: 'make a quick decision',
          formal: 'reach a decision promptly',
        },
        evidence: ['utt_03'],
      },
    ],
    pragmatic_note: {
      situation: 'O cliente pediu a entrega na sexta e o time precisa de duas semanas.',
      issue: 'A recusa veio como "I will see if I can", que soa evasivo para o cliente.',
      suggestion: 'Diga o que precisa e ofereça uma data concreta em vez de adiar a resposta.',
      evidence: ['utt_15'],
    },
    pronunciation_findings: [],
    fluency_metrics: {
      wpm: 104.5,
      fillers_per_100w: 3.2,
      mean_length_run: 7.5,
      long_pauses: 4,
    },
    cards: [
      {
        error_pattern_ref: 0,
        prompt_cue_pt: 'Recuse o prazo da sexta sem prometer o impossível.',
        target_sentence: "I can't commit to Friday, but I can deliver by Wednesday.",
        registers: {
          casual: "Friday's too tight — Wednesday works.",
          native: "I can't commit to Friday, but Wednesday is realistic.",
          formal: 'We cannot commit to Friday; Wednesday is achievable.',
        },
        target_ipa: 'aɪ kænt kəˈmɪt tə ˈfraɪdeɪ',
        pb_trap_tip_pt: 'É "commit to" e não "commit with".',
        tags: ['negociação', 'prazo'],
      },
      {
        error_pattern_ref: 0,
        prompt_cue_pt: 'Explique por que o prazo precisa mudar.',
        target_sentence: 'It is not realistic to align the scope in two days.',
        registers: {
          casual: "Two days isn't realistic for this scope.",
          native: "It isn't realistic to align the scope in two days.",
          formal: 'Aligning the scope in two days is not realistic.',
        },
        target_ipa: 'ɪt ɪz nɒt rɪəˈlɪstɪk',
        pb_trap_tip_pt: 'Comece com "it is": o português omite o sujeito.',
        tags: ['negociação', 'sintaxe'],
      },
    ],
    activities: [
      {
        type: 'self_repair_drill',
        title: 'Autorreparo do expletivo it',
        why_pt:
          'O erro de sujeito expletivo apareceu duas vezes na sessão; o drill treina o autorreparo oral.',
        error_pattern_ref: 0,
        payload: { pattern_key: 'missing_dummy_it' },
        estimated_minutes: 5,
      },
    ],
    suggested_words: [
      {
        term: 'deadline',
        reason_pt: 'Você disse "prazo" em português no meio da frase em inglês.',
        evidence: ['utt_05'],
      },
    ],
    next_session_focus: ['missing_dummy_it'],
  },
  evidence: {
    utt_03: {
      utterance_id: 'utt_03',
      audio_url: 'https://minio.local/ep/utterances/7/utt_03.wav?X-Amz-Signature=abc',
      transcript_verbatim: 'I think we can make a fast decision here',
      turn_index: 3,
    },
    utt_05: {
      utterance_id: 'utt_05',
      audio_url: 'https://minio.local/ep/utterances/7/utt_05.wav?X-Amz-Signature=def',
      transcript_verbatim: 'the prazo is the problem',
      turn_index: 5,
    },
    utt_07: {
      utterance_id: 'utt_07',
      audio_url: 'https://minio.local/ep/utterances/7/utt_07.wav?X-Amz-Signature=ghi',
      transcript_verbatim: 'is very important to align the scope first',
      turn_index: 7,
    },
    utt_09: {
      utterance_id: 'utt_09',
      audio_url: 'https://minio.local/ep/utterances/7/utt_09.wav?X-Amz-Signature=jkl',
      transcript_verbatim: 'is not what the client asked for',
      turn_index: 9,
    },
    utt_15: {
      utterance_id: 'utt_15',
      audio_url: 'https://minio.local/ep/utterances/7/utt_15.wav?X-Amz-Signature=mno',
      transcript_verbatim: "I will see if I can, maybe next week",
      turn_index: 15,
    },
  },
  cards: [
    {
      card_id: CARD_ID,
      status: 'proposed',
      prompt_cue: 'Recuse o prazo da sexta sem prometer o impossível.',
      target_sentence: "I can't commit to Friday, but I can deliver by Wednesday.",
      registers: {
        casual: "Friday's too tight — Wednesday works.",
        native: "I can't commit to Friday, but Wednesday is realistic.",
        formal: 'We cannot commit to Friday; Wednesday is achievable.',
      },
      target_ipa: 'aɪ kænt kəˈmɪt tə ˈfraɪdeɪ',
      pb_trap_tip: 'É "commit to" e não "commit with".',
      tags: ['negociação', 'prazo'],
      reference_audio_url: 'https://minio.local/ep/cards/c1/target_1.mp3',
      due_at: '2026-12-01T19:00:00Z',
      error_node_id: 'a1b2c3d4-0000-4000-8000-000000000001',
    },
    {
      card_id: CARD_ID_2,
      status: 'proposed',
      prompt_cue: 'Explique por que o prazo precisa mudar.',
      target_sentence: 'It is not realistic to align the scope in two days.',
      registers: {
        casual: "Two days isn't realistic for this scope.",
        native: "It isn't realistic to align the scope in two days.",
        formal: 'Aligning the scope in two days is not realistic.',
      },
      target_ipa: 'ɪt ɪz nɒt rɪəˈlɪstɪk',
      pb_trap_tip: 'Comece com "it is": o português omite o sujeito.',
      tags: ['negociação', 'sintaxe'],
      reference_audio_url: null,
      due_at: null,
      error_node_id: null,
    },
  ],
  activities: [
    {
      activity_id: ACTIVITY_ID,
      type: 'self_repair_drill',
      strand: 'study',
      title: 'Autorreparo do expletivo it',
      why_pt:
        'O erro de sujeito expletivo apareceu duas vezes na sessão; o drill treina o autorreparo oral.',
      estimated_minutes: 5,
      status: 'pending',
    },
  ],
  audio_ttl_s: 900,
} as unknown as WireSessionReport

/** A session whose synthesis produced nothing actionable. */
export const EMPTY_INSIGHTS_WIRE = {
  session_id: SESSION_ID,
  version: 1,
  model: 'anthropic/claude-sonnet-4.5',
  created_at: '2026-12-01T18:30:00Z',
  insights: {
    session_id: SESSION_ID,
    summary_pt: 'Sessão curta: você respondeu duas perguntas e encerrou.',
    strengths: [],
    error_patterns: [],
    collocations_missed: [],
    pragmatic_note: null,
    pronunciation_findings: [],
    fluency_metrics: { wpm: 0, fillers_per_100w: 0, mean_length_run: 0, long_pauses: 0 },
    cards: [],
    activities: [],
    suggested_words: [],
    next_session_focus: [],
  },
  evidence: {},
  cards: [],
  activities: [],
} as unknown as WireSessionReport

/** `GET /api/ext/plan/today` — the shape T7.1 is expected to answer. */
export const PLAN_TODAY_WIRE = {
  day: '2026-12-01',
  minutes: 420,
  tolerance_pp: 5,
  strands: {
    input: { minutes: 105, target_minutes: 105 },
    study: { minutes: 105, target_minutes: 105 },
    fluency: { minutes: 105, target_minutes: 105 },
    output: { minutes: 105, target_minutes: 105 },
  },
  activities: [
    {
      id: ACTIVITY_ID,
      type: 'self_repair_drill',
      strand: 'study',
      title: 'Autorreparo do expletivo it',
      why_pt: 'O erro de sujeito expletivo apareceu duas vezes ontem.',
      estimated_minutes: 5,
      status: 'pending',
    },
    {
      id: 'a2b3c4d5-e6f7-4a80-9b0c-1d2e3f4a5b6c',
      type: 'shadowing',
      strand: 'study',
      title: 'Shadowing 60–90 s: reunião de sprint',
      why_pt: 'Ritmo silábico: você ainda não reduz as vogais átonas.',
      estimated_minutes: 10,
      status: 'done',
    },
  ],
  streak: { current_days: 6, best_days: 11 },
} as WirePlanToday

/** `GET /api/ext/reviews/due` — the exact shape T4.3 answers (cue-only). */
export const REVIEWS_DUE_WIRE = {
  count: 2,
  limit: 20,
  due_total: 2,
  new_remaining: 4,
  new_limit: 10,
  done_today: 0,
  generated_at: '2026-12-01T18:05:00Z',
  items: [
    {
      card_id: CARD_ID,
      kind: 'review',
      prompt_cue: 'Recuse o prazo da sexta sem prometer o impossível.',
      due_at: '2026-12-01T19:00:00Z',
    },
    {
      card_id: CARD_ID_2,
      kind: 'review',
      prompt_cue: 'Explique por que o prazo precisa mudar.',
      due_at: '2026-12-01T19:00:00Z',
    },
  ],
} as WireReviewQueue

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

export const REPORT_PATH = `/api/ext/sessions/${SESSION_ID}/insights`
export const CARDS_PATH = '/api/ext/cards'
export const WORDS_PATH = '/api/ext/words'
export const REVIEWS_PATH = '/api/ext/reviews/due'
export const PLAN_PATH = '/api/ext/plan/today'

/**
 * In-memory backend for the end-to-end flow: the report endpoint, the card PATCH
 * state machine and the review queue that reflects it. Recording the requests keeps
 * the assertions on the wire contract, not on the component state.
 */
export function createFakeApi(options: { report?: unknown } = {}) {
  const report = (options.report ?? INSIGHTS_WIRE) as WireSessionReport
  const cards = new Map<string, WireReportCard>(
    (report.cards ?? []).map((card) => [String(card.card_id), { ...card }])
  )
  const calls: Array<{ url: string; method: string; body: unknown }> = []
  let reportReads = 0

  const fetcher = async (url: string, init?: RequestInit): Promise<Response> => {
    const method = (init?.method ?? 'GET').toUpperCase()
    const body = init?.body ? (JSON.parse(String(init.body)) as unknown) : null
    calls.push({ url, method, body })
    if (url === REPORT_PATH) {
      reportReads += 1
      return jsonResponse({ ...report, cards: [...cards.values()] })
    }
    if (url.startsWith(`${CARDS_PATH}/`)) {
      const cardId = url.slice(CARDS_PATH.length + 1)
      const card = cards.get(cardId)
      if (!card) return jsonResponse({ detail: 'card not found' }, 404)
      if (method === 'PATCH') {
        const patch = (body ?? {}) as Record<string, unknown>
        const registers = patch.registers as Record<string, string> | undefined
        const next: WireReportCard = {
          ...card,
          ...(typeof patch.prompt_cue === 'string' ? { prompt_cue: patch.prompt_cue } : {}),
          ...(typeof patch.target_sentence === 'string'
            ? { target_sentence: patch.target_sentence }
            : {}),
          ...(registers ? { registers: { ...card.registers, ...registers } } : {}),
          ...(typeof patch.target_ipa === 'string' ? { target_ipa: patch.target_ipa } : {}),
          ...(typeof patch.pb_trap_tip === 'string'
            ? { pb_trap_tip: patch.pb_trap_tip }
            : {}),
          ...(Array.isArray(patch.tags) ? { tags: patch.tags as string[] } : {}),
          ...(typeof patch.status === 'string' ? { status: patch.status } : {}),
        }
        if (next.status === 'active') {
          next.due_at = '2026-12-02T19:00:00Z'
        }
        cards.set(cardId, next)
        return jsonResponse(next)
      }
      return jsonResponse(card)
    }
    if (url === WORDS_PATH) {
      const term = String((body as { term?: string } | null)?.term ?? '')
      return jsonResponse({ word: { term }, created: true }, 201)
    }
    if (url === REVIEWS_PATH) {
      const active = [...cards.values()].filter((card) => card.status === 'active')
      return jsonResponse({
        count: active.length,
        due_total: active.length,
        new_remaining: 4,
        generated_at: '2026-12-01T18:05:00Z',
        items: active.map((card) => ({
          card_id: card.card_id,
          kind: 'new',
          prompt_cue: card.prompt_cue,
          due_at: card.due_at ?? null,
        })),
      })
    }
    if (url === PLAN_PATH) {
      return jsonResponse(PLAN_TODAY_WIRE)
    }
    return jsonResponse({ detail: 'not found' }, 404)
  }

  return { fetcher, calls, cards, reportReads: () => reportReads }
}
