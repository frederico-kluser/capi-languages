/**
 * Daily audio episode player of "Hoje" (ROADMAP §7 T7.4).
 *
 * Player + MP3 download + the "notas do dia" field. Additive to the v1 screen:
 * its own route, its own block, no change to the plan/queue blocks of T4.4.
 */

export { EpisodePlayer, default as EpisodePlayerDefault } from './EpisodePlayer'
export type { EpisodePorts } from './EpisodePlayer'
export {
  EPISODE_BLOCK,
  EPISODE_DOWNLOAD_PATH,
  EPISODE_GENERATE_PATH,
  EPISODE_NOTES_PATH,
  EPISODE_TODAY_PATH,
  episodeSummary,
  mapEpisodePayload,
  pauseLabel,
} from './contract'
export type {
  EpisodeChunk,
  EpisodeNoteQuote,
  EpisodeSavedNotes,
  EpisodeSegment,
  EpisodeSnapshot,
  WireEpisodePayload,
  WireEpisodeSegment,
} from './contract'
export {
  EpisodeError,
  UNAVAILABLE_REASON,
  generateEpisode,
  loadEpisode,
  saveEpisodeNotes,
} from './api'
export type { Fetcher } from './api'
