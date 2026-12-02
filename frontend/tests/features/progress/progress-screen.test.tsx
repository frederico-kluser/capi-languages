import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import React from 'react'
import { ProgressScreen, mapProgress, type ProgressView } from '@/features/progress'
import { WIRE_PROGRESS } from './fixtures'

/** Component tests of the evolution panel (ROADMAP §7 T8.2). */

function fullView(): ProgressView {
  return mapProgress(WIRE_PROGRESS)
}

function ports(view: ProgressView | (() => Promise<ProgressView>) = fullView()) {
  const load =
    typeof view === 'function' ? vi.fn(view) : vi.fn(async () => view)
  return { load }
}

async function renderFull() {
  const controller = ports()
  const { container } = render(<ProgressScreen ports={controller} />)
  await screen.findByText('Sessões')
  return { controller, container }
}

describe('ProgressScreen', () => {
  it('renders the evidence-based evolution blocks', async () => {
    await renderFull()

    // header totals
    expect(screen.getByText('Sessões')).toBeInTheDocument()
    expect(screen.getByText('Revisões FSRS')).toBeInTheDocument()
    expect(screen.getByText('R$ 3.90')).toBeInTheDocument()

    // what changed: improvements and regressions at the same weight
    expect(screen.getByText('Melhorou')).toBeInTheDocument()
    expect(screen.getByText('Piorou')).toBeInTheDocument()
    expect(
      within(screen.getByTestId('changes-worsened')).getByText('Muletas/100 palavras')
    ).toBeInTheDocument()
    expect(screen.getByText(/variação 1,7/)).toBeInTheDocument()

    // weekly charts (accessible SVG labels)
    expect(screen.getByTestId('metric-wpm')).toBeInTheDocument()
    expect(screen.getByTestId('metric-mlr')).toBeInTheDocument()
    expect(screen.getByTestId('metric-fillers')).toBeInTheDocument()
    expect(screen.getByTestId('metric-interference')).toBeInTheDocument()
    expect(screen.getByTestId('metric-cost')).toBeInTheDocument()

    // CEFR sub-scores per week
    const timeline = screen.getByTestId('cefr-timeline')
    expect(timeline).toHaveTextContent('Pronúncia')
    expect(timeline).toHaveTextContent('C1')
    expect(timeline).toHaveTextContent('B2')

    // Confidence Trend with the EchoWise attribution
    expect(screen.getByTestId('confidence-trend')).toBeInTheDocument()
    expect(screen.getByText(/EchoWise/)).toBeInTheDocument()

    // FSRS load and retention
    expect(screen.getByTestId('fsrs')).toHaveTextContent('cards devidos')
    expect(screen.getByTestId('fsrs')).toHaveTextContent('palavras devidas')

    // word bank tiers, records and the ranking link
    expect(screen.getByTestId('count-mastered')).toHaveTextContent('2')
    expect(screen.getByRole('link', { name: /ranking de palavras/i })).toHaveAttribute(
      'href',
      '/words/ranking'
    )

    // baseline × re-recordings with audio and metrics
    expect(screen.getByTestId('baseline-baseline')).toHaveTextContent('H1 · baseline')
    expect(screen.getByTestId('baseline-recheck')).toHaveTextContent('H6 · re-gravação')

    // monthly audit text (data, not documentation)
    expect(screen.getByTestId('audit-text')).toHaveTextContent('Auditoria CEFR')

    // recent sessions and the honest unavailable list
    expect(screen.getByTestId('recent-sessions')).toHaveTextContent(
      'A sessão cobriu prazos'
    )
    expect(screen.getByTestId('unavailable')).toHaveTextContent(
      'Confidence Trend do minigame'
    )
    expect(screen.getByText(/Gerado em/)).toBeInTheDocument()
  })

  it('renders the audio of a baseline sample', async () => {
    const { container } = await renderFull()
    const audio = container.querySelectorAll('audio')
    expect(audio.length).toBeGreaterThanOrEqual(1)
    expect(audio[0]?.getAttribute('src')).toBe('memory://ep/sample.wav')
  })

  it('shows the empty state without inventing numbers', async () => {
    const empty = mapProgress({
      ...WIRE_PROGRESS,
      weeks: [],
      latest_week: null,
      confidence_trend: { ...WIRE_PROGRESS.confidence_trend, available: false, points: [] },
      baseline: { available: false, samples: [], hint_pt: 'Envie a gravação.' },
      audit: {
        available: false,
        month: null,
        snapshot_week_start: null,
        fusion_audit_md: null,
        hint_pt: 'A auditoria mensal roda no 1.º dia.',
      },
      recent_sessions: [],
      words: { ...WIRE_PROGRESS.words, counts: {}, history: [] },
      unavailable: ['Baseline × re-gravações', 'Auditoria mensal'],
    })
    render(<ProgressScreen ports={ports(empty)} />)
    expect(await screen.findByTestId('progress-empty')).toBeInTheDocument()
    expect(screen.getByText(/Sem evidência medida/)).toBeInTheDocument()
    expect(screen.getByTestId('unavailable')).toHaveTextContent('Baseline × re-gravações')
    expect(screen.queryByTestId('totals')).not.toBeInTheDocument()
    expect(screen.queryByTestId('audit-text')).not.toBeInTheDocument()
  })

  it('shows the error state with a retry action', async () => {
    render(
      <ProgressScreen
        ports={ports(() => Promise.reject(new Error('route not mounted')))}
      />
    )
    expect(await screen.findByRole('alert')).toHaveTextContent('route not mounted')
    expect(screen.getByRole('button', { name: /tentar de novo/i })).toBeInTheDocument()
  })

  it('shows the loading state while the payload is pending', () => {
    render(<ProgressScreen ports={ports(() => new Promise<ProgressView>(() => {}))} />)
    expect(screen.getByText('Carregando a evolução…')).toBeInTheDocument()
    expect(screen.getByText('Recarregar')).toBeDisabled()
  })

  it('links the CSV export of the weekly CEFR series', () => {
    render(<ProgressScreen ports={ports()} />)
    expect(screen.getByRole('link', { name: 'CSV' })).toHaveAttribute(
      'href',
      '/api/ext/progress/cefr.csv'
    )
  })

  it('reloads the panel on demand', async () => {
    const load = vi.fn(async () => fullView())
    render(<ProgressScreen ports={{ load }} />)
    await screen.findByText('Sessões')
    expect(load).toHaveBeenCalledTimes(1)
    screen.getByRole('button', { name: /recarregar/i }).click()
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2))
  })
})
