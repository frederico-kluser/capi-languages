import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import EpisodePlayer from '@/features/today/episode/EpisodePlayer'
import {
  EPISODE_DOWNLOAD_PATH,
  episodeSummary,
  mapEpisodePayload,
  pauseLabel,
  type EpisodeSnapshot,
} from '@/features/today/episode/contract'
import { loadEpisode } from '@/features/today/episode/api'
import { jsonResponse } from '../session-report/fixtures'

/**
 * Tests of the daily episode player (ROADMAP §7 T7.4).
 *
 * Every test drives the block through an injected port, so no test touches the
 * network. They cover the four states the backend can return (`ready`,
 * `skipped`, `missing`, route unavailable), the MP3 download link, the repetition
 * pause marks and the "notas do dia" field.
 */

const READY_WIRE = {
  status: 'ready',
  day: '2026-12-02',
  title: 'Morning brief',
  source: 'llm',
  audio: {
    url: 'memory://bucket/episodes/7/2026-12-02/episode.mp3?expires=900',
    bytes: 12345,
  },
  download_url: EPISODE_DOWNLOAD_PATH,
  estimated_seconds: 296,
  target_seconds: 300,
  short: false,
  segments: [
    {
      speaker: 'A',
      text: 'This is the morning brief.',
      pause_after_ms: 1500,
      cards: [],
      chunk: false,
      audio_url: 'memory://bucket/scripts/lines/a.mp3',
    },
    {
      speaker: 'B',
      text: "I'm not going to be able to hit Friday.",
      pause_after_ms: 3000,
      cards: ['card-1'],
      chunk: false,
      audio_url: 'memory://bucket/scripts/lines/b.mp3',
    },
    {
      speaker: 'B',
      text: "Here's what I can do: a working draft by Wednesday.",
      pause_after_ms: 3000,
      cards: [],
      chunk: true,
      audio_url: 'memory://bucket/scripts/lines/c.mp3',
    },
  ],
  cards_total: 1,
  notes: [
    { index: 0, quote: 'Reunião de sprint: o cliente cobrou a entrega.' },
  ],
  notes_day: '2026-12-02',
  chunk: {
    text: "Here's what I can do: a working draft by Wednesday.",
    function_pt: 'alternativa datada',
  },
  cost: { total_usd: 0.0123 },
  session_id: 'session-1',
  notes_of_day: {
    day: '2026-12-02',
    text: 'Reunião de sprint: o cliente cobrou a entrega.',
    updated_at: '2026-12-02T08:00:00Z',
  },
}

function snapshot(overrides: Partial<EpisodeSnapshot> = {}): EpisodeSnapshot {
  return { ...mapEpisodePayload(READY_WIRE), ...overrides }
}

describe('mapEpisodePayload', () => {
  it('maps the wire payload onto the view model', () => {
    const mapped = mapEpisodePayload(READY_WIRE)

    expect(mapped.status).toBe('ready')
    expect(mapped.day).toBe('2026-12-02')
    expect(mapped.audioUrl).toContain('episode.mp3')
    expect(mapped.downloadUrl).toBe(EPISODE_DOWNLOAD_PATH)
    expect(mapped.segments).toHaveLength(3)
    expect(mapped.segments[1].cards).toEqual(['card-1'])
    expect(mapped.segments[2].chunk).toBe(true)
    expect(mapped.notes[0].quote).toContain('Reunião de sprint')
    expect(mapped.chunk?.functionPt).toBe('alternativa datada')
    expect(mapped.costUsd).toBe(0.0123)
    expect(mapped.notesOfDay?.text).toContain('Reunião de sprint')
  })

  it('is tolerant with missing fields and keeps the canonical download route', () => {
    const mapped = mapEpisodePayload({
      status: 'skipped',
      detail_pt: 'nada vencido',
    })

    expect(mapped.status).toBe('skipped')
    expect(mapped.detail).toBe('nada vencido')
    expect(mapped.audioUrl).toBeNull()
    expect(mapped.segments).toEqual([])
    expect(mapped.downloadUrl).toBe(EPISODE_DOWNLOAD_PATH)
    expect(mapEpisodePayload(null).status).toBe('unavailable')
    expect(mapEpisodePayload('nope').status).toBe('unavailable')
  })

  it('never fabricates a duration, a card count or a cost', () => {
    const empty = mapEpisodePayload({})
    expect(episodeSummary(empty)).toBeNull()
    expect(episodeSummary(mapEpisodePayload(READY_WIRE))).toBe(
      '~5 min · 1 card vencido · 1 nota do dia'
    )
    expect(pauseLabel(0)).toBeNull()
    expect(pauseLabel(3000)).toBe('pausa 3 s para repetir')
  })
})

