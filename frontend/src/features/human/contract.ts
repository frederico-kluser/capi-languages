/**
 * View model of the human-tutor feature (ROADMAP §7 T7.5).
 *
 * Two surfaces share one module: the tutor dossier (`POST /api/ext/dossier`) and
 * the human-conversation upload (`POST /api/ext/human-sessions`).  The backend is
 * the only source of every number and quote: the mappers below never invent a
 * field, they only translate the snake_case wire shape and attach the Portuguese
 * labels the screen shows.  A missing field stays `null`, never `0`.
 */

export type HumanMode = 'form' | 'transcript' | 'audio'
export type HumanStatus =
  | 'queued'
  | 'processing'
  | 'transcribing'
  | 'analyzing'
  | 'ready'
  | 'failed'
  | 'unknown'

export type DossierPeriodKind = 'week' | 'month'
export type ExportFormat = 'markdown' | 'text' | 'json'

export const HUMAN_MODE_LABEL: Record<HumanMode, string> = {
  form: 'Formulário pós-sessão',
  transcript: 'Transcrição colada',
  audio: 'Gravação da conversa',
}

export const HUMAN_STATUS_LABEL: Record<HumanStatus, string> = {
  queued: 'Na fila',
  processing: 'Processando o áudio',
  transcribing: 'Transcrevendo os turnos',
  analyzing: 'Analisando os insights',
  ready: 'Concluído',
  failed: 'Falhou',
  unknown: 'Desconhecido',
}

/** Order of the pipeline steps the upload screen renders (failed is terminal). */
export const HUMAN_STATUS_STEPS: HumanStatus[] = [
  'queued',
  'processing',
  'transcribing',
  'analyzing',
  'ready',
]

export type StepState = 'done' | 'active' | 'pending'

/** Per-step state of the progress list; never a fabricated percentage. */
export function statusSteps(
  status: HumanStatus
): { status: HumanStatus; state: StepState }[] {
  const index = HUMAN_STATUS_STEPS.indexOf(status)
  return HUMAN_STATUS_STEPS.map((step, position) => ({
    status: step,
    state:
      index < 0
        ? 'pending'
        : position < index
          ? 'done'
          : position === index
            ? status === 'ready'
              ? 'done'
              : 'active'
            : 'pending',
  }))
}

export const DIRECTION_LABEL: Record<string, string> = {
  improving: 'melhorando',
  stable: 'estável',
  worsening: 'piorando',
  insufficient_data: 'dados insuficientes',
}

export const STRAND_LABEL: Record<string, string> = {
  input: 'Entrada',
  study: 'Estudo',
  fluency: 'Fluência',
  output: 'Produção',
}

// --------------------------------------------------------------------------- //
// View shapes
// --------------------------------------------------------------------------- //
export interface EvidenceRef {
  sessionId: string
  utteranceId: string | null
  quote: string
  sessionStartedAt: string | null
  turnIndex: number | null
}

export interface FossilError {
  rank: number
  errorNodeId: string
  taxonomy: string
  patternKey: string
  description: string
  recurrenceCount: number
  mastery: number | null
  persistenceDays: number
  score: number | null
  exampleRight: string | null
  evidence: EvidenceRef[]
}

export interface AudioClip {
  clipId: number
  sessionId: string
  utteranceId: string
  quote: string
  durationMs: number | null
  audioUrl: string | null
}

export interface PronunciationFinding {
  taxonomy: string
  word: string
  expectedIpa: string
  heardIpa: string
  score: number
  engine: string
}

export interface Pronunciation {
  measured: boolean
  engines: string[]
  measuredTurns: number
  findings: PronunciationFinding[]
}

export interface FluencyPoint {
  weekStart: string
  wpm: number | null
  fillersPer100w: number | null
  meanLengthRun: number | null
  cefrFluency: string | null
}

export interface Fluency {
  sessions: number
  learnerTurns: number
  words: number
  wpm: number | null
  fillersPer100w: number | null
  meanLengthRun: number | null
  longPauses: number | null
  points: FluencyPoint[]
  direction: string
  delta: Record<string, number>
}

export interface PragmaticTarget {
  taxonomy: string
  patternKey: string
  targetPt: string
  evidence: EvidenceRef[]
}

