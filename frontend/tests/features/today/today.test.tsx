import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import TodayScreen from '@/features/today/TodayScreen'
import { loadToday, TodayError } from '@/features/today/api'
import type { TodayPorts } from '@/features/today/useToday'
import type { WirePlanToday } from '@/features/today/contract'
import {
  PLAN_PATH,
  PLAN_TODAY_WIRE,
  REVIEWS_DUE_WIRE,
  REVIEWS_PATH,
  jsonResponse,
} from '../session-report/fixtures'

/**
 * Component tests of "Hoje" v1 (ROADMAP §4.4, §7 T4.4).
 *
 * The screen is driven through the real `loadToday` mapper with a fake `fetch`, so
 * the tests cover the wire contract too: a missing route degrades one block, a 5xx
 * is an error, and the Four Strands bar is computed from the payload (never from a
 * constant in the component).
 */

type Routes = Record<string, { status?: number; body?: unknown }>

function fetcherFrom(routes: Routes) {
  const calls: string[] = []
  const fetcher = async (url: string): Promise<Response> => {
    calls.push(url)
    const route = routes[url]
    if (!route) return jsonResponse({ detail: 'not found' }, 404)
    return jsonResponse(route.body ?? {}, route.status ?? 200)
  }
  return { fetcher, calls }
}

function portsFor(routes: Routes): TodayPorts & { calls: string[] } {
  const { fetcher, calls } = fetcherFrom(routes)
  return { load: () => loadToday(fetcher), calls }
}

describe('TodayScreen', () => {
  it('shows the loading state while the day is being fetched', () => {
    const { container } = render(
      <TodayScreen ports={{ load: () => new Promise(() => {}) }} />
    )

    expect(screen.getByText('Carregando o dia…')).toBeInTheDocument()
    expect(container.querySelector('[aria-busy="true"]')).not.toBeNull()
  })

  it('renders the backend error and retries', async () => {
    let failing = true
    const fetcher = async (url: string): Promise<Response> => {
      if (failing) return jsonResponse({ detail: 'fila indisponível agora' }, 500)
      return url === REVIEWS_PATH
        ? jsonResponse(REVIEWS_DUE_WIRE)
        : jsonResponse(PLAN_TODAY_WIRE)
    }
    render(<TodayScreen ports={{ load: () => loadToday(fetcher) }} />)

    expect(await screen.findByRole('alert')).toHaveTextContent('fila indisponível agora')

    failing = false
    fireEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))

    expect(await screen.findByText('2')).toBeInTheDocument()
    expect(screen.getByText('cards vencidos')).toBeInTheDocument()
  })

  it('explains an empty day instead of inventing numbers when both routes are absent', async () => {
    const ports = portsFor({})
    render(<TodayScreen ports={ports} />)

    expect(await screen.findByText('Sem dados para hoje.')).toBeInTheDocument()
    expect(
      screen.getByText('Fila de revisão: ainda não disponível neste ambiente.')
    ).toBeInTheDocument()
    expect(
      screen.getByText('Plano do dia: ainda não disponível neste ambiente.')
    ).toBeInTheDocument()
  })

  it('renders the queue, the streak, the strands bar and the pending activities', async () => {
    const ports = portsFor({
      [REVIEWS_PATH]: { body: REVIEWS_DUE_WIRE },
      [PLAN_PATH]: { body: PLAN_TODAY_WIRE },
    })
    render(<TodayScreen ports={ports} />)

    // Day streak.
    expect(await screen.findByText('6')).toBeInTheDocument()
    expect(screen.getByText('dias seguidos')).toBeInTheDocument()
    expect(screen.getByText('recorde 11')).toBeInTheDocument()

    // Review queue: count, new allowance and the cue-only items (T4.3 agreement).
    expect(screen.getByText('2')).toBeInTheDocument()
    expect(screen.getByText('cards vencidos')).toBeInTheDocument()
    expect(screen.getByText('4 novos liberados hoje')).toBeInTheDocument()
    expect(
      screen.getByText('Recuse o prazo da sexta sem prometer o impossível.')
    ).toBeInTheDocument()
    expect(screen.getByText('Explique por que o prazo precisa mudar.')).toBeInTheDocument()

    // Weekly Four Strands: an equal split is 25/25/25/25 with the payload tolerance.
    expect(
      screen.getByRole('img', {
        name: 'Distribuição da semana: Entrada 25% · Estudo 25% · Fluência 25% · Produção 25%',
      })
    ).toBeInTheDocument()
    expect(screen.getByText('meta 25%/25%/25%/25% · tolerância ±5 pp')).toBeInTheDocument()
    expect(screen.getAllByText('105/105 min')).toHaveLength(4)
    expect(screen.queryAllByText('fora da meta')).toHaveLength(0)

    // Only pending activities are listed, each with its Portuguese "why".
    expect(screen.getByText('Atividades pendentes')).toBeInTheDocument()
    expect(screen.getByText('Autorreparo do expletivo it')).toBeInTheDocument()
    expect(
      screen.getByText('O erro de sujeito expletivo apareceu duas vezes ontem.')
    ).toBeInTheDocument()
    expect(screen.queryByText('Shadowing 60–90 s: reunião de sprint')).toBeNull()
  })

  it('flags the strands that drift from the target beyond the tolerance', async () => {
    const skewed: WirePlanToday = {
      ...PLAN_TODAY_WIRE,
      strands: {
        input: { minutes: 175, target_minutes: 105 },
        study: { minutes: 90, target_minutes: 105 },
        fluency: { minutes: 85, target_minutes: 105 },
        output: { minutes: 70, target_minutes: 105 },
      },
    }
    render(
      <TodayScreen
        ports={portsFor({
          [REVIEWS_PATH]: { body: REVIEWS_DUE_WIRE },
          [PLAN_PATH]: { body: skewed },
        })}
      />
    )

    expect(await screen.findByText('Atividades pendentes')).toBeInTheDocument()
    expect(screen.getAllByText('fora da meta')).toHaveLength(2)
    expect(screen.getByText('175/105 min')).toBeInTheDocument()
  })

  it('keeps the daily bar when the queue route is not mounted yet', async () => {
    render(
      <TodayScreen
        ports={portsFor({
          [PLAN_PATH]: { body: PLAN_TODAY_WIRE },
        })}
      />
    )

    expect(await screen.findByText('dias seguidos')).toBeInTheDocument()
    expect(
      screen.getByText('Fila de revisão: ainda não disponível neste ambiente.')
    ).toBeInTheDocument()
    expect(
      screen.getByRole('img', { name: /Distribuição da semana/ })
    ).toBeInTheDocument()
  })

  it('reloads both routes when the learner asks', async () => {
    const ports = portsFor({
      [REVIEWS_PATH]: { body: REVIEWS_DUE_WIRE },
      [PLAN_PATH]: { body: PLAN_TODAY_WIRE },
    })
    render(<TodayScreen ports={ports} />)

    await waitFor(() => expect(ports.calls).toHaveLength(2))
    fireEvent.click(screen.getByRole('button', { name: 'Recarregar' }))

    await waitFor(() => expect(ports.calls).toHaveLength(4))
  })

  it('does not swallow a failure that is not a missing route', async () => {
    const fetcher = async (url: string): Promise<Response> => {
      if (url === REVIEWS_PATH) throw new TodayError('rede caiu', 0)
      return jsonResponse(PLAN_TODAY_WIRE)
    }
    render(<TodayScreen ports={{ load: () => loadToday(fetcher) }} />)

    expect(await screen.findByRole('alert')).toHaveTextContent('rede caiu')
  })
})
