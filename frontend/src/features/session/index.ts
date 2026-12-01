/**
 * Session feature (ROADMAP T3.3): the A/B engine selector, persona/scenario
 * choices and the LiveKit client of the voice conversation.
 */

export { SessionPanel, default as SessionPanelDefault } from './SessionPanel'
export type { SessionPanelProps } from './SessionPanel'
export {
  createVoiceSession,
  endVoiceSession,
  lazyLiveKitRoomFactory,
  mapSessionToken,
  VoiceSessionError,
  EXT_SESSIONS_PATH,
} from './livekit'
export type {
  Fetcher,
  RoomFactory,
  RoomLike,
  SessionKind,
  SessionRequest,
  VoiceEngine,
  VoiceSessionToken,
} from './livekit'
export { useLiveKitSession } from './useLiveKitSession'
export type {
  AgentAudioState,
  VoiceSessionController,
  VoiceSessionPorts,
  VoiceSessionState,
  VoiceSessionStatus,
} from './useLiveKitSession'
export {
  DEFAULT_CONTENT_BASE,
  loadSessionContent,
  parsePersonas,
  parseScenarios,
} from './content'
export type { PersonaOption, ScenarioOption, SessionContent } from './content'
