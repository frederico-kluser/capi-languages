import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import SessionReport from '@/features/session-report/SessionReport'
import { ReportNotReadyError, SessionReportError } from '@/features/session-report/api'
import {
  mapSessionReport,
  type CardUpdate,
  type SessionReport as ReportView,
} from '@/features/session-report/contract'
import type { SessionReportPorts } from '@/features/session-report/useSessionReport'
import { CARD_ID, EMPTY_INSIGHTS_WIRE, INSIGHTS_WIRE, SESSION_ID } from './fixtures'

/**
 * Component tests of the session report (ROADMAP §7 T4.4).
 *
 * The screen is driven through its injected ports, so no network is involved and
 * every assertion is about what the learner sees: the literal quote of each
 * finding, the audio of that turn, the three registers, the accept/edit/discard
 * decisions and the suggested words.
 */

const TARGET_SENTENCE = "I can't commit to Friday, but I can deliver by Wednesday."

function makePorts(overrides: Partial<SessionReportPorts> = {}): SessionReportPorts {
  return {
    load: async () => mapSessionReport(INSIGHTS_WIRE),
    patchCard: async (cardId: string, body): Promise<CardUpdate> => ({
      id: cardId,
      status: body.status ?? 'proposed',
      promptCue: body.prompt_cue ?? 'Recuse o prazo da sexta sem prometer o impossível.',
      targetSentence: body.target_sentence ?? TARGET_SENTENCE,
      registers: {
        casual: body.registers?.casual ?? '',
        native: body.registers?.native ?? '',
        formal: body.registers?.formal ?? '',
      },
      targetIpa: body.target_ipa ?? '',
      pbTrapTip: body.pb_trap_tip ?? '',
      tags: body.tags ?? [],
      dueAt: body.status === 'active' ? '2026-12-02T19:00:00Z' : null,
      audioUrl: null,
    }),
    addWord: async (term: string) => ({ created: true, term }),
    ...overrides,
  }
}

function reportWith(overrides: Partial<ReportView>): ReportView {
  return { ...mapSessionReport(INSIGHTS_WIRE), ...overrides }
}

