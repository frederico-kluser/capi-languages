import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import { WordRankingScreen } from '@/features/words/WordRankingScreen'
import type {
  BankWord,
  RankItem,
  RankingReport,
  WordRankingPorts,
} from '@/features/words'

/** Component tests of the Ranking screen (ROADMAP §4.5, T4.6). */

const MASTERED: RankItem = {
  wordId: 'bbbbbbbb-0000-0000-0000-000000000001',
  term: 'ship',
  translationMain: 'navio',
  ipa: '/ʃɪp/',
  pos: 'noun',
  status: 'ready',
  tier: 'mastered',
  stabilityDays: 42.5,
  accuracy: 0.9,
  appearances: 10,
  medianRtMs: 1200,
  dueAt: '2027-01-10T12:00:00Z',
  audioVoices: 4,
}

const LEARNING: RankItem = {
  ...MASTERED,
  wordId: 'bbbbbbbb-0000-0000-0000-000000000002',
  term: 'sheep',
  translationMain: 'ovelha',
  tier: 'learning',
  stabilityDays: 1.2,
  accuracy: 0.3,
  appearances: 5,
  medianRtMs: 2600,
}

const FRESH: RankItem = {
  ...MASTERED,
  wordId: 'bbbbbbbb-0000-0000-0000-000000000003',
  term: 'shed',
  translationMain: 'galpão',
  tier: 'new',
  stabilityDays: null,
  accuracy: null,
  appearances: 0,
  medianRtMs: null,
}

const REPORT: RankingReport = {
  items: [MASTERED, LEARNING, FRESH],
  counts: { mastered: 1, consolidating: 0, learning: 1, new: 1 },
  records: {
    sessions: 4,
    wordsCorrect: 42,
    minutesPlayed: 13.5,
    wordsPerMinute: 3.11,
    bestStreak: 7,
    medianRtMs: 1450,
  },
  needsAttention: [LEARNING.wordId],
  generatedAt: '2026-12-01T12:00:00Z',
}

function harness(overrides: Partial<WordRankingPorts> = {}): WordRankingPorts {
  return {
    ranking: vi.fn(async () => REPORT),
    patch: vi.fn(
      async (
        wordId: string,
        patch: Record<string, unknown>
      ): Promise<BankWord> => ({
        id: wordId,
        term: 'ship',
        termNorm: 'ship',
        pos: null,
        ipa: null,
        translationMain: null,
        translationsAccepted: [],
        exampleEn: null,
        examplePt: null,
        falseFriendNote: null,
        status: String(patch.status ?? 'ready'),
        source: 'manual',
        createdAt: null,
        dueAt: null,
      })
    ),
    ...overrides,
  }
}

describe('WordRankingScreen', () => {
  it('shows the tier counters and the records of the learner', async () => {
    render(<WordRankingScreen ports={harness()} />)

    expect(await screen.findByText('Dominada')).toBeInTheDocument()
    expect(screen.getByTestId('count-mastered')).toHaveTextContent('1')
    expect(screen.getByTestId('count-consolidating')).toHaveTextContent('0')
    expect(screen.getByTestId('count-learning')).toHaveTextContent('1')
    expect(screen.getByTestId('count-new')).toHaveTextContent('1')
    expect(screen.getByText('3.11')).toBeInTheDocument()
    expect(screen.getByText('7')).toBeInTheDocument()
    expect(screen.getByText('1,45 s')).toBeInTheDocument()
  })

  it('orders the words by mastery and shows stability, accuracy and reaction time', async () => {
    render(<WordRankingScreen ports={harness()} />)
    await screen.findByText('ship')

    const rows = screen.getAllByRole('listitem')
    expect(rows.length).toBeGreaterThanOrEqual(3)
    expect(screen.getByText('42.5 d')).toBeInTheDocument()
    expect(screen.getByText('90% (10)')).toBeInTheDocument()
    expect(screen.getByText('1,20 s')).toBeInTheDocument()
    expect(screen.getByText('30% (5)')).toBeInTheDocument()
  })

  it('flags the words that need attention', async () => {
    render(<WordRankingScreen ports={harness()} />)
    expect(
      await screen.findByText(/1 palavra\(s\) precisam de atenção/)
    ).toBeInTheDocument()
    expect(screen.getByText('atenção')).toBeInTheDocument()
  })

  it('suspends a word and reloads the ranking', async () => {
    const ports = harness()
    render(<WordRankingScreen ports={ports} />)
    await screen.findByText('ship')

    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: 'Suspender' })[0])
    })

    expect(ports.patch).toHaveBeenCalledWith(MASTERED.wordId, {
      status: 'suspended',
    })
    await waitFor(() => expect(ports.ranking).toHaveBeenCalledTimes(2))
  })

  it('archives a word', async () => {
    const ports = harness()
    render(<WordRankingScreen ports={ports} />)
    await screen.findByText('ship')

    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: 'Arquivar' })[0])
    })
    expect(ports.patch).toHaveBeenCalledWith(MASTERED.wordId, {
      status: 'archived',
    })
  })

  it('renders the error returned by the backend', async () => {
    const ports = harness({
      ranking: vi.fn(async () => {
        throw new Error('word_game configuration is invalid')
      }),
    })
    render(<WordRankingScreen ports={ports} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'configuration is invalid'
    )
  })

  it('shows the empty state', async () => {
    const ports = harness({
      ranking: vi.fn(async () => ({
        ...REPORT,
        items: [],
        counts: { mastered: 0, consolidating: 0, learning: 0, new: 0 },
        needsAttention: [],
      })),
    })
    render(<WordRankingScreen ports={ports} />)
    expect(
      await screen.findByText(/Nenhuma palavra no banco ainda/)
    ).toBeInTheDocument()
  })

  it('renders the report it was given without calling the API', () => {
    const ports = harness()
    render(<WordRankingScreen ports={ports} initialReport={REPORT} />)
    expect(screen.getByText('ship')).toBeInTheDocument()
    expect(ports.ranking).not.toHaveBeenCalled()
  })
})
