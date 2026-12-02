import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { DrillsMenuScreen } from '@/features/drills'
import { menuFixture } from './fixtures'

/** Menu screen of the Drills feature (ROADMAP §7 T6.4). */

describe('DrillsMenuScreen', () => {
  it('shows the canonical protocol facts of both exercises', () => {
    render(<DrillsMenuScreen initialMenu={menuFixture()} />)

    expect(screen.getByRole('heading', { name: 'Drills' })).toBeInTheDocument()
    expect(screen.getByText('60–90 s')).toBeInTheDocument()
    expect(screen.getByText('5–8 por trecho')).toBeInTheDocument()
    expect(screen.getByText('10–15 min')).toBeInTheDocument()
    expect(screen.getByText('gravada')).toBeInTheDocument()
    expect(screen.getByText('≥ 4')).toBeInTheDocument()
    expect(screen.getByText('42')).toBeInTheDocument()
    expect(screen.getByText('/i–ɪ/')).toBeInTheDocument()
    expect(screen.getByText(/indicativa e não altera o agendamento/)).toBeInTheDocument()
  })

  it('reports the offline CAPT state exactly as the backend does', () => {
    render(<DrillsMenuScreen initialMenu={menuFixture()} />)
    expect(screen.getByTestId('capt-local-note')).toHaveTextContent(
      'CAPT local desligado no perfil ativo'
    )
    expect(screen.getByTestId('scoreboard-note')).toHaveTextContent(
      'não entra no placar global de erros'
    )
  })

  it('navigates to the two exercises', () => {
    const shadowing = vi.fn()
    const pairs = vi.fn()
    render(
      <DrillsMenuScreen
        initialMenu={menuFixture()}
        onSelectShadowing={shadowing}
        onSelectMinimalPairs={pairs}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: 'Abrir shadowing' }))
    fireEvent.click(screen.getByRole('button', { name: 'Abrir pares mínimos' }))
    expect(shadowing).toHaveBeenCalledTimes(1)
    expect(pairs).toHaveBeenCalledTimes(1)
  })

  it('loads the menu from the typed client when nothing is injected', async () => {
    const menu = vi.fn(async () => menuFixture())
    render(<DrillsMenuScreen ports={{ menu }} />)
    expect(await screen.findByText('/i–ɪ/')).toBeInTheDocument()
    expect(menu).toHaveBeenCalledTimes(1)
  })

  it('shows a factual error when the menu cannot be loaded', async () => {
    const menu = vi.fn(async () => {
      throw new Error('sem sessão')
    })
    render(<DrillsMenuScreen ports={{ menu }} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Não foi possível carregar os drills: sem sessão'
    )
  })
})