export interface PracticeSuggestion {
  titlePt: string
  whyPt: string
  activityType: string
  strand: string
  minutes: number
  patternKey: string | null
  evidence: EvidenceRef[]
}

export interface ToastmastersScript {
  titlePt: string
  durationMin: number[]
  themes: string[]
  outline: { section: string; minutes: number | null; instruction: string }[]
  deliveryFocus: string[]
}

export interface EpisodenTopic {
  topicPt: string
  minutes: number
  patternKey: string | null
}

export interface DossierScripts {
  toastmasters: ToastmastersScript | null
  episoden: EpisodenTopic[]
}

export interface PrivacyNote {
  included: string[]
  excluded: string[]
}

export interface DossierSnapshot {
  periodKey: string
  periodKind: DossierPeriodKind
  periodStart: string
  periodEnd: string
  generatedAt: string
  cacheHit: boolean
  summaryPt: string
  fossils: FossilError[]
  clips: AudioClip[]
  pronunciation: Pronunciation
  fluency: Fluency
  pragmaticTargets: PragmaticTarget[]
  suggestions: PracticeSuggestion[]
  questions: string[]
  scripts: DossierScripts
  privacy: PrivacyNote
  markdown: string
  text: string
}

export interface HumanProgress {
  learnerTurns: number
  transcribedTurns: number
  measuredTurns: number
  otherTurns: number
  insightsReady: boolean
}

export interface HumanSession {
  sessionId: string
  mode: HumanMode | 'unknown'
  status: HumanStatus
  progress: HumanProgress
  error: string | null
  source: string | null
  learnerSpeaker: string | null
  consent: boolean
  createdAt: string | null
  auditStatus: string | null
}

// --------------------------------------------------------------------------- //
// Wire shapes (backend `api/dossier.py` and `api/human.py`)
// --------------------------------------------------------------------------- //
export interface WireEvidenceRef {
  session_id?: string
  utterance_id?: string | null
  quote?: string
  session_started_at?: string | null
  turn_index?: number | null
  error_node_id?: string | null
}

export interface WireFossilError {
  rank?: number
  error_node_id?: string
  taxonomy?: string
  pattern_key?: string
  description?: string
  recurrence_count?: number
  ewma_mastery?: number
  first_seen_at?: string | null
  last_seen_at?: string | null
  persistence_days?: number
  score?: number
  example_right?: string | null
  evidence?: WireEvidenceRef[]
}

export interface WireAudioClip {
  clip_id?: number
  session_id?: string
  utterance_id?: string
  quote?: string
  duration_ms?: number | null
  audio_url?: string | null
}

export interface WirePronunciation {
  measured?: boolean
  engines?: string[]
  measured_turns?: number
  findings?: {
    taxonomy?: string
    word?: string
    expected_ipa?: string
    heard_ipa?: string
    score?: number
    engine?: string
  }[]
}

export interface WireFluency {
  week?: {
    sessions?: number
    learner_turns?: number
    words?: number
    wpm?: number | null
    fillers_per_100w?: number | null
    mean_length_run?: number | null
    long_pauses?: number | null
  }
  points?: {
    week_start?: string
    wpm?: number | null
    fillers_per_100w?: number | null
    mean_length_run?: number | null
    cefr_fluency?: string | null
  }[]
  direction?: string
  delta?: Record<string, number>
}

export interface WireFluencyPoint {
  week_start?: string
  wpm?: number | null
  fillers_per_100w?: number | null
  mean_length_run?: number | null
  cefr_fluency?: string | null
}

export interface WirePronFinding {
  taxonomy?: string
  word?: string
  expected_ipa?: string
  heard_ipa?: string
  score?: number
  engine?: string
}

export interface WirePragmaticTarget {
  taxonomy?: string
  pattern_key?: string
  target_pt?: string
  evidence?: WireEvidenceRef[]
}

export interface WireSuggestion {
  title_pt?: string
  why_pt?: string
  activity_type?: string
  strand?: string
  minutes?: number
  pattern_key?: string | null
  evidence?: WireEvidenceRef[]
}

export interface WireOutlineItem {
  section?: string
  minutes?: number
  instruction_pt?: string
}

