import { describe, expect, it } from 'vitest'
import type {
  GuideVariant,
  HistoryTake,
  Progression,
  StudioOpen,
  Take,
  TakeAudit,
  TakeEvaluation,
} from '@/features/studio/types'
import {
  clipUrl,
  currentHistory,
  currentProgression,
  currentTake,
  displayedSentence,
  fatigueNotice,
  formatScore,
  guideClips,
  guideSpeeds,
  initialRegister,
  nextGuideSpeed,
  practiceText,
  scoreTone,
  selectorVariants,
  targetNotice,
  wordTooltip,
  wordTooltipTitle,
} from '@/features/studio/view'
import {
  RATING_AGAIN,
  RATING_HARD,
  STUDIO_TRIGGER_RATINGS,
  shouldOpenTakeStudio,
  takeStudioTrigger,
} from '@/features/studio/review-seam'

/**
 * Tests of the presentation helpers and the review seam of the Take Studio
 * (ROADMAP T6.1). The bands, the register selection, the clip fallback, the
 * progression rule and the Again/Hard trigger are pure functions, so they are
 * tested without rendering.
 */

const CARD_ID = 'card-a'
const ATTEMPT = 'attempt-a'

const AUDIT: TakeAudit = {
  sentence: 'The ship left.',
  words: [
    {
      index: 0,
      token: 'The',
      word: 'the',
      score: 100,
      mark: 'none',
      expectedIpa: 'ðə',
      heardIpa: 'ðə',
      taxonomy: null,
      rule: null,
      pbHint: null,
    },
    {
      index: 1,
      token: 'ship',
      word: 'ship',
      score: 74,
      mark: 'amber',
      expectedIpa: 'ʃɪp',
      heardIpa: 'ʃip',
      taxonomy: 'vowel_collapse',
      rule: 'vowel_i_ih_merge',
      pbHint: 'Tensa é longa e espalhada.',
    },
  ],
  deviations: [
    {
      taxonomy: 'vowel_collapse',
      word: 'ship',
      expectedIpa: 'ɪ',
      heardIpa: 'i',
      score: 40,
      rule: 'vowel_i_ih_merge',
      pbHint: 'Tensa é longa e espalhada.',
    },
  ],
  tips: ['Tensa é longa e espalhada.'],
  overall: {
    accuracyScore: 74,
    fluencyScore: 88,
    completenessScore: 100,
    prosodyScore: null,
    pronScore: null,
  },
}

const VARIANTS: GuideVariant[] = [
  {
    register: 'target',
    text: 'The ship left.',
    audio: [{ speed: 1, url: 'https://minio.test/cards/a/target_1.mp3' }],
  },
  {
    register: 'casual',
    text: 'The ship took off.',
    audio: [
      { speed: 0.75, url: 'https://minio.test/cards/a/casual_0.75.mp3' },
      { speed: 1, url: 'https://minio.test/cards/a/casual_1.mp3' },
      { speed: 1.15, url: 'https://minio.test/cards/a/casual_1.15.mp3' },
    ],
  },
  {
    register: 'native',
    text: 'The ship has left.',
    audio: [{ speed: 1, url: 'https://minio.test/cards/a/native_1.mp3' }],
  },
]

function progression(overrides: Partial<Progression> = {}): Progression {
  return {
    guideSpeeds: [0.75, 1, 1.15],
    targetScore: 80,
    nextSpeed: 0.75,
    minReps: 5,
    maxReps: 8,
    reps: 1,
    fatigue: false,
    suggestOtherPassage: false,
    canTakeMore: true,
    targetReached: false,
    ...overrides,
  }
}

function take(overrides: Partial<Take> = {}): Take {
  return {
    takeId: 'take-1',
    cardId: CARD_ID,
    attemptId: ATTEMPT,
    register: 'casual',
    guideSpeed: 0.75,
    score: 74,
    bestScore: 74,
    isBest: true,
    targetReached: false,
    createdAt: '2026-12-01T18:00:00Z',
    latencyMs: 820,
    requests: 2,
    audioUrl: 'https://minio.test/takes/a/take.wav',
    audit: AUDIT,
    ...overrides,
  }
}

