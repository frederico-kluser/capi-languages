import { apiFetch } from '@/lib/api'

/**
 * LiveKit client of the voice session (ROADMAP T3.3, §3.4 step 1).
 *
 * Two responsibilities, both framework-free so they can be unit-tested without a
 * real room:
 *
 * - talk to the backend: `POST /api/ext/sessions` returns the room token,
 *   `POST /api/ext/sessions/{id}/end` closes it (§3.7);
 * - talk to LiveKit through the small `RoomLike` surface the hook needs. The
 *   `livekit-client` package is **not** a dependency of this repository yet, so
 *   it is loaded lazily by `lazyLiveKitRoomFactory`; a missing package produces
 *   a typed error instead of breaking the page.
 *
 * Tokens are minted by the backend and never persisted: they travel from the
 * response straight into `room.connect` (§3.1, rule 6).
 */

export const EXT_SESSIONS_PATH = '/api/ext/sessions'

export type VoiceEngine = 'cascade' | 'realtime'
export type SessionKind = 'conversation' | 'roleplay' | 'four_three_two'

export interface SessionRequest {
  kind?: SessionKind
  engine?: VoiceEngine
  persona?: string | null
  scenario?: string | null
}

export interface VoiceSessionToken {
  sessionId: string
  kind: SessionKind
  engine: VoiceEngine
  persona: string | null
  scenario: string | null
  room: string
  identity: string
  livekitUrl: string
  token: string
  expiresAt: string
  dispatched: boolean
  dispatchId: string | null
  dispatchNote: string | null
}

export interface SessionEnded {
  endedAt: string
  alreadyEnded: boolean
  turns: number
}

/** Minimal `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>

/** The exact snake_case body FastAPI answers (see `backend/app/ext/api/sessions.py`). */
export interface WireVoiceSession {
  session_id: string
  kind: SessionKind
  engine: VoiceEngine
  persona: string | null
  scenario: string | null
  room: string
  identity: string
  livekit_url: string
  token: string
  expires_at: string
  dispatched: boolean
  dispatch_id: string | null
  dispatch_note: string | null
}

export class VoiceSessionError extends Error {
  readonly status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'VoiceSessionError'
    this.status = status
  }
}

async function readError(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown }
    if (typeof payload.detail === 'string' && payload.detail) return payload.detail
  } catch {
    // Body is not JSON: fall through to the status text.
  }
  return response.statusText || `HTTP ${response.status}`
}

export function mapSessionToken(wire: WireVoiceSession): VoiceSessionToken {
  return {
    sessionId: wire.session_id,
    kind: wire.kind,
    engine: wire.engine,
    persona: wire.persona ?? null,
    scenario: wire.scenario ?? null,
    room: wire.room,
    identity: wire.identity,
    livekitUrl: wire.livekit_url,
    token: wire.token,
    expiresAt: wire.expires_at,
    dispatched: wire.dispatched,
    dispatchId: wire.dispatch_id ?? null,
    dispatchNote: wire.dispatch_note ?? null,
  }
}

/** Create the session and get the room token (§3.4 step 1). */
export async function createVoiceSession(
  request: SessionRequest = {},
  fetcher: Fetcher = apiFetch
): Promise<VoiceSessionToken> {
  const response = await fetcher(EXT_SESSIONS_PATH, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({
      kind: request.kind ?? 'conversation',
      engine: request.engine ?? 'cascade',
      persona: request.persona ?? null,
      scenario: request.scenario ?? null,
    }),
  })
  if (!response.ok) {
    throw new VoiceSessionError(await readError(response), response.status)
  }
  return mapSessionToken((await response.json()) as WireVoiceSession)
}

/** End the session so the backend emits `session.ended` (§3.4 step 7). */
export async function endVoiceSession(
  sessionId: string,
  fetcher: Fetcher = apiFetch
): Promise<SessionEnded> {
  const response = await fetcher(`${EXT_SESSIONS_PATH}/${sessionId}/end`, {
    method: 'POST',
    credentials: 'include',
  })
  if (!response.ok) {
    throw new VoiceSessionError(await readError(response), response.status)
  }
  const payload = (await response.json()) as {
    ended_at: string
    already_ended: boolean
    turns: number
  }
  return {
    endedAt: payload.ended_at,
    alreadyEnded: payload.already_ended,
    turns: payload.turns,
  }
}

/**
 * The slice of `livekit-client`'s `Room` this feature uses.
 *
 * Structural on purpose: the hook, the panel and every test can inject a fake
 * room, and the real SDK only has to satisfy these five members.
 */
export interface RoomLike {
  connect(url: string, token: string): Promise<void>
  disconnect(): Promise<void>
  setMicrophoneEnabled(enabled: boolean): Promise<void>
  on(event: string, handler: (...args: unknown[]) => void): RoomLike
}

export type RoomFactory = () => Promise<RoomLike>

/** Only the `Room` constructor is needed; everything else stays in the SDK. */
interface LiveKitModule {
  Room: new () => RoomLike
}

const LIVEKIT_MODULE = 'livekit-client'

/**
 * Load `livekit-client` on demand.
 *
 * The specifier is kept in a variable because the package is not installed in
 * this repository yet (adding it is a dependency decision outside T3.3): a
 * literal `import('livekit-client')` would break `tsc` and the bundler today. A
 * missing package surfaces as a `VoiceSessionError`.
 */
export const lazyLiveKitRoomFactory: RoomFactory = async () => {
  let liveKit: LiveKitModule
  try {
    const specifier: string = LIVEKIT_MODULE
    liveKit = (await import(specifier)) as LiveKitModule
  } catch {
    throw new VoiceSessionError(
      'livekit-client is not installed: add it to frontend/package.json to open a real room'
    )
  }
  return new liveKit.Room()
}
