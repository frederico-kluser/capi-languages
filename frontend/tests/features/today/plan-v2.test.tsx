import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import TodayScreen from '@/features/today/TodayScreen'
import { loadToday, TodayError } from '@/features/today/api'
import {
  mapAdherence,
  mapDailyPlan,
  planActivityIds,
  type WirePlanToday,
} from '@/features/today/contract'
import type { TodayPorts } from '@/features/today/useToday'
import { jsonResponse } from '../session-report/fixtures'

/**
 * "Hoje" v2 (ROADMAP §7 T7.1): the planned day and the weekly adherence.
 *
 * The screen is driven through the real `loadToday` mapper with a fake `fetch`, so
 * these tests also pin the wire contract of `GET /api/ext/plan/today`. The v1
 * behaviour is re-checked here: a payload without `plan`/`adherence` renders
 * exactly the T4.4 blocks.
 */

const PLAN_PATH = '/api/ext/plan/today'
const REVIEWS_PATH = '/api/ext/reviews/due'

const MINING = 'a1'
const SHADOWING = 'a2'
const WORD_GAME = 'a3'
const FOUR_THREE_TWO = 'a4'
const ROLEPLAY = 'a5'
const EXTRA = 'a6'

const REVIEWS_WIRE = {
  count: 2,
  due_total: 2,
  new_remaining: 4,
  items: [
    { card_id: 'c1', kind: 'review', prompt_cue: 'Recuse o prazo da sexta.' },
    { card_id: 'c2', kind: 'review', prompt_cue: 'Explique por que o prazo muda.' },
  ],
}

const STRANDS_WEEK = {
  input: { minutes: 105, target_minutes: 105 },
  study: { minutes: 105, target_minutes: 105 },
  fluency: { minutes: 105, target_minutes: 105 },
  output: { minutes: 105, target_minutes: 105 },
}

function planWire(overrides: Partial<WirePlanToday> = {}): WirePlanToday {
  return {
    day: '2026-12-02',
    minutes: 420,
    total_minutes: 420,
    plan_minutes: 60,
    tolerance_pp: 5,
    strands: STRANDS_WEEK,
    streak: { current_days: 4, best_days: 9 },
    activities: [
      activity(MINING, 'mining', 'input', 'Mineração de 5–8 frases quase entendidas'),
      activity(SHADOWING, 'shadowing', 'study', 'Shadowing 60–90 s: colapso de vogais'),
      activity(WORD_GAME, 'word_game', 'study', 'Minigame de palavras: 3 vencidas'),
      activity(FOUR_THREE_TWO, 'four_three_two', 'fluency', '4/3/2: revisão de incidente'),
      activity(ROLEPLAY, 'pragmatics_roleplay', 'output', 'Role-play adversarial: recusar'),
    ],
    plan: {
      day: '2026-12-02',
      minutes: 60,
      total_minutes: 60,
      generated_at: '2026-12-02T09:00:00Z',
      source: 'llm',
      model: 'fake/voice_fast',
      tolerance_pp: 5,
      budget: {
        input: { minutes: 15, share: 0.25, target_minutes: 15 },
        study: { minutes: 15, share: 0.25, target_minutes: 15 },
        fluency: { minutes: 15, share: 0.25, target_minutes: 15 },
        output: { minutes: 15, share: 0.25, target_minutes: 15 },
      },
      items: [
        planItem(MINING, 'input-mining', 'mining', 'input', {
          title: 'Mineração de 5–8 frases quase entendidas: incidente',
          why_pt: '3 cards vencidos entram na fila de revisão falada deste bloco.',
          source: { kind: 'fsrs_due', ref: 'GET /api/ext/reviews/due', label_pt: '3 cards vencidos' },
          error_node_id: null,
        }),
        planItem(SHADOWING, 'study-shadowing', 'shadowing', 'study', {
          title: 'Shadowing 60–90 s: colapso de vogais',
          why_pt: 'Seu nó mais fraco é colapso de vogais (domínio de 18%, 4 recorrências).',
          source: { kind: 'error_node', ref: 'node-1', label_pt: 'colapso de vogais · ship_sheep' },
          error_node_id: 'node-1',
        }),
        planItem(WORD_GAME, 'study-word-game', 'word_game', 'study', {
          title: 'Minigame de palavras: 3 vencidas · 2 novas',
          why_pt: 'Há 3 palavras vencidas e 2 novas no banco; 5 min de escuta→tradução.',
          source: { kind: 'word_game', ref: null, label_pt: '3 vencidas · 2 novas' },
        }),
        planItem(FOUR_THREE_TWO, 'fluency-432', 'four_three_two', 'fluency', {
          title: '4/3/2: revisão de incidente',
          why_pt: 'Sua fala recente ficou em 92 wpm com 4,5 muletas/100 palavras.',
          source: { kind: 'protocol', ref: 'content/protocols/daily_plan.yaml#fluency', label_pt: 'protocolo diário · revisão de incidente' },
        }),
        planItem(ROLEPLAY, 'output-friction', 'pragmatics_roleplay', 'output', {
          title: 'Role-play adversarial: cliente quer a entrega na sexta',
          why_pt: 'Produção com fricção: Recusar prazo. A persona busy client empurra de volta.',
          source: { kind: 'protocol', ref: 'content/scenarios/pragmatics.yaml#prag_refuse_01', label_pt: 'cenário · Recusar prazo' },
        }),
      ],
      inputs: { due_cards: 3, new_cards: 1, due_words: 3, new_words: 2, human_day: false },
    },
    adherence: {
      week_start: '2026-11-30',
      week_end: '2026-12-06',
      total_minutes: 90,
      target_minutes: 420,
      expected_minutes: 180,
      planned_minutes: 60,
      tolerance_pp: 5,
      days_elapsed: 3,
      on_target: false,
      adherence_pct: 50,
      by_strand: {
        input: { minutes: 45, actual_pct: 50, target_pct: 25, target_minutes: 105, on_target: false },
        study: { minutes: 30, actual_pct: 33.3, target_pct: 25, target_minutes: 105, on_target: true },
        fluency: { minutes: 15, actual_pct: 16.7, target_pct: 25, target_minutes: 105, on_target: true },
        output: { minutes: 0, actual_pct: 0, target_pct: 25, target_minutes: 105, on_target: false },
      },
    },
    ...overrides,
  }
}

