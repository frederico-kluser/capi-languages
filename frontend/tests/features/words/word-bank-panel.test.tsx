import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import { WordBankPanel } from '@/features/words/WordBankPanel'
import type { BankWord, WordBankPorts } from '@/features/words'

/** Component tests of the vocabulary bank screen (ROADMAP §4.5, T4.6). */

const SHIP: BankWord = {
  id: 'aaaaaaaa-0000-0000-0000-000000000001',
  term: 'ship',
  termNorm: 'ship',
  pos: 'noun',
  ipa: '/ʃɪp/',
  translationMain: 'navio',
  translationsAccepted: [],
  exampleEn: 'The ship left the harbour.',
  examplePt: 'O navio deixou o porto.',
  falseFriendNote: null,
  status: 'ready',
  source: 'manual',
  createdAt: '2026-12-01T12:00:00Z',
  dueAt: null,
}

const SHEEP: BankWord = {
  ...SHIP,
  id: 'aaaaaaaa-0000-0000-0000-000000000002',
  term: 'sheep',
  termNorm: 'sheep',
  ipa: '/ʃiːp/',
  translationMain: 'ovelha',
  status: 'suspended',
}

function harness(overrides: Partial<WordBankPorts> = {}): WordBankPorts {
  return {
    list: vi.fn(async () => [SHIP, SHEEP]),
    add: vi.fn(async () => ({
      ...SHIP,
      id: 'aaaaaaaa-0000-0000-0000-000000000003',
      term: 'shed',
      termNorm: 'shed',
      translationMain: 'galpão',
      status: 'enriching',
      ipa: null,
    })),
    // The real client maps `translation_main`/`status` from the wire, so the fake
    // does the same instead of spreading the snake_case patch into the row.
    patch: vi.fn(async (wordId: string, patch: Record<string, unknown>) => {
      const base = wordId === SHIP.id ? SHIP : SHEEP
      return {
        ...base,
        status: typeof patch.status === 'string' ? patch.status : base.status,
        translationMain:
          typeof patch.translation_main === 'string'
            ? patch.translation_main
            : base.translationMain,
      }
    }),
    ...overrides,
  }
}

describe('WordBankPanel', () => {
  it('lists the bank with the status of each word', async () => {
    render(<WordBankPanel ports={harness()} />)

    expect(await screen.findByText('ship')).toBeInTheDocument()
    expect(screen.getByText('/ʃɪp/')).toBeInTheDocument()
    expect(screen.getByText('navio')).toBeInTheDocument()
    expect(screen.getByText('Pronta')).toBeInTheDocument()
    expect(screen.getByText('Suspensa')).toBeInTheDocument()
  })

  it('adds a word through the form and clears the inputs', async () => {
    const ports = harness()
    render(<WordBankPanel ports={ports} />)
    await screen.findByText('ship')

    fireEvent.change(screen.getByLabelText('Palavra (inglês)'), {
      target: { value: 'shed' },
    })
    fireEvent.change(screen.getByLabelText('Tradução (opcional)'), {
      target: { value: 'galpão' },
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Adicionar' }))
    })

    expect(ports.add).toHaveBeenCalledWith('shed', 'galpão')
    expect(screen.getByText('shed')).toBeInTheDocument()
    expect(screen.getByLabelText('Palavra (inglês)')).toHaveValue('')
    expect(screen.getByText(/enriquecimento preenche/)).toBeInTheDocument()
  })

  it('does not submit an empty word', async () => {
    const ports = harness()
    render(<WordBankPanel ports={ports} />)
    await screen.findByText('ship')

    expect(screen.getByRole('button', { name: 'Adicionar' })).toBeDisabled()
    expect(ports.add).not.toHaveBeenCalled()
  })

  it('suspends and resumes a word', async () => {
    const ports = harness()
    render(<WordBankPanel ports={ports} />)
    await screen.findByText('ship')

    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: 'Suspender' })[0])
    })
    expect(ports.patch).toHaveBeenCalledWith(SHIP.id, { status: 'suspended' })
    await waitFor(() => expect(screen.getAllByText('Suspensa')).toHaveLength(2))

    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: 'Retomar' })[0])
    })
    expect(ports.patch).toHaveBeenLastCalledWith(expect.any(String), {
      status: 'ready',
    })
  })

  it('edits the translation of a word', async () => {
    const ports = harness()
    render(<WordBankPanel ports={ports} />)
    await screen.findByText('ship')

    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: 'Editar' })[0])
    })
    const input = screen.getByLabelText('Tradução de ship')
    fireEvent.change(input, { target: { value: 'embarcação' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Salvar' }))
    })

    expect(ports.patch).toHaveBeenCalledWith(SHIP.id, {
      translation_main: 'embarcação',
    })
    expect(screen.getByText('embarcação')).toBeInTheDocument()
  })

  it('archives a word', async () => {
    const ports = harness()
    render(<WordBankPanel ports={ports} />)
    await screen.findByText('ship')

    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: 'Arquivar' })[0])
    })
    expect(ports.patch).toHaveBeenCalledWith(SHIP.id, { status: 'archived' })
  })

  it('filters the bank by query', async () => {
    const ports = harness()
    render(<WordBankPanel ports={ports} />)
    await screen.findByText('ship')

    fireEvent.change(screen.getByLabelText('Filtrar'), {
      target: { value: 'she' },
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Buscar' }))
    })
    expect(ports.list).toHaveBeenLastCalledWith('she')
  })

  it('renders the error returned by the backend', async () => {
    const ports = harness({
      add: vi.fn(async () => {
        throw new Error('term is empty')
      }),
    })
    render(<WordBankPanel ports={ports} />)
    await screen.findByText('ship')

    fireEvent.change(screen.getByLabelText('Palavra (inglês)'), {
      target: { value: '   ' },
    })
    // The button stays disabled for a blank term, so the error path is the list's.
    fireEvent.change(screen.getByLabelText('Palavra (inglês)'), {
      target: { value: 'x' },
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Adicionar' }))
    })
    expect(screen.getByRole('alert')).toHaveTextContent('term is empty')
  })

  it('shows the empty state', async () => {
    render(<WordBankPanel ports={harness({ list: vi.fn(async () => []) })} />)
    expect(
      await screen.findByText(/Nenhuma palavra no banco ainda/)
    ).toBeInTheDocument()
  })

  it('renders the words it was given without calling the API', () => {
    const ports = harness()
    render(<WordBankPanel ports={ports} initialWords={[SHIP]} />)
    expect(screen.getByText('ship')).toBeInTheDocument()
    expect(ports.list).not.toHaveBeenCalled()
  })
})
