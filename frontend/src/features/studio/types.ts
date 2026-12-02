/**
 * Typed contract of the Take Studio (ROADMAP T6.1, §3.7 `/api/ext/takes`).
 *
 * The wire stays snake_case (`backend/app/ext/api/takes.py`); the studio works
 * with camelCase values. The marks of the audited sentence are the ROADMAP bands:
 * `amber` for 70–79 and `red` below 70 — never the donor's 0–39/40–69/≥70 table,
 * which is re-derivable only and was not copied.
 */

/** Registers of a card (§4.1). `target` is the base sentence. */
export type Register = 'target' | 'casual' | 'native' | 'formal'

/** The three registers the selector offers (T6.1 acceptance criterion 2). */
export type StudioRegister = 'casual' | 'native' | 'formal'

/** Underline band of one word of the audited sentence. */
export type WordMark = 'none' | 'amber' | 'red'

export interface AudioVariant {
  speed: number
  url: string
}

export interface GuideVariant {
  register: Register
  text: string
  audio: AudioVariant[]
}

export interface StudioCard {
  cardId: string
  status: string
  promptCue: string
  targetSentence: string
  targetIpa: string | null
  pbTrapTip: string | null
}

export interface WordAudit {
  index: number
  token: string
  word: string | null
  score: number | null
  mark: WordMark
  expectedIpa: string | null
  heardIpa: string | null
  taxonomy: string | null
  rule: string | null
  pbHint: string | null
}

export interface DeviationAudit {
  taxonomy: string
  word: string
  expectedIpa: string
  heardIpa: string
  score: number
  rule: string
  pbHint: string | null
}

export interface OverallAudit {
  accuracyScore: number
  fluencyScore: number | null
  completenessScore: number | null
  prosodyScore: number | null
  pronScore: number | null
}

export interface TakeAudit {
  sentence: string
  words: WordAudit[]
  deviations: DeviationAudit[]
  tips: string[]
  overall: OverallAudit
}

export interface HistoryTake {
  takeId: string
  score: number
  register: Register
  guideSpeed: number
  createdAt: string
  latencyMs: number
  isBest: boolean
}

export interface TakeHistory {
  takes: HistoryTake[]
  count: number
  bestScore: number | null
  bestTakeId: string | null
}

export interface Progression {
  guideSpeeds: number[]
  targetScore: number
  nextSpeed: number
  minReps: number
  maxReps: number
  reps: number
  fatigue: boolean
  suggestOtherPassage: boolean
  canTakeMore: boolean
  targetReached: boolean
}

export interface Take {
  takeId: string
  cardId: string
  attemptId: string
  register: Register
  guideSpeed: number
  score: number
  bestScore: number
  isBest: boolean
  targetReached: boolean
  createdAt: string
  latencyMs: number
  requests: number
  audioUrl: string | null
  audit: TakeAudit
}

export interface TakeEvaluation {
  take: Take
  history: TakeHistory
  progression: Progression
  evidence: Record<string, unknown>
  idempotentReplay: boolean
}

export interface StudioOpen {
  card: StudioCard
  variants: GuideVariant[]
  attemptId: string
  history: TakeHistory
  progression: Progression
  latest: Take | null
}

export interface TakeInput {
  audio: Blob
  attemptId?: string
  register?: Register
  guideSpeed?: number
  idempotencyKey?: string
  filename?: string
}

/** A `fetch`-compatible surface (the app's authorized `apiFetch` fits). */
export type Fetcher = (url: string, init?: RequestInit) => Promise<Response>
