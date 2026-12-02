import { describe, expect, it } from 'vitest'
import {
  FLUENCY_ROUND_TOPIC,
  closeFluencySession,
  createFluencySession,
  decodeFlowMessage,
} from '@/features/fluency-432/api'
import { jsonResponse } from '../session-report/fixtures'

/**
 * Typed client of the 4/3/2 (ROADMAP §3.7, §7 T5.3).
 *
 * The two existing ext routes are used as they are: the session is created with
 * `kind: "four_three_two"` (already accepted by the schema) and ended through the
 * same endpoint that publishes `session.ended` with the type. The room data
 * messages are decoded defensively: another feature's payload on `ep.432` must
 * never break the screen.
 */

const SESSION_WIRE = {
  session_id: 's-1',
  kind: 'four_three_two',
  engine: 'cascade',
  persona: null,
  scenario: null,
  room: 'ep-s-1',
  identity: 'user-7',
  livekit_url: 'wss://livekit.invalid',
  token: 'token',
  expires_at: '2026-12-01T21:00:00Z',
  dispatched: true,
  dispatch_id: 'dispatch-1',
  dispatch_note: null,
}

function encode(value: unknown): Uint8Array {
  return new TextEncoder().encode(JSON.stringify(value))
}

describe('createFluencySession', () => {
  it('creates a four_three_two room through the existing sessions route', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const fetcher = async (url: string, init?: RequestInit) => {
      calls.push({ url, init })
      return jsonResponse(SESSION_WIRE, 201)
    }

    const session = await createFluencySession('cascade', fetcher)

    expect(calls[0].url).toBe('/api/ext/sessions')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      kind: 'four_three_two',
      engine: 'cascade',
      persona: null,
      scenario: null,
    })
    expect(session.sessionId).toBe('s-1')
    expect(session.room).toBe('ep-s-1')
    expect(session.token).toBe('token')
    expect(session.dispatched).toBe(true)
  })

  it('asks for the realtime engine when Mode B is selected', async () => {
    const calls: string[] = []
    const fetcher = async (url: string, init?: RequestInit) => {
      calls.push(String(init?.body))
      return jsonResponse({ ...SESSION_WIRE, engine: 'realtime' }, 201)
    }

    const session = await createFluencySession('realtime', fetcher)
    expect(JSON.parse(calls[0]).engine).toBe('realtime')
    expect(session.engine).toBe('realtime')
  })
})

describe('closeFluencySession', () => {
  it('ends the session through the existing end route', async () => {
    const calls: string[] = []
    const fetcher = async (url: string) => {
      calls.push(url)
      return jsonResponse({
        session_id: 's-1',
        ended_at: '2026-12-01T20:30:00Z',
        already_ended: false,
        turns: 3,
      })
    }

    await closeFluencySession('s-1', fetcher)
    expect(calls).toEqual(['/api/ext/sessions/s-1/end'])
  })
})

describe('decodeFlowMessage', () => {
  it('decodes the protocol payload of the ep.432 topic', () => {
    const message = decodeFlowMessage(
      FLUENCY_ROUND_TOPIC,
      encode({ kind: 'four_three_two', event: 'round', round: 2, metrics: { wpm: 120 } })
    )
    expect(message?.event).toBe('round')
    expect(message?.round).toBe(2)
  })

  it('ignores another topic, another feature and invalid JSON', () => {
    expect(decodeFlowMessage('ep.tail', encode({ event: 'round' }))).toBeNull()
    expect(decodeFlowMessage(FLUENCY_ROUND_TOPIC, encode({ kind: 'word_game' }))).toBeNull()
    expect(decodeFlowMessage(FLUENCY_ROUND_TOPIC, encode([1, 2, 3]))).toBeNull()
    expect(decodeFlowMessage(FLUENCY_ROUND_TOPIC, new TextEncoder().encode('not json'))).toBeNull()
  })
})