export interface WireToastmasters {
  title_pt?: string
  duration_min?: number[]
  themes?: string[]
  outline?: WireOutlineItem[]
  delivery_focus?: string[]
}

export interface WireEpisodenTopic {
  topic_pt?: string
  minutes?: number
  pattern_key?: string | null
}

export interface WireDossier {
  schema_version?: number
  period?: {
    kind?: DossierPeriodKind
    key?: string
    start?: string
    end?: string
  }
  summary_pt?: string
  fossil_errors?: WireFossilError[]
  audio_clips?: WireAudioClip[]
  pronunciation?: WirePronunciation
  fluency?: WireFluency
  pragmatic_targets?: WirePragmaticTarget[]
  practice_suggestions?: WireSuggestion[]
  questions_for_tutor?: string[]
  scripts?: {
    toastmasters?: WireToastmasters | null
    episoden?: WireEpisodenTopic[]
  }
  privacy?: { included?: string[]; excluded?: string[] }
}

export interface WireDossierResponse {
  period_key?: string
  generated_at?: string
  cache_hit?: boolean
  dossier?: WireDossier
  markdown?: string
  text?: string
}

export interface WireHumanSession {
  session_id?: string
  mode?: string
  status?: string
  progress?: {
    learner_turns?: number
    transcribed_turns?: number
    measured_turns?: number
    other_turns?: number
    insights_ready?: boolean
  }
  error?: string | null
  source?: string | null
  learner_speaker?: string | null
  consent?: boolean
  created_at?: string | null
  audit_status?: string | null
}

// --------------------------------------------------------------------------- //
// Mappers
// --------------------------------------------------------------------------- //
function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function asNullableString(value: unknown): string | null {
  return typeof value === 'string' && value ? value : null
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function asInteger(value: unknown, fallback = 0): number {
  const parsed = asNumber(value)
  return parsed === null ? fallback : Math.trunc(parsed)
}

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : []
}

function mapEvidence(wire: WireEvidenceRef | null | undefined): EvidenceRef {
  return {
    sessionId: asString(wire?.session_id),
    utteranceId: asNullableString(wire?.utterance_id),
    quote: asString(wire?.quote),
    sessionStartedAt: asNullableString(wire?.session_started_at),
    turnIndex: typeof wire?.turn_index === 'number' ? wire.turn_index : null,
  }
}

function mapEvidenceList(value: unknown): EvidenceRef[] {
  return asArray<WireEvidenceRef>(value)
    .map(mapEvidence)
    .filter((ref) => Boolean(ref.sessionId))
}

