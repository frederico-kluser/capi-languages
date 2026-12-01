import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import SessionReport from '@/features/session-report/SessionReport'
import TodayScreen from '@/features/today/TodayScreen'
import { loadSessionReport, patchCard, type Fetcher } from '@/features/session-report/api'
import { addSuggestedWord } from '@/features/session-report/api'
import { loadToday } from '@/features/today/api'
import { CARD_ID, SESSION_ID, createFakeApi } from './fixtures'

/**
 * End-to-end style test of the T4.4 flow (ROADMAP §7 T4.4 acceptance):
 *
 *   sessão fictícia → relatório → aceitar card → card aparece na fila do "Hoje".
 *
 * Only the network is mocked, and it is mocked at `fetch` level: the real mappers
 * (`loadSessionReport`, `patchCard`, `loadToday`) run over the responses of an
 * in-memory backend with the card state machine, so the assertion is about the
 * contract between the two screens and the API — not about component internals.
 */

function Harness({ fetcher }: { fetcher: Fetcher }) {
  const [view, setView] = useState<'report' | 'today'>('report')
  return (
    <div>
      <nav aria-label="Navegação">
        <button type="button" onClick={() => setView('report')}>
          Relatório
        </button>
        <button type="button" onClick={() => setView('today')}>
          Hoje
        </button>
      </nav>
      {view === 'report' ? (
        <SessionReport
          sessionId={SESSION_ID}
          ports={{
            load: (sessionId) => loadSessionReport(sessionId, fetcher),
            patchCard: (cardId, body) => patchCard(cardId, body, fetcher),
            addWord: (term, sessionId) => addSuggestedWord(term, sessionId, fetcher),
          }}
        />
      ) : (
        <TodayScreen ports={{ load: () => loadToday(fetcher) }} />
      )}
    </div>
  )
}

describe('session report → Hoje queue', () => {
  it('moves an accepted card from the report into the review queue', async () => {
    const api = createFakeApi()
    render(<Harness fetcher={api.fetcher} />)

    // 1. The fictional session becomes a report with the literal evidence.
    expect(
      await screen.findByText('is very important to align the scope first')
    ).toBeInTheDocument()
    const accept = screen.getAllByRole('button', { name: 'Aceitar' })
    expect(accept).toHaveLength(2)
    expect(screen.getAllByText('Proposto')).toHaveLength(2)

    // 2. Before the decision the queue is empty: a proposed card is not in FSRS.
    fireEvent.click(screen.getByRole('button', { name: 'Hoje' }))
    expect(await screen.findByText('Nenhum card vencido.')).toBeInTheDocument()
    expect(screen.getByText('cards vencidos')).toBeInTheDocument()
    expect(
      screen.queryByText('Recuse o prazo da sexta sem prometer o impossível.')
    ).toBeNull()

    // 3. Accept the first card in the report.
    fireEvent.click(screen.getByRole('button', { name: 'Relatório' }))
    fireEvent.click((await screen.findAllByRole('button', { name: 'Aceitar' }))[0])
    expect(await screen.findByText('No FSRS')).toBeInTheDocument()

    const patches = api.calls.filter((call) => call.method === 'PATCH')
    expect(patches).toHaveLength(1)
    expect(patches[0].url).toBe(`/api/ext/cards/${CARD_ID}`)
    expect(patches[0].body).toEqual({ status: 'active' })

    // 4. The accepted card is now the queue of "Hoje"; the discarded-free one is not.
    fireEvent.click(screen.getByRole('button', { name: 'Hoje' }))
    expect(
      await screen.findByText('Recuse o prazo da sexta sem prometer o impossível.')
    ).toBeInTheDocument()
    expect(screen.getByText('card vencido')).toBeInTheDocument()
    expect(screen.queryByText('cards vencidos')).toBeNull()
    expect(screen.queryByText('Nenhum card vencido.')).toBeNull()
    expect(screen.queryByText('Explique por que o prazo precisa mudar.')).toBeNull()

    // 5. Back in the report, the decision survived the round trip.
    fireEvent.click(screen.getByRole('button', { name: 'Relatório' }))
    expect(await screen.findByText('No FSRS')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Aceitar' })).toHaveLength(1)
  })

  it('adds a suggested word to the bank through the API and keeps it there', async () => {
    const api = createFakeApi()
    render(<Harness fetcher={api.fetcher} />)

    fireEvent.click(await screen.findByRole('button', { name: 'Adicionar ao banco' }))

    await waitFor(() =>
      expect(api.calls.some((call) => call.method === 'POST' && call.url === '/api/ext/words')).toBe(
        true
      )
    )
    expect(await screen.findByRole('button', { name: 'No banco' })).toBeDisabled()
    expect(screen.getByText(/“deadline” entrou no banco de palavras/)).toBeInTheDocument()
  })
})
