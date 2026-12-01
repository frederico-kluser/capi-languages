import { describe, expect, it, vi } from 'vitest'
import {
  createVoiceSession,
  endVoiceSession,
  EXT_SESSIONS_PATH,
  lazyLiveKitRoomFactory,
  mapSessionToken,
  VoiceSessionError,
  type WireVoiceSession,
} from '@/features/session/livekit'

const WIRE: WireVoiceSession = {
  session_id: '11111111-2222-3333-4444-555555555555',
  kind: 'roleplay',
  engine: 'cascade',
  persona: 'sceptical_director',
  scenario: 'prag_refuse_01',
  room: 'ep-11111111-2222-3333-4444-555555555555',
  identity: 'user-7',
  livekit_url: 'wss://ep-test.livekit.cloud',
  token: 'header.claims.signature',
  expires_at: '2026-12-01T19:00:00Z',
  dispatched: true,
  dispatch_id: 'AD_1',
  dispatch_note: null,
}

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
}

describe('mapSessionToken', () => {
  it('maps the snake_case backend contract to the client shape', () => {
    const token = mapSessionToken(WIRE)

    expect(token.sessionId).toBe(WIRE.session_id)
    expect(token.livekitUrl).toBe('wss://ep-test.livekit.cloud')
    expect(token.token).toBe('header.claims.signature')
    expect(token.expiresAt).toBe('2026-12-01T19:00:00Z')
    expect(token.dispatched).toBe(true)
    expect(token.dispatchId).toBe('AD_1')
    expect(token.dispatchNote).toBeNull()
  })
})

describe('createVoiceSession', () => {
  it('posts the selection and returns the room token', async () => {
    const fetcher = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValue(jsonResponse(WIRE))

    const token = await createVoiceSession(
      {
        kind: 'roleplay',
        engine: 'cascade',
        persona: 'sceptical_director',
        scenario: 'prag_refuse_01',
      },
      fetcher as unknown as typeof fetch
    )

    expect(token.sessionId).toBe(WIRE.session_id)
    expect(fetcher).toHaveBeenCalledTimes(1)
    const [url, init] = fetcher.mock.calls[0]
    expect(url).toBe(EXT_SESSIONS_PATH)
    expect(init?.method).toBe('POST')
    expect(init?.credentials).toBe('include')
    expect(JSON.parse(String(init?.body))).toEqual({
      kind: 'roleplay',
      engine: 'cascade',
      persona: 'sceptical_director',
      scenario: 'prag_refuse_01',
    })
  })

  it('sends the cascade defaults when the caller passes nothing', async () => {
    const fetcher = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValue(jsonResponse(WIRE))

    await createVoiceSession({}, fetcher as unknown as typeof fetch)

    const body = JSON.parse(String(fetcher.mock.calls[0][1]?.body))
    expect(body).toEqual({
      kind: 'conversation',
      engine: 'cascade',
      persona: null,
      scenario: null,
    })
  })

  it('surfaces the backend detail when LiveKit is not configured', async () => {
    const fetcher = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValue(jsonResponse({ detail: 'LiveKit is not configured' }, { status: 503 }))

    await expect(
      createVoiceSession({}, fetcher as unknown as typeof fetch)
    ).rejects.toMatchObject({
      name: 'VoiceSessionError',
      status: 503,
      message: 'LiveKit is not configured',
    })
  })
})

describe('endVoiceSession', () => {
  it('posts to the session end route and maps the answer', async () => {
    const fetcher = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValue(
        jsonResponse({ ended_at: '2026-12-01T18:30:00Z', already_ended: false, turns: 4 })
      )

    const ended = await endVoiceSession('abc', fetcher as unknown as typeof fetch)

    expect(fetcher.mock.calls[0][0]).toBe(`${EXT_SESSIONS_PATH}/abc/end`)
    expect(ended).toEqual({
      endedAt: '2026-12-01T18:30:00Z',
      alreadyEnded: false,
      turns: 4,
    })
  })

  it('throws a typed error when the session is unknown', async () => {
    const fetcher = vi
      .fn<(url: string, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValue(jsonResponse({ detail: 'unknown voice session' }, { status: 404 }))

    await expect(
      endVoiceSession('abc', fetcher as unknown as typeof fetch)
    ).rejects.toBeInstanceOf(VoiceSessionError)
  })
})

describe('lazyLiveKitRoomFactory', () => {
  it('fails with a typed error while livekit-client is not a dependency', async () => {
    // The package is intentionally not installed yet (T3.3 does not add it): the
    // factory must degrade with an actionable message instead of a crash.
    await expect(lazyLiveKitRoomFactory()).rejects.toMatchObject({
      name: 'VoiceSessionError',
      message: expect.stringContaining('livekit-client') as unknown as string,
    })
  })
})