describe('EpisodePlayer', () => {
  it('shows the loading state while the episode is fetched', () => {
    render(<EpisodePlayer ports={{ load: () => new Promise(() => {}) }} />)

    expect(
      screen.getByText('Carregando o episódio de hoje…')
    ).toBeInTheDocument()
    expect(
      screen.getByRole('article', { name: 'Episódio de hoje' })
    ).toBeInTheDocument()
  })

  it('renders the player, the download link, the pauses and the facts', async () => {
    render(<EpisodePlayer ports={{ load: async () => snapshot() }} />)

    expect(await screen.findByText('Morning brief')).toBeInTheDocument()
    expect(screen.getByText('2026-12-02')).toBeInTheDocument()
    expect(
      screen.getByText('~5 min · 1 card vencido · 1 nota do dia')
    ).toBeInTheDocument()
    const audio = screen.getByLabelText(
      'Áudio do episódio de hoje'
    ) as HTMLAudioElement
    expect(audio.getAttribute('src')).toContain('episode.mp3')
    const download = screen.getByRole('link', { name: 'Baixar MP3' })
    expect(download).toHaveAttribute('href', EPISODE_DOWNLOAD_PATH)
    expect(download).toHaveAttribute('download')
    expect(
      screen.getByText("I'm not going to be able to hit Friday.")
    ).toBeInTheDocument()
    expect(
      screen.getAllByText('pausa 3 s para repetir').length
    ).toBeGreaterThan(0)
    expect(screen.getByText('chunk')).toBeInTheDocument()
    expect(screen.getByText('card')).toBeInTheDocument()
    expect(screen.getByText(/custo de hoje US\$ 0\.0123/)).toBeInTheDocument()
    expect(screen.getAllByText(/Reunião de sprint/).length).toBeGreaterThan(0)
  })

  it('does not invent a player when the route is not mounted', async () => {
    const fetcher = async (): Promise<Response> =>
      jsonResponse({ detail: 'not found' }, 404)
    render(<EpisodePlayer ports={{ load: () => loadEpisode(fetcher) }} />)

    expect(
      await screen.findByText(
        'Episódio de hoje: ainda não disponível neste ambiente.'
      )
    ).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Baixar MP3' })).toBeNull()
    expect(screen.queryByText('Gerar agora')).toBeNull()
  })

  it('explains a skipped day and generates on demand', async () => {
    const generate = vi.fn(async () => snapshot())
    render(
      <EpisodePlayer
        ports={{
          load: async () =>
            mapEpisodePayload({
              status: 'skipped',
              reason: 'nothing_to_weave',
              detail_pt:
                'Nenhum card vencido e nenhuma nota do dia para costurar: o episódio de hoje foi pulado.',
            }),
          generate,
        }}
      />
    )

    expect(
      await screen.findByText(/o episódio de hoje foi pulado/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Gerar agora' }))

    await waitFor(() => expect(generate).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('Morning brief')).toBeInTheDocument()
  })

  it('offers generation when the day was never generated', async () => {
    const generate = vi.fn(async () => snapshot())
    render(
      <EpisodePlayer
        ports={{
          load: async () => mapEpisodePayload({ status: 'missing' }),
          generate,
        }}
      />
    )

    expect(
      await screen.findByText('O episódio de hoje ainda não foi gerado.')
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Gerar agora' }))
    await waitFor(() => expect(generate).toHaveBeenCalledTimes(1))
  })

  it('shows a factual error with a retry instead of crashing', async () => {
    let failing = true
    const load = async () => {
      if (failing) throw new Error('rede caiu')
      return snapshot()
    }
    render(<EpisodePlayer ports={{ load }} />)

    expect(
      await screen.findByText(
        'Não foi possível carregar o episódio de hoje: rede caiu'
      )
    ).toBeInTheDocument()

    failing = false
    fireEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))
    expect(await screen.findByText('Morning brief')).toBeInTheDocument()
  })

  it('edits and saves the "notas do dia" field', async () => {
    const saveNotes = vi.fn(async (text: string) => ({
      day: '2026-12-02',
      text,
      updatedAt: '2026-12-02T09:00:00Z',
    }))
    render(
      <EpisodePlayer ports={{ load: async () => snapshot(), saveNotes }} />
    )

    const editor = (await screen.findByLabelText(
      'Notas do dia'
    )) as HTMLTextAreaElement
    expect(editor.value).toContain('Reunião de sprint')
    fireEvent.change(editor, {
      target: { value: 'Ligação difícil com o cliente.' },
    })
    expect(editor.value).toBe('Ligação difícil com o cliente.')
    fireEvent.click(screen.getByRole('button', { name: 'Salvar notas' }))

    await waitFor(() =>
      expect(saveNotes).toHaveBeenCalledWith('Ligação difícil com o cliente.')
    )
    expect(await screen.findByText('Notas salvas.')).toBeInTheDocument()
  })

  it('reports a save failure without losing the draft', async () => {
    const saveNotes = vi.fn(async () => {
      throw new Error('notas longas demais')
    })
    render(
      <EpisodePlayer
        ports={{
          load: async () => snapshot({ notesOfDay: null }),
          saveNotes,
        }}
      />
    )

    const editor = (await screen.findByLabelText(
      'Notas do dia'
    )) as HTMLTextAreaElement
    fireEvent.change(editor, { target: { value: 'um rascunho' } })
    fireEvent.click(screen.getByRole('button', { name: 'Salvar notas' }))

    expect(
      await screen.findByText('Não foi possível salvar: notas longas demais')
    ).toBeInTheDocument()
    expect(editor.value).toBe('um rascunho')
  })

  it('keeps the v1 screen contracts: no alert role and no fabricated numbers', async () => {
    const { container } = render(
      <EpisodePlayer
        ports={{
          load: async () =>
            mapEpisodePayload({
              status: 'ready',
              title: 'Short brief',
              audio: { url: 'memory://x/episode.mp3' },
              segments: [
                { speaker: 'A', text: 'One line.', pause_after_ms: 0 },
              ],
            }),
        }}
      />
    )

    expect(await screen.findByText('Short brief')).toBeInTheDocument()
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(screen.queryByText(/custo de hoje/)).toBeNull()
    expect(screen.queryByText(/~.* min/)).toBeNull()
    expect(screen.queryByText(/card vencido/)).toBeNull()
  })
})
