import type {
  DrillsMenu,
  MinimalPair,
  MinimalPairsPage,
  ProductionDrill,
  ShadowingAudio,
  ShadowingEvaluation,
  ShadowingExcerpts,
} from '@/features/drills'
import type { RecorderPort } from '@/features/drills'

/** Shared fixtures of the Drills screen tests (ROADMAP §7 T6.4). */

export function menuFixture(): DrillsMenu {
  return {
    shadowing: {
      activity: 'shadowing',
      strand: 'study',
      passageSeconds: [60, 90],
      repetitions: { min: 5, max: 8 },
      sessionMinutes: [10, 15],
      warningMinutes: 10,
      recordLastTake: true,
      takesKept: 1,
      feedbackFocus: ['rhythm', 'word_stress', 'schwa_reduction', 'linking'],
      feedbackAvoid: ['isolated_phoneme_guessing', 'accent_erasure'],
    },
    minimalPairs: {
      activity: 'minimal_pairs',
      voicesMin: 4,
      pairCount: 42,
      categories: [
        { id: 'i_ih', label: '/i–ɪ/', taxonomy: 'vowel_collapse', pairCount: 9 },
        { id: 'e_ae', label: '/ɛ–æ/', taxonomy: 'vowel_collapse', pairCount: 8 },
      ],
      productionStepPt:
        'A nota de CAPT é indicativa e não altera o agendamento do FSRS até ser validada.',
    },
    captLocal: {
      enabled: false,
      configured: false,
      serviceUrl: null,
      notePt: 'CAPT local desligado no perfil ativo (flags.yaml profiles.*.capt_local).',
    },
    countsInScoreboard: false,
    scoreboardNotePt: 'Resultado de drill: não entra no placar global de erros.',
  }
}

export function excerptsFixture(): ShadowingExcerpts {
  return {
    items: [
      {
        id: 'excerpt_standup',
        titlePt: 'Standup de segunda',
        text: 'Let us start with the numbers. We shipped the fix on Thursday.',
        sentences: ['Let us start with the numbers.', 'We shipped the fix on Thursday.'],
        estimatedSeconds: 72.4,
        source: 'built_in',
      },
    ],
    count: 1,
    passageSeconds: [60, 90],
    repetitions: { min: 5, max: 8 },
    sessionMinutes: [10, 15],
  }
}

export function audioFixture(): ShadowingAudio {
  return {
    excerpt: excerptsFixture().items[0],
    audio: [
      { speed: 0.75, voice: 'v-us', accent: 'us', url: 'https://cdn.test/guide-075.mp3' },
      { speed: 1, voice: 'v-us', accent: 'us', url: 'https://cdn.test/guide-100.mp3' },
      { speed: 1.15, voice: 'v-us', accent: 'us', url: 'https://cdn.test/guide-115.mp3' },
    ],
    referenceAudioUrl: 'https://cdn.test/guide-100.mp3',
    generated: 3,
    cacheHits: 0,
    costUsd: 0.002,
    latencyMs: 420,
    provider: 'cartesia',
    model: 'sonic-3.6',
  }
}

export function evaluationFixture(): ShadowingEvaluation {
  return {
    prosodyScore: 71.5,
    accuracyScore: 82.3,
    fluencyScore: 77.0,
    unexpectedBreak: false,
    missingBreak: true,
    monotone: false,
    contour: [
      { word: 'Let', accuracyScore: 92, offsetMs: 0, durationMs: 180, errorType: 'none' },
      { word: 'numbers', accuracyScore: 64, offsetMs: 900, durationMs: 420, errorType: 'mispronunciation' },
    ],
    pauses: [{ startMs: 500, durationMs: 220 }],
    rhythm: {
      targetSeconds: 72.4,
      spokenSeconds: 70.1,
      articulationRateWpm: 151.2,
      ratio: 0.968,
    },
    takes: 6,
    takesKept: 1,
    recordLastTake: true,
    takeKey: 'takes/drill-shadowing-abc/take.wav',
    takeUrl: 'https://cdn.test/takes/abc.wav',
    countsInScoreboard: false,
    scoreboardNotePt: 'Resultado de drill: não entra no placar global de erros.',
    notePt: 'A comparação é de prosódia, não de fonema isolado.',
  }
}