function studio(overrides: Partial<StudioOpen> = {}): StudioOpen {
  return {
    card: {
      cardId: CARD_ID,
      status: 'active',
      promptCue: 'Peça o prazo revisado',
      targetSentence: 'The ship left.',
      targetIpa: 'ðə ʃɪp lɛft',
      pbTrapTip: "'ship' — não 'sheep'.",
    },
    variants: VARIANTS,
    attemptId: ATTEMPT,
    history: {
      takes: [
        {
          takeId: 'take-1',
          score: 74,
          register: 'casual',
          guideSpeed: 0.75,
          createdAt: '2026-12-01T18:00:00Z',
          latencyMs: 820,
          isBest: true,
        } satisfies HistoryTake,
      ],
      count: 1,
      bestScore: 74,
      bestTakeId: 'take-1',
    },
    progression: progression(),
    latest: take(),
    ...overrides,
  }
}

function evaluation(overrides: Partial<TakeEvaluation> = {}): TakeEvaluation {
  return {
    take: take({
      score: 88,
      bestScore: 88,
      register: 'native',
      targetReached: true,
      audit: { ...AUDIT, overall: { ...AUDIT.overall, accuracyScore: 88 } },
    }),
    history: {
      takes: [],
      count: 2,
      bestScore: 88,
      bestTakeId: 'take-1',
    },
    progression: progression({ reps: 2, nextSpeed: 1, targetReached: true }),
    evidence: {},
    idempotentReplay: false,
    ...overrides,
  }
}

describe('score bands', () => {
  it('uses the ROADMAP tones: red below 70, amber 70–79, neutral from 80', () => {
    expect(scoreTone(69.9)).toBe('low')
    expect(scoreTone(70)).toBe('mid')
    expect(scoreTone(79.9)).toBe('mid')
    expect(scoreTone(80)).toBe('high')
  })

  it('formats a score in pt-BR', () => {
    expect(formatScore(72.5)).toBe('72,5')
    expect(formatScore(72)).toBe('72,0')
  })
})

describe('register selection', () => {
  it('offers only the three canonical registers', () => {
    expect(
      selectorVariants(studio()).map((variant) => variant.register)
    ).toEqual(['casual', 'native'])
  })

  it('opens on the register of the latest take', () => {
    expect(initialRegister(studio())).toBe('casual')
  })

  it('falls back to the first available register', () => {
    const manual = studio({
      variants: [VARIANTS[0], VARIANTS[2]],
      latest: null,
    })

    expect(initialRegister(manual)).toBe('native')
    expect(initialRegister(manual, 'formal')).toBe('native')
  })

  it('returns the practice text of the selected register', () => {
    expect(practiceText(studio(), 'native')).toBe('The ship has left.')
    expect(practiceText(studio(), 'formal')).toBe('The ship left.')
  })
})

describe('guide clips', () => {
  it('lists the clips of the register, ascending', () => {
    expect(guideClips(studio(), 'casual').map((clip) => clip.speed)).toEqual([
      0.75, 1, 1.15,
    ])
  })

  it('falls back to the target clips when the register has none rendered', () => {
    const card = studio({
      variants: VARIANTS.map((variant) =>
        variant.register === 'casual' ? { ...variant, audio: [] } : variant
      ),
    })

    expect(guideClips(card, 'casual').map((clip) => clip.speed)).toEqual([1])
    expect(guideSpeeds(card, 'casual')).toEqual([1])
  })

  it('resolves the closest rendered clip URL', () => {
    const card = studio({
      variants: VARIANTS.map((variant) =>
        variant.register === 'casual'
          ? { ...variant, audio: variant.audio.slice(0, 1) }
          : variant
      ),
    })

    expect(clipUrl(card, 'casual', 1.15)).toBe(
      'https://minio.test/cards/a/casual_0.75.mp3'
    )
    expect(clipUrl(studio(), 'native', 1.15)).toBe(
      'https://minio.test/cards/a/native_1.mp3'
    )
  })
})