function activity(id: string, type: string, strand: string, title: string) {
  return {
    id,
    activity_id: id,
    type,
    strand,
    title,
    why_pt: `${title} está no plano.`,
    estimated_minutes: 15,
    status: 'scheduled',
  }
}

function planItem(
  activityId: string,
  slotId: string,
  type: string,
  strand: string,
  overrides: Record<string, unknown> = {}
) {
  return {
    id: slotId,
    slot_id: slotId,
    activity_id: activityId,
    type,
    activity: type,
    strand,
    key: `${type}:${slotId}`,
    title: 'atividade',
    why_pt: 'porque está no plano',
    minutes: 15,
    estimated_minutes: 15,
    mode: 'in_app',
    topic: null,
    error_node_id: null,
    source: { kind: 'protocol', ref: null, label_pt: 'protocolo diário' },
    status: 'scheduled',
    ...overrides,
  }
}

type Routes = Record<string, { status?: number; body?: unknown }>

function fetcherFrom(routes: Routes) {
  const calls: string[] = []
  const fetcher = async (url: string, init?: RequestInit): Promise<Response> => {
    calls.push(`${init?.method ?? 'GET'} ${url}`)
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

describe('mapDailyPlan and mapAdherence', () => {
  it('groups the items into the four strands and keeps their explanation', () => {
    const plan = mapDailyPlan(planWire().plan)

    expect(plan).not.toBeNull()
    expect(plan?.minutes).toBe(60)
    expect(plan?.source).toBe('llm')
    expect(plan?.blocks.map((block) => block.strand)).toEqual([
      'input',
      'study',
      'fluency',
      'output',
    ])
    expect(plan?.blocks[1].items).toHaveLength(2)
    expect(plan?.blocks[1].minutes).toBe(30)
    expect(plan?.items[1].whyPt).toContain('colapso de vogais')
    expect(plan?.items[1].source.kind).toBe('error_node')
    expect(plan?.items[1].source.kind).not.toBe('')
    expect(plan?.inputs).toEqual({
      dueCards: 3,
      newCards: 1,
      dueWords: 3,
      newWords: 2,
      humanDay: false,
    })
    expect(plan && [...planActivityIds(plan)]).toEqual([
      MINING,
      SHADOWING,
      WORD_GAME,
      FOUR_THREE_TWO,
      ROLEPLAY,
    ])
  })

  it('returns null for an absent plan and maps the weekly metric', () => {
    expect(mapDailyPlan(null)).toBeNull()
    expect(mapAdherence(null)).toBeNull()

    const week = mapAdherence(planWire().adherence)
    expect(week?.adherencePct).toBe(50)
    expect(week?.onTarget).toBe(false)
    expect(week?.daysElapsed).toBe(3)
    expect(week?.rows.map((row) => row.strand)).toEqual([
      'input',
      'study',
      'fluency',
      'output',
    ])
    expect(week?.rows[0].onTarget).toBe(false)
    expect(week?.rows[1].onTarget).toBe(true)
  })
})

describe('TodayScreen v2', () => {
  it('renders the planned day in Four Strands order with the why and the source', async () => {
    const ports = portsFor({
      [REVIEWS_PATH]: { body: REVIEWS_WIRE },
      [PLAN_PATH]: { body: planWire() },
    })
    render(<TodayScreen ports={ports} />)

    const plan = await screen.findByRole('region', { name: 'Plano do dia' })
    expect(within(plan).getByText('60 min')).toBeInTheDocument()
    expect(within(plan).getByText('escolhido pela A.5')).toBeInTheDocument()
    expect(
      within(plan).getByText('3 cards vencidos · 3 palavras vencidas · 2 palavras novas')
    ).toBeInTheDocument()

    for (const label of ['Entrada', 'Estudo', 'Fluência', 'Produção']) {
      expect(within(plan).getByText(label)).toBeInTheDocument()
    }
    expect(
      within(plan).getByText(
        'Seu nó mais fraco é colapso de vogais (domínio de 18%, 4 recorrências).'
      )
    ).toBeInTheDocument()
    expect(
      within(plan).getByText('origem: colapso de vogais · ship_sheep · node-1', {
        exact: false,
      })
    ).toBeInTheDocument()
    expect(within(plan).getByText('30 min')).toBeInTheDocument()
  })

  it('shows a human-friction item as offline practice', async () => {
    const wire = planWire()
    wire.plan = {
      ...wire.plan!,
      inputs: { ...wire.plan!.inputs, human_day: true },
      items: [
        planItem(ROLEPLAY, 'output-friction', 'pragmatics_roleplay', 'output', {
          title: 'Fricção humana: Episoden — 2–3 chamadas de 7 min',
          why_pt: 'Hoje é dia de fricção humana: Episoden com pessoa real.',
          mode: 'human',
          source: { kind: 'human_calendar', ref: 'weekly_pattern', label_pt: 'calendário de fricção humana (§8)' },
        }),
      ],
    }
    render(
      <TodayScreen
        ports={portsFor({
          [REVIEWS_PATH]: { body: REVIEWS_WIRE },
          [PLAN_PATH]: { body: wire },
        })}
      />
    )

    const plan = await screen.findByRole('region', { name: 'Plano do dia' })
    expect(within(plan).getByText('dia de fricção humana')).toBeInTheDocument()
    expect(within(plan).getByText('fricção humana')).toBeInTheDocument()
    expect(
      within(plan).getByText('Fricção humana: Episoden — 2–3 chamadas de 7 min')
    ).toBeInTheDocument()
  })

  it('renders the weekly adherence and flags the strand outside the tolerance', async () => {
    render(
      <TodayScreen
        ports={portsFor({
          [REVIEWS_PATH]: { body: REVIEWS_WIRE },
          [PLAN_PATH]: { body: planWire() },
        })}
      />
    )

    const week = await screen.findByRole('region', { name: 'Aderência da semana' })
    expect(within(week).getByText('50% do ritmo')).toBeInTheDocument()
    expect(within(week).getByText('distribuição fora da meta')).toBeInTheDocument()
    expect(within(week).getByText('90')).toBeInTheDocument()
    expect(within(week).getByText('45/105 min')).toBeInTheDocument()
    expect(within(week).getAllByText('fora da meta')).toHaveLength(2)
    expect(within(week).getByText('tolerância ±5 pp')).toBeInTheDocument()
  })

  it('keeps the v1 blocks when the backend sends no plan', async () => {
    const wire: WirePlanToday = {
      day: '2026-12-02',
      minutes: 420,
      tolerance_pp: 5,
      strands: STRANDS_WEEK,
      streak: { current_days: 4, best_days: 9 },
      activities: [
        {
          id: EXTRA,
          type: 'self_repair_drill',
          strand: 'study',
          title: 'Autorreparo do expletivo it',
          why_pt: 'O erro de sujeito expletivo apareceu duas vezes ontem.',
          estimated_minutes: 5,
          status: 'pending',
        },
      ],
    }
    render(
      <TodayScreen
        ports={portsFor({
          [REVIEWS_PATH]: { body: REVIEWS_WIRE },
          [PLAN_PATH]: { body: wire },
        })}
      />
    )

    expect(await screen.findByText('dias seguidos')).toBeInTheDocument()
    expect(screen.getByText('Autorreparo do expletivo it')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Plano do dia' })).toBeNull()
    expect(screen.queryByRole('region', { name: 'Aderência da semana' })).toBeNull()
  })

  it('does not list a plan activity twice in the pending list', async () => {
    const wire = planWire()
    wire.activities = [
      ...(wire.activities ?? []),
      {
        id: EXTRA,
        type: 'self_repair_drill',
        strand: 'study',
        title: 'Autorreparo do expletivo it',
        why_pt: 'O erro de sujeito expletivo apareceu duas vezes ontem.',
        estimated_minutes: 5,
        status: 'pending',
      },
    ]
    render(
      <TodayScreen
        ports={portsFor({
          [REVIEWS_PATH]: { body: REVIEWS_WIRE },
          [PLAN_PATH]: { body: wire },
        })}
      />
    )

    expect(await screen.findByText('Autorreparo do expletivo it')).toBeInTheDocument()
    // The five activities of the plan are rendered once, inside the plan block.
    expect(
      screen.getAllByText('Role-play adversarial: cliente quer a entrega na sexta')
    ).toHaveLength(1)
  })

  it('completes an activity and reloads the day', async () => {
    let completed = false
    const calls: string[] = []
    const ports: TodayPorts = {
      load: async () => {
        const wire = planWire()
        if (completed && wire.plan) {
          wire.plan.items = (wire.plan.items ?? []).map((item) =>
            item.activity_id === MINING
              ? { ...item, status: 'done' }
              : item
          )
        }
        return loadToday(async (url, init) => {
          calls.push(`${init?.method ?? 'GET'} ${url}`)
          return jsonResponse(url === PLAN_PATH ? wire : REVIEWS_WIRE)
        })
      },
      complete: async (activityId) => {
        completed = true
        calls.push(`COMPLETE ${activityId}`)
      },
    }
    render(<TodayScreen ports={ports} />)

    const plan = await screen.findByRole('region', { name: 'Plano do dia' })
    const buttons = within(plan).getAllByRole('button', { name: 'Concluir' })
    expect(buttons).toHaveLength(5)
    fireEvent.click(buttons[0])

    await waitFor(() => expect(calls).toContain(`COMPLETE ${MINING}`))
    await waitFor(() => expect(within(plan).getByText('feito')).toBeInTheDocument())
    expect(within(plan).getAllByRole('button', { name: 'Concluir' })).toHaveLength(4)
  })

  it('reports a failed completion instead of pretending the item is done', async () => {
    const ports: TodayPorts = {
      load: () =>
        loadToday(async (url) =>
          jsonResponse(url === PLAN_PATH ? planWire() : REVIEWS_WIRE)
        ),
      complete: async () => {
        throw new TodayError('atividade não encontrada', 404)
      },
    }
    render(<TodayScreen ports={ports} />)

    const plan = await screen.findByRole('region', { name: 'Plano do dia' })
    fireEvent.click(within(plan).getAllByRole('button', { name: 'Concluir' })[0])

    expect(await screen.findByRole('alert')).toHaveTextContent('atividade não encontrada')
    expect(screen.getByRole('button', { name: 'Tentar de novo' })).toBeInTheDocument()
  })

  it('tolerates a plan only (no week metric) without breaking the bar', async () => {
    const wire = planWire()
    delete wire.adherence
    render(
      <TodayScreen
        ports={portsFor({
          [REVIEWS_PATH]: { body: REVIEWS_WIRE },
          [PLAN_PATH]: { body: wire },
        })}
      />
    )

    expect(await screen.findByRole('region', { name: 'Plano do dia' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Aderência da semana' })).toBeNull()
    expect(screen.getByRole('img', { name: /Distribuição da semana/ })).toBeInTheDocument()
  })
})