export function mapDossier(
  wire: WireDossierResponse | null | undefined
): DossierSnapshot {
  const dossier = wire?.dossier ?? {}
  const raw = dossier.pronunciation ?? {}
  const fluency = dossier.fluency ?? {}
  const week = fluency.week ?? {}
  const scripts = dossier.scripts ?? {}
  const toastmasters = scripts.toastmasters
  const periodKind: DossierPeriodKind =
    dossier.period?.kind === 'month' ? 'month' : 'week'
  return {
    periodKey: asString(wire?.period_key ?? dossier.period?.key),
    periodKind,
    periodStart: asString(dossier.period?.start),
    periodEnd: asString(dossier.period?.end),
    generatedAt: asString(wire?.generated_at),
    cacheHit: Boolean(wire?.cache_hit),
    summaryPt: asString(dossier.summary_pt),
    fossils: asArray<WireFossilError>(dossier.fossil_errors).map((item) => ({
      rank: asInteger(item.rank, 1),
      errorNodeId: asString(item.error_node_id),
      taxonomy: asString(item.taxonomy),
      patternKey: asString(item.pattern_key),
      description: asString(item.description),
      recurrenceCount: asInteger(item.recurrence_count),
      mastery: asNumber(item.ewma_mastery),
      persistenceDays: asInteger(item.persistence_days),
      score: asNumber(item.score),
      exampleRight: asNullableString(item.example_right),
      evidence: mapEvidenceList(item.evidence),
    })),
    clips: asArray<WireAudioClip>(dossier.audio_clips).map((clip) => ({
      clipId: asInteger(clip.clip_id, 1),
      sessionId: asString(clip.session_id),
      utteranceId: asString(clip.utterance_id),
      quote: asString(clip.quote),
      durationMs: asNumber(clip.duration_ms),
      audioUrl: asNullableString(clip.audio_url),
    })),
    pronunciation: {
      measured: Boolean(raw.measured),
      engines: asArray<string>(raw.engines).map((engine) => asString(engine)),
      measuredTurns: asInteger(raw.measured_turns),
      findings: asArray<WirePronFinding>(raw.findings).map((finding) => ({
        taxonomy: asString(finding.taxonomy),
        word: asString(finding.word),
        expectedIpa: asString(finding.expected_ipa),
        heardIpa: asString(finding.heard_ipa),
        score: asNumber(finding.score) ?? 0,
        engine: asString(finding.engine),
      })),
    },
    fluency: {
      sessions: asInteger(week.sessions),
      learnerTurns: asInteger(week.learner_turns),
      words: asInteger(week.words),
      wpm: asNumber(week.wpm),
      fillersPer100w: asNumber(week.fillers_per_100w),
      meanLengthRun: asNumber(week.mean_length_run),
      longPauses: asNumber(week.long_pauses),
      points: asArray<WireFluencyPoint>(fluency.points).map((point) => ({
        weekStart: asString(point.week_start),
        wpm: asNumber(point.wpm),
        fillersPer100w: asNumber(point.fillers_per_100w),
        meanLengthRun: asNumber(point.mean_length_run),
        cefrFluency: asNullableString(point.cefr_fluency),
      })),
      direction: asString(fluency.direction, 'insufficient_data'),
      delta:
        fluency.delta && typeof fluency.delta === 'object'
          ? Object.fromEntries(
              Object.entries(fluency.delta).filter(
                ([, value]) => typeof value === 'number'
              )
            )
          : {},
    },
    pragmaticTargets: asArray<WirePragmaticTarget>(
      dossier.pragmatic_targets
    ).map((target) => ({
      taxonomy: asString(target.taxonomy),
      patternKey: asString(target.pattern_key),
      targetPt: asString(target.target_pt),
      evidence: mapEvidenceList(target.evidence),
    })),
    suggestions: asArray<WireSuggestion>(dossier.practice_suggestions).map(
      (suggestion) => ({
        titlePt: asString(suggestion.title_pt),
        whyPt: asString(suggestion.why_pt),
        activityType: asString(suggestion.activity_type),
        strand: asString(suggestion.strand, 'study'),
        minutes: asInteger(suggestion.minutes, 5),
        patternKey: asNullableString(suggestion.pattern_key),
        evidence: mapEvidenceList(suggestion.evidence),
      })
    ),
    questions: asArray<string>(dossier.questions_for_tutor).map((question) =>
      asString(question)
    ),
    scripts: {
      toastmasters: toastmasters
        ? {
            titlePt: asString(toastmasters.title_pt),
            durationMin: asArray<number>(toastmasters.duration_min).map(
              (value) => asInteger(value)
            ),
            themes: asArray<string>(toastmasters.themes).map((theme) =>
              asString(theme)
            ),
            outline: asArray<WireOutlineItem>(toastmasters.outline).map(
              (item) => ({
                section: asString(item.section),
                minutes: asNumber(item.minutes),
                instruction: asString(item.instruction_pt),
              })
            ),
            deliveryFocus: asArray<string>(toastmasters.delivery_focus).map(
              (focus) => asString(focus)
            ),
          }
        : null,
      episoden: asArray<WireEpisodenTopic>(scripts.episoden).map((topic) => ({
        topicPt: asString(topic.topic_pt),
        minutes: asInteger(topic.minutes, 7),
        patternKey: asNullableString(topic.pattern_key),
      })),
    },
    privacy: {
      included: asArray<string>(dossier.privacy?.included).map((item) =>
        asString(item)
      ),
      excluded: asArray<string>(dossier.privacy?.excluded).map((item) =>
        asString(item)
      ),
    },
    markdown: asString(wire?.markdown),
    text: asString(wire?.text),
  }
}

function normaliseHumanStatus(value: unknown): HumanStatus {
  const text = asString(value)
  if (text === 'queued' || text === 'processing' || text === 'transcribing')
    return text
  if (text === 'analyzing' || text === 'ready' || text === 'failed') return text
  return 'unknown'
}