describe('audited sentence and progression', () => {
  it('shows the marks of the last take of the selected register', () => {
    const displayed = displayedSentence(studio(), null, 'casual')

    expect(displayed.audit?.overall.accuracyScore).toBe(74)
    expect(displayed.fromTake).toBe(true)
    expect(displayed.text).toBe('The ship left.')
  })

  it('never borrows the marks of another register', () => {
    const displayed = displayedSentence(studio(), null, 'native')

    expect(displayed.audit).toBeNull()
    expect(displayed.fromTake).toBe(false)
    expect(displayed.text).toBe('The ship has left.')
  })

  it('prefers the fresh evaluation over the stored take', () => {
    const fresh = evaluation()
    const displayed = displayedSentence(studio(), fresh, 'native')

    expect(displayed.audit?.overall.accuracyScore).toBe(88)
    expect(displayed.audit).toBeTruthy()
    expect(currentTake(studio(), fresh)?.score).toBe(88)
    expect(currentProgression(studio(), fresh).reps).toBe(2)
    expect(currentHistory(studio(), fresh).bestScore).toBe(88)
  })

  it('promotes the next guide speed to the returned progression', () => {
    expect(nextGuideSpeed(studio(), 'casual', null)).toBe(0.75)
    expect(nextGuideSpeed(studio(), 'casual', evaluation())).toBe(1)
  })

  it('never auto-promotes past 1,0x', () => {
    const promoted = evaluation({
      progression: progression({ nextSpeed: 1.15, targetReached: true }),
    })

    expect(nextGuideSpeed(studio(), 'casual', promoted)).toBe(1.15)
    const no115 = studio({
      variants: VARIANTS.map((variant) =>
        variant.register === 'casual'
          ? { ...variant, audio: variant.audio.slice(0, 2) }
          : variant
      ),
    })
    expect(nextGuideSpeed(no115, 'casual', promoted)).toBe(1)
  })
})

describe('notices and tooltip', () => {
  it('warns about fatigue at the repetition cap', () => {
    expect(
      fatigueNotice(progression({ reps: 8, fatigue: true, canTakeMore: false }))
    ).toContain('Troque de trecho')
    expect(fatigueNotice(progression({ reps: 2 }))).toBeNull()
  })

  it('announces the target score', () => {
    expect(targetNotice(progression({ targetReached: true }))).toContain(
      'Alvo atingido'
    )
    expect(targetNotice(progression())).toBeNull()
  })

  it('builds the tooltip with expected vs heard IPA and the PB tip', () => {
    const word = AUDIT.words[1]

    expect(wordTooltip(word)).toBe(
      'ship: 74,0 · esperado /ʃɪp/ · ouvido /ʃip/ · Tensa é longa e espalhada.'
    )
    expect(wordTooltipTitle(word)).toBe('Entre 70 e 79 — quase lá')
    expect(wordTooltipTitle(AUDIT.words[0])).toBe('Palavra auditada')
  })
})

describe('review seam (Again/Hard opens the studio)', () => {
  it('maps the FSRS ratings of the review', () => {
    expect(STUDIO_TRIGGER_RATINGS).toEqual([RATING_AGAIN, RATING_HARD])
    expect(shouldOpenTakeStudio(1)).toBe(true)
    expect(shouldOpenTakeStudio(2)).toBe(true)
    expect(shouldOpenTakeStudio(3)).toBe(false)
    expect(shouldOpenTakeStudio(4)).toBe(false)
    expect(shouldOpenTakeStudio(null)).toBe(false)
    expect(shouldOpenTakeStudio(undefined)).toBe(false)
    expect(shouldOpenTakeStudio(0)).toBe(false)
  })

  it('builds the trigger the review hands over', () => {
    expect(takeStudioTrigger(CARD_ID, 1, 'formal')).toEqual({
      cardId: CARD_ID,
      rating: 1,
      register: 'formal',
    })
    expect(takeStudioTrigger(CARD_ID, 4)).toBeNull()
  })
})