function pair(overrides: Partial<MinimalPair> = {}): MinimalPair {
  return {
    id: 'mp_i_01',
    categoryId: 'i_ih',
    categoryLabel: '/i–ɪ/',
    taxonomy: 'vowel_collapse',
    kind: 'vowel_contrast',
    perception: true,
    production: true,
    a: { word: 'ship', ipa: '/ʃɪp/', glossPt: 'enviar, embarcar' },
    b: { word: 'sheep', ipa: '/ʃiːp/', glossPt: 'ovelha' },
    trapPt: 'O /ɪ/ frouxo de ship sai como o /iː/ longo de sheep.',
    sentence: 'We ship the release on Friday.',
    audioA: [
      { voice: 'v-us', accent: 'us', speed: 1, url: 'https://cdn.test/ship-us.mp3' },
      { voice: 'v-uk', accent: 'uk', speed: 1, url: 'https://cdn.test/ship-uk.mp3' },
      { voice: 'v-au', accent: 'au', speed: 1, url: 'https://cdn.test/ship-au.mp3' },
      { voice: 'v-in', accent: 'in', speed: 1, url: 'https://cdn.test/ship-in.mp3' },
    ],
    audioB: [
      { voice: 'v-us', accent: 'us', speed: 1, url: 'https://cdn.test/sheep-us.mp3' },
      { voice: 'v-uk', accent: 'uk', speed: 1, url: 'https://cdn.test/sheep-uk.mp3' },
      { voice: 'v-au', accent: 'au', speed: 1, url: 'https://cdn.test/sheep-au.mp3' },
      { voice: 'v-in', accent: 'in', speed: 1, url: 'https://cdn.test/sheep-in.mp3' },
    ],
    audioReady: true,
    ...overrides,
  }
}

export function pageFixture(): MinimalPairsPage {
  return {
    items: [
      pair(),
      pair({
        id: 'mp_e_01',
        categoryId: 'e_ae',
        categoryLabel: '/ɛ–æ/',
        a: { word: 'bad', ipa: '/bæd/', glossPt: 'ruim' },
        b: { word: 'bed', ipa: '/bɛd/', glossPt: 'cama' },
        trapPt: 'Sem /æ/, bad soa como bed.',
      }),
    ],
    count: 2,
    limit: 8,
    voicesMin: 4,
    prioritizedBy: [
      {
        categoryId: 'i_ih',
        label: '/i–ɪ/',
        taxonomy: 'vowel_collapse',
        mastery: 0.2,
      },
    ],
    noticePt: null,
    countsInScoreboard: false,
    scoreboardNotePt: 'Resultado de drill: não entra no placar global de erros.',
  }
}

export function productionFixture(overrides: Partial<ProductionDrill> = {}): ProductionDrill {
  return {
    pairId: 'mp_i_01',
    targetWord: 'ship',
    targetIpa: '/ʃɪp/',
    expectedIpa: '/ʃɪp/',
    heardIpa: '/ðʃiplɛft/',
    accuracyScore: 42,
    pronScore: 78.4,
    fluencyScore: 88,
    phonemes: [
      { phoneme: 'ʃ', score: 95, expected: true, heard: null },
      { phoneme: 'ɪ', score: 40, expected: true, heard: 'i' },
      { phoneme: 'p', score: 100, expected: true, heard: null },
    ],
    deviations: [
      {
        taxonomy: 'vowel_collapse',
        word: 'ship',
        expectedIpa: 'ʃɪp',
        heardIpa: 'ʃip',
        score: 40,
        rule: 'vowel_i_ih_merge: ɪ→i',
      },
    ],
    indicative: true,
    affectsRating: false,
    countsInScoreboard: false,
    scoreboardNotePt: 'Resultado de drill: não entra no placar global de erros.',
    notePt: 'Nota indicativa do CAPT: palavra isolada é o caso menos confiável.',
    ...overrides,
  }
}

export function fakeRecorder(): RecorderPort {
  return {
    start: async () => undefined,
    stop: async () => new Blob(['take'], { type: 'audio/wav' }),
    cancel: () => undefined,
  }
}