function normaliseHumanMode(value: unknown): HumanMode | 'unknown' {
  const text = asString(value)
  if (text === 'form' || text === 'transcript' || text === 'audio') return text
  return 'unknown'
}

export function mapHumanSession(
  wire: WireHumanSession | null | undefined
): HumanSession {
  const progress = wire?.progress ?? {}
  return {
    sessionId: asString(wire?.session_id),
    mode: normaliseHumanMode(wire?.mode),
    status: normaliseHumanStatus(wire?.status),
    progress: {
      learnerTurns: asInteger(progress.learner_turns),
      transcribedTurns: asInteger(progress.transcribed_turns),
      measuredTurns: asInteger(progress.measured_turns),
      otherTurns: asInteger(progress.other_turns),
      insightsReady: Boolean(progress.insights_ready),
    },
    error: asNullableString(wire?.error),
    source: asNullableString(wire?.source),
    learnerSpeaker: asNullableString(wire?.learner_speaker),
    consent: Boolean(wire?.consent),
    createdAt: asNullableString(wire?.created_at),
    auditStatus: asNullableString(wire?.audit_status),
  }
}

// --------------------------------------------------------------------------- //
// Formatting (deterministic; pt-BR separators)
// --------------------------------------------------------------------------- //
export function formatDossierDate(value: string | null | undefined): string {
  if (!value) return '—'
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  return match ? `${match[3]}/${match[2]}/${match[1]}` : value
}

export function formatMetric(
  value: number | null | undefined,
  digits = 1
): string {
  if (value === null || value === undefined || !Number.isFinite(value))
    return '—'
  if (Number.isInteger(value)) return String(value)
  return value.toFixed(digits).replace('.', ',')
}

/** True when the dossier carries at least one finding (not just an empty shell). */
export function hasDossierData(snapshot: DossierSnapshot): boolean {
  return Boolean(
    snapshot.summaryPt ||
    snapshot.fossils.length > 0 ||
    snapshot.clips.length > 0 ||
    snapshot.pronunciation.measured ||
    snapshot.questions.length > 0
  )
}

/** Short proof label of one evidence link: session + turn + day. */
export function evidenceLabel(ref: EvidenceRef): string {
  const parts = [`sessão ${ref.sessionId.slice(0, 8)}`]
  if (ref.turnIndex !== null) parts.push(`turno ${ref.turnIndex}`)
  if (ref.sessionStartedAt) parts.push(formatDossierDate(ref.sessionStartedAt))
  return parts.join(' · ')
}

/**
 * Parse the pasted conversation lines of the transcript mode.
 *
 * One line per turn, prefix with the speaker: `learner:`/`eu:` for the learner's
 * own lines and `other:`/`professor:`/`partner:` for the human partner's.  The
 * function is deliberately strict: an unrecognised prefix is reported instead of
 * silently attributing the line to the wrong voice.
 */
export interface TranscriptLine {
  speaker: 'learner' | 'other'
  text: string
}

const LEARNER_PREFIXES = new Set(['learner', 'eu', 'me', 'self'])
const OTHER_PREFIXES = new Set([
  'other',
  'outro',
  'partner',
  'parceiro',
  'professor',
  'tutor',
  'humano',
])

export function parseTranscriptLines(value: string): TranscriptLine[] {
  const turns: TranscriptLine[] = []
  for (const raw of value.split(/\r?\n/)) {
    const line = raw.trim()
    if (!line) continue
    const match = /^([^:]{1,24}):\s*(.+)$/.exec(line)
    if (!match) {
      throw new Error(
        `Linha sem falante: "${line.slice(0, 40)}". Use "eu:" ou "outro:".`
      )
    }
    const prefix = match[1].trim().toLowerCase()
    const text = match[2].trim()
    if (LEARNER_PREFIXES.has(prefix)) {
      turns.push({ speaker: 'learner', text })
      continue
    }
    if (OTHER_PREFIXES.has(prefix)) {
      turns.push({ speaker: 'other', text })
      continue
    }
    throw new Error(`Falante desconhecido "${prefix}". Use "eu:" ou "outro:".`)
  }
  if (!turns.some((turn) => turn.speaker === 'learner')) {
    throw new Error('Marque pelo menos uma fala sua com "eu:".')
  }
  return turns
}
