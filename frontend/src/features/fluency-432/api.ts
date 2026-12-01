/**
 * Typed client of the 4/3/2 session (ROADMAP §3.7, §7 T5.3).
 *
 * Two routes already exist and are used as they are:
 *
 * - `POST /api/ext/sessions` with `kind: "four_three_two"` (the kind is already
 *   allowed by `ep.voice_sessions.kind`, §3.5) — the screen reuses the client of
 *   the voice-session feature instead of duplicating the request;
 * - `POST /api/ext/sessions/{id}/end` — the backend publishes `session.ended` with
 *   the type, which is what makes the T3.5 synthesizer create the follow-up
 *   cards/activities. The flow never creates those rows itself (`activities` are
 *   T3.5/T7.1's).
 *
 * The per-round metrics and the corrections travel on the room data channel
 * (topic `ep.432`), which is a LiveKit transport, not an ext route. `livekit-client`
 * is still not a dependency of this repository (the T3.3 feature loads it lazily
 * for the same reason), so the screen takes that subscription as a **port**: the
 * offline suite injects a fake, and the production implementation is the one
 * documented in `.work/roadmap/T5.3.md`.
 */

import {
  createVoiceSession,
  endVoiceSession,
  type Fetcher,
  type VoiceEngine,
} from '@/features/session/livekit'
import type { WireFlowMessage } from './contract'

/** Data topic of the protocol (`Transport.publish_data` in the voice engine). */
export const FLUENCY_ROUND_TOPIC = 'ep.432'

export interface FluencySession {
  sessionId: string
  room: string
  identity: string
  livekitUrl: string
  token: string
  engine: VoiceEngine
  expiresAt: string
  dispatched: boolean
  dispatchNote: string | null
}

/** Create the room with `kind: four_three_two` (the only request the screen makes). */
export async function createFluencySession(
  engine: VoiceEngine = 'cascade',
  fetcher?: Fetcher
): Promise<FluencySession> {
  const token = await createVoiceSession({ kind: 'four_three_two', engine }, fetcher)
  return {
    sessionId: token.sessionId,
    room: token.room,
    identity: token.identity,
    livekitUrl: token.livekitUrl,
    token: token.token,
    engine: token.engine,
    expiresAt: token.expiresAt,
    dispatched: token.dispatched,
    dispatchNote: token.dispatchNote,
  }
}

/** End the session; the backend then emits `session.ended` (§3.4 step 7). */
export async function closeFluencySession(
  sessionId: string,
  fetcher?: Fetcher
): Promise<void> {
  await endVoiceSession(sessionId, fetcher)
}

/** A message of the room data channel, already decoded as JSON. */
export type FlowMessageListener = (message: WireFlowMessage) => void

/** What the screen needs from the room: a subscription and its unsubscribe. */
export type RoundsSubscription = (sessionId: string, listener: FlowMessageListener) => () => void

/**
 * Decode one LiveKit data payload of the protocol topic.
 *
 * Returns `null` for anything that is not a JSON object of `kind: four_three_two`
 * (another feature's message on the same data channel must never break the screen).
 */
export function decodeFlowMessage(topic: string, payload: Uint8Array): WireFlowMessage | null {
  if (topic !== FLUENCY_ROUND_TOPIC) return null
  try {
    const text = new TextDecoder().decode(payload)
    const value = JSON.parse(text) as unknown
    if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
    const message = value as WireFlowMessage
    if (message.kind && message.kind !== 'four_three_two') return null
    return message
  } catch {
    return null
  }
}
