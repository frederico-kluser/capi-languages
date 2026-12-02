/**
 * Human-tutor feature (ROADMAP §7 T7.5).
 *
 * Public surface: the screen, its two panels, the controllers and the typed client.
 * The feature is additive: `src/app/(app)/human/page.tsx` mounts `HumanScreen` and
 * no other feature file is touched.
 */

export { DossierView } from './DossierView'
export { HumanScreen } from './HumanScreen'
export { HumanUploadForm } from './HumanUploadForm'
export {
  EXT_DOSSIER_PATH,
  EXT_HUMAN_SESSIONS_PATH,
  HumanFeatureError,
  createHumanSession,
  dossierExportUrl,
  fetchDossierExport,
  generateDossier,
  humanUploadFormData,
  validateHumanUploadInput,
  loadDossier,
  loadHumanSession,
  saveBlob,
  type DossierExport,
  type DossierGenerateOptions,
  type Fetcher,
  type HumanNotesInput,
  type HumanTranscriptTurnInput,
  type HumanUploadInput,
} from './api'
export {
  DIRECTION_LABEL,
  HUMAN_MODE_LABEL,
  HUMAN_STATUS_LABEL,
  HUMAN_STATUS_STEPS,
  STRAND_LABEL,
  evidenceLabel,
  formatDossierDate,
  formatMetric,
  hasDossierData,
  mapDossier,
  mapHumanSession,
  parseTranscriptLines,
  statusSteps,
  type AudioClip,
  type DossierPeriodKind,
  type DossierScripts,
  type DossierSnapshot,
  type EpisodenTopic,
  type EvidenceRef,
  type ExportFormat,
  type Fluency,
  type FluencyPoint,
  type FossilError,
  type HumanMode,
  type HumanProgress,
  type HumanSession,
  type HumanStatus,
  type PracticeSuggestion,
  type PragmaticTarget,
  type PrivacyNote,
  type Pronunciation,
  type PronunciationFinding,
  type StepState,
  type ToastmastersScript,
  type TranscriptLine,
  type WireDossier,
  type WireDossierResponse,
  type WireHumanSession,
} from './contract'
export {
  useDossier,
  type DossierController,
  type DossierPorts,
  type DossierStatus,
} from './useDossier'
export {
  useHumanUpload,
  type HumanUploadController,
  type HumanUploadPorts,
  type UploadPhase,
} from './useHumanUpload'