describe('SessionReport', () => {
  it('shows the loading state while the report is being fetched', () => {
    const { container } = render(
      <SessionReport sessionId={SESSION_ID} ports={makePorts({ load: () => new Promise(() => {}) })} />
    )

    expect(screen.getByText('Carregando o relatório…')).toBeInTheDocument()
    expect(container.querySelector('[aria-busy="true"]')).not.toBeNull()
  })

  it('renders the backend error and retries the load', async () => {
    const load = vi
      .fn<(sessionId: string) => Promise<ReportView>>()
      .mockRejectedValueOnce(new SessionReportError('insights unavailable', 500))
      .mockResolvedValue(mapSessionReport(INSIGHTS_WIRE))
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts({ load })} />)

    expect(await screen.findByRole('alert')).toHaveTextContent('insights unavailable')

    fireEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))

    expect(
      await screen.findByText('is very important to align the scope first')
    ).toBeInTheDocument()
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('says the report is not ready while the synthesizer has not run (409)', async () => {
    render(
      <SessionReport
        sessionId={SESSION_ID}
        ports={makePorts({
          load: async () => {
            throw new ReportNotReadyError('insights not ready yet')
          },
        })}
      />
    )

    expect(await screen.findByText('O relatório ainda não está pronto.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Tentar de novo' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('renders every finding with its literal quote, the turn audio and three registers', async () => {
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts()} />)

    // Summary and the sober header of the synthesis.
    expect(
      await screen.findByText(/Você defendeu o escopo, mas a recusa ao prazo soou evasiva/)
    ).toBeInTheDocument()

    // Error patterns: literal quote + correction + Portuguese explanation.
    expect(screen.getByText('is very important to align the scope first')).toBeInTheDocument()
    expect(screen.getByText('is not what the client asked for')).toBeInTheDocument()
    expect(screen.getByText('gravidade 2/3')).toBeInTheDocument()
    expect(screen.getByText('recorrente')).toBeInTheDocument()
    expect(screen.getByText("It's very important to align the scope first.")).toBeInTheDocument()
    expect(screen.getByText(/o inglês exige o expletivo it/)).toBeInTheDocument()

    // One player per cited turn, with the signed URL the API minted.
    const players = screen.getAllByLabelText('Áudio do turno')
    expect(players).toHaveLength(6)
    expect(players[0].getAttribute('src')).toContain('X-Amz-Signature')

    // Collocations in the three registers of §4.1.
    expect(screen.getByText('make a fast decision')).toBeInTheDocument()
    expect(screen.getByText('make a quick call on it')).toBeInTheDocument()
    expect(screen.getByText('make a quick decision')).toBeInTheDocument()
    expect(screen.getByText('reach a decision promptly')).toBeInTheDocument()

    // Pragmatic note.
    expect(screen.getByText('Nota pragmática')).toBeInTheDocument()
    expect(screen.getByText(/O cliente pediu a entrega na sexta/)).toBeInTheDocument()

    // Fluency metrics.
    expect(screen.getByText('104,5')).toBeInTheDocument()
    expect(screen.getByText('Pausas longas (> 1 s)')).toBeInTheDocument()

    // Activities carry the Portuguese "why".
    expect(screen.getByText('Autorreparo do expletivo it')).toBeInTheDocument()
    expect(screen.getByText(/O erro de sujeito expletivo apareceu duas vezes/)).toBeInTheDocument()

    // Suggested words and the next focus.
    expect(screen.getByText('deadline')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Adicionar ao banco' })).toBeInTheDocument()
    expect(screen.getByText('Foco da próxima sessão')).toBeInTheDocument()
    expect(screen.getAllByText('missing_dummy_it').length).toBeGreaterThanOrEqual(2)
  })

  it('never renders generic praise and drops strengths without evidence', async () => {
    render(
      <SessionReport
        sessionId={SESSION_ID}
        ports={makePorts({
          load: async () =>
            reportWith({
              strengths: [
                { text: 'Você foi excelente, parabéns!', evidence: [] },
                { text: 'Você sustentou o escopo.', evidence: [] },
              ],
            }),
        })}
      />
    )

    expect(await screen.findByText('deadline')).toBeInTheDocument()
    expect(screen.queryByText(/excelente/i)).toBeNull()
    expect(screen.queryByText(/parabéns/i)).toBeNull()
    expect(screen.queryByText('Pontos fortes com evidência')).toBeNull()
  })

  it('shows the strength when it arrived with evidence', async () => {
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts()} />)

    expect(await screen.findByText('Pontos fortes com evidência')).toBeInTheDocument()
    expect(
      screen.getByText('Você sustentou a posição de escopo sem recuar na terceira objeção.')
    ).toBeInTheDocument()
  })

  it('accepts a card and shows it as scheduled after the backend confirms', async () => {
    const patchCard = vi.fn(makePorts().patchCard!)
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts({ patchCard })} />)

    const accept = await screen.findAllByRole('button', { name: 'Aceitar' })
    expect(accept).toHaveLength(2)
    fireEvent.click(accept[0])

    await waitFor(() => expect(screen.getByText('No FSRS')).toBeInTheDocument())
    expect(patchCard).toHaveBeenCalledWith(CARD_ID, { status: 'active' })
    expect(screen.getByText(/Cartão aceito: entra na fila de revisão/)).toBeInTheDocument()
    expect(screen.getByText('vence em 02/12/2026')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Aceitar' })).toHaveLength(1)
  })

  it('edits a card without accepting it', async () => {
    const patchCard = vi.fn(makePorts().patchCard!)
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts({ patchCard })} />)

    fireEvent.click((await screen.findAllByRole('button', { name: 'Editar' }))[0])
    fireEvent.change(screen.getByLabelText('Frase-alvo'), {
      target: { value: 'I can commit to Wednesday.' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Salvar' }))

    await waitFor(() =>
      expect(patchCard).toHaveBeenCalledWith(
        CARD_ID,
        expect.objectContaining({ target_sentence: 'I can commit to Wednesday.' })
      )
    )
    const body = patchCard.mock.calls[0][1] as Record<string, unknown>
    expect(body.status).toBeUndefined()
    expect(await screen.findByText('I can commit to Wednesday.')).toBeInTheDocument()
    expect(screen.getByText('Cartão atualizado.')).toBeInTheDocument()
  })

  it('discards a card and keeps it visible as discarded', async () => {
    const patchCard = vi.fn(makePorts().patchCard!)
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts({ patchCard })} />)

    fireEvent.click((await screen.findAllByRole('button', { name: 'Descartar' }))[0])

    await waitFor(() => expect(screen.getByText('Descartado')).toBeInTheDocument())
    expect(patchCard).toHaveBeenCalledWith(CARD_ID, { status: 'archived' })
    expect(screen.getAllByRole('button', { name: 'Aceitar' })).toHaveLength(1)
  })

  it('adds a suggested word to the bank only after the click', async () => {
    const addWord = vi.fn(async (term: string) => ({ created: true, term }))
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts({ addWord })} />)

    const button = await screen.findByRole('button', { name: 'Adicionar ao banco' })
    expect(addWord).not.toHaveBeenCalled()

    fireEvent.click(button)

    await waitFor(() => expect(addWord).toHaveBeenCalledWith('deadline', SESSION_ID))
    expect(await screen.findByRole('button', { name: 'No banco' })).toBeDisabled()
    expect(screen.getByText(/“deadline” entrou no banco de palavras/)).toBeInTheDocument()
  })

  it('reports a word that was already in the bank', async () => {
    const addWord = vi.fn(async (term: string) => ({ created: false, term }))
    render(<SessionReport sessionId={SESSION_ID} ports={makePorts({ addWord })} />)

    fireEvent.click(await screen.findByRole('button', { name: 'Adicionar ao banco' }))

    expect(await screen.findByRole('button', { name: 'Já estava no banco' })).toBeDisabled()
    expect(screen.getByText(/“deadline” já estava no banco de palavras/)).toBeInTheDocument()
  })

  it('shows the empty state when nothing has evidence', async () => {
    render(
      <SessionReport
        sessionId={SESSION_ID}
        ports={makePorts({ load: async () => mapSessionReport(EMPTY_INSIGHTS_WIRE) })}
      />
    )

    expect(
      await screen.findByText('Nenhum achado com evidência nesta sessão.')
    ).toBeInTheDocument()
    expect(screen.getByText(/Sessão curta: você respondeu duas perguntas/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Aceitar' })).toBeNull()
  })

  it('is honest when the turn has no signed audio URL', async () => {
    render(
      <SessionReport
        sessionId={SESSION_ID}
        ports={makePorts({ load: async () => mapSessionReport({ ...INSIGHTS_WIRE, evidence: {} }) })}
      />
    )

    expect(
      await screen.findByText('is very important to align the scope first')
    ).toBeInTheDocument()
    expect(screen.queryAllByLabelText('Áudio do turno')).toHaveLength(0)
    expect(screen.getAllByText('Áudio do turno indisponível')).toHaveLength(6)
  })

  it('does not offer a decision for a card that was already decided', async () => {
    const decided = reportWith({
      cards: mapSessionReport(INSIGHTS_WIRE).cards.map((card, index) =>
        index === 0 ? { ...card, status: 'active' } : card
      ),
    })
    render(
      <SessionReport sessionId={SESSION_ID} ports={makePorts({ load: async () => decided })} />
    )

    expect(await screen.findByText('No FSRS')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Aceitar' })).toHaveLength(1)
  })
})
