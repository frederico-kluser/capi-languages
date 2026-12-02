import type { WireDossierResponse, WireHumanSession } from '@/features/human'

/** Wire fixtures of the human-tutor feature (snake_case, as the backend answers). */

export const DOSSIER_WIRE: WireDossierResponse = {
  period_key: '2026-W49',
  generated_at: '2026-12-02T12:00:00Z',
  cache_hit: false,
  dossier: {
    schema_version: 1,
    period: {
      kind: 'week',
      key: '2026-W49',
      start: '2026-11-30',
      end: '2026-12-07',
    },
    summary_pt: '2 sessões e 3 turnos do aluno nesta semana; 110 WPM medidas.',
    fossil_errors: [
      {
        rank: 1,
        error_node_id: 'node-1',
        taxonomy: 'pro_drop_syntax',
        pattern_key: 'missing_dummy_it',
        description: 'O sujeito expletivo it foi omitido.',
        recurrence_count: 4,
        ewma_mastery: 0.1,
        first_seen_at: '2026-11-04T12:00:00Z',
        last_seen_at: '2026-12-01T12:00:00Z',
        persistence_days: 27,
        score: 112,
        example_right: 'It is very important to align the scope.',
        evidence: [
          {
            session_id: 'session-aaaaaaaa',
            utterance_id: 'utt-1',
            quote: 'is very important to align',
            session_started_at: '2026-12-02T10:00:00Z',
            turn_index: 1,
            error_node_id: 'node-1',
          },
        ],
      },
      {
        rank: 2,
        error_node_id: 'node-2',
        taxonomy: 'vowel_collapse',
        pattern_key: 'vowel_i_ih_merge',
        description: '/ɪ/ realizado como /iː/ em ship.',
        recurrence_count: 3,
        ewma_mastery: 0.5,
        persistence_days: 18,
        score: 57,
        example_right: null,
        evidence: [],
      },
    ],
    audio_clips: [
      {
        clip_id: 1,
        session_id: 'session-aaaaaaaa',
        utterance_id: 'utt-1',
        quote: 'is very important to align',
        duration_ms: 4200,
        audio_url: 'https://audio.test/session-aaaaaaaa/utt-1.wav',
      },
    ],
    pronunciation: {
      measured: true,
      engines: ['azure'],
      measured_turns: 1,
      findings: [
        {
          taxonomy: 'stress_timing',
          word: 'timeline',
          expected_ipa: 'ˈtaɪmlaɪn',
          heard_ipa: 'taɪmˈlaɪn',
          score: 63,
          engine: 'azure',
        },
      ],
    },
    fluency: {
      week: {
        sessions: 2,
        learner_turns: 3,
        words: 32,
        wpm: 110,
        fillers_per_100w: 4.2,
        mean_length_run: 7,
        long_pauses: 5,
      },
      points: [
        {
          week_start: '2026-11-23',
          wpm: 98,
          fillers_per_100w: 6.5,
          mean_length_run: 6.5,
          cefr_fluency: 'B1+',
        },
        {
          week_start: '2026-11-30',
          wpm: 110,
          fillers_per_100w: 4.2,
          mean_length_run: 7,
          cefr_fluency: 'B2',
        },
      ],
      direction: 'improving',
      delta: { wpm: 12, fillers_per_100w: -2.3 },
    },
    pragmatic_targets: [
      {
        taxonomy: 'pragmatic_hedging',
        pattern_key: 'vague_hedging_refusal',
        target_pt: "I'd push back on that deadline unless we drop the report.",
        evidence: [
          {
            session_id: 'session-aaaaaaaa',
            utterance_id: 'utt-3',
            quote: 'I would see if I can move the meeting',
            session_started_at: '2026-12-01T10:00:00Z',
            turn_index: 3,
          },
        ],
      },
    ],
    practice_suggestions: [
      {
        title_pt: 'Treino dirigido · missing_dummy_it',
        why_pt: 'Padrão missing_dummy_it aparece 4× ao longo de 27 dia(s).',
        activity_type: 'self_repair_drill',
        strand: 'study',
        minutes: 5,
        pattern_key: 'missing_dummy_it',
        evidence: [],
      },
      {
        title_pt: 'Role-play pragmático · vague_hedging_refusal',
        why_pt: 'Alvo de fala: recusar sem parecer evasivo.',
        activity_type: 'pragmatics_roleplay',
        strand: 'output',
        minutes: 5,
        pattern_key: 'vague_hedging_refusal',
        evidence: [],
      },
    ],
    questions_for_tutor: [
      'Qual padrão você trataria primeiro?',
      'Como corrigir a boca em timeline?',
      'Qual formulação um nativo usaria na reunião?',
    ],
    scripts: {
      toastmasters: {
        title_pt: 'Discurso Pathways · work',
        duration_min: [5, 7],
        themes: ['work', 'negotiation'],
        outline: [
          {
            section: 'Abertura',
            minutes: 1,
            instruction_pt: 'Conte uma história real sobre work.',
          },
          {
            section: 'Ponto 1',
            minutes: 1,
            instruction_pt: 'Use três vezes a forma correta.',
          },
        ],
        delivery_focus: ['Produzir a forma correta sem pausa.'],
      },
      episoden: [
        {
          topic_pt:
            'Rodada de 7 min sobre work: produza a forma correta três vezes.',
          minutes: 7,
          pattern_key: 'missing_dummy_it',
        },
      ],
    },
    privacy: {
      included: ['citações literais curtas', 'métricas medidas na semana'],
      excluded: [
        'a transcrição completa das sessões',
        'o áudio integral das sessões',
      ],
    },
  },
  markdown: '# Dossiê para o tutor humano · 2026-W49\n\nConteúdo.',
  text: 'DOSSIE PARA O TUTOR HUMANO - 2026-W49',
}

export const HUMAN_QUEUED_WIRE: WireHumanSession = {
  session_id: 'human-session-1',
  mode: 'audio',
  status: 'queued',
  progress: {
    learner_turns: 0,
    transcribed_turns: 0,
    measured_turns: 0,
    other_turns: 0,
    insights_ready: false,
  },
  consent: true,
  created_at: '2026-12-02T12:00:00Z',
  audit_status: 'pending',
}

export const HUMAN_PROCESSING_WIRE: WireHumanSession = {
  ...HUMAN_QUEUED_WIRE,
  status: 'transcribing',
  progress: {
    ...HUMAN_QUEUED_WIRE.progress,
    learner_turns: 2,
    transcribed_turns: 1,
  },
}

export const HUMAN_READY_WIRE: WireHumanSession = {
  ...HUMAN_QUEUED_WIRE,
  status: 'ready',
  progress: {
    learner_turns: 2,
    transcribed_turns: 2,
    measured_turns: 2,
    other_turns: 1,
    insights_ready: true,
  },
  audit_status: 'complete',
}

export const HUMAN_FAILED_WIRE: WireHumanSession = {
  ...HUMAN_QUEUED_WIRE,
  status: 'failed',
  error: 'HumanProviderError: the diarisation produced no learner segment',
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}
