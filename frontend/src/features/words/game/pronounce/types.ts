/**
 * Optional pronunciation step of the word game (ROADMAP §4.5 step 3, T6.5).
 *
 * The learner says the word shown after the translation step and the scripted
 * CAPT of T5.1 assesses it with `ReferenceText` = the word, phoneme granularity
 * and IPA. The answer is **indicative** (`affectsRating` is false, ADR-012): it
 * never reschedules the FSRS preset `words`.
 */

/** One PB→EN hint of the acoustic evidence (expected vs heard IPA, §4.2). */
export interface PronounceHint {
  taxonomy: string
  labelPt: string
  tipPt: string
  expectedIpa: string
  heardIpa: string
  rule: string
  activities: string[]
}

/** The drill a recurrent pronunciation error proposed (§4.3, existing path). */
export interface PronounceActivity {
  activityId: string
  type: string
  title: string
  strand: string
  whyPt: string
}

export type PronounceVerdict = 'clear' | 'attention' | 'unmeasured'

/**
 * Answer of `POST /api/ext/word-game/pronounce`: the indicative verdict, the
 * expected vs heard IPA and the taxonomy hint — never the stored object key.
 */
export interface PronounceResult {
  answerId: number
  sessionId: string
  wordId: string
  term: string
  expectedIpa: string | null
  heardIpa: string | null
  accuracyScore: number | null
  isCorrect: boolean
  verdict: PronounceVerdict
  indicative: boolean
  affectsRating: boolean
  engine: string
  hints: PronounceHint[]
  rtMs: number | null
  pronouncedAt: string
  latencyMs: number
  requests: number
  alreadyAnswered: boolean
  ratingNote: string
  practiceActivity: PronounceActivity | null
}

export interface PronounceInput {
  sessionId: string
  wordId: string
  /** WAV PCM16 16 kHz mono, the ADR-006 audit format the backend validates. */
  audio: Blob
  rtMs?: number | null
}

/** The injectable seam: a component test never touches the network. */
export type PronouncePort = (input: PronounceInput) => Promise<PronounceResult>

/** A finished recording, ready to become the multipart body. */
export interface RecordedWord {
  blob: Blob
  durationMs: number
}

/**
 * Microphone state machine the step drives. It is an interface (not a hook) so
 * the component tests inject a fake and never open the real microphone.
 */
export interface MicRecorder {
  start: () => Promise<void>
  stop: () => Promise<RecordedWord>
  cancel: () => void
}

export type RecorderFactory = () => MicRecorder
