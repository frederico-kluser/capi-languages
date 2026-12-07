export { CapiAvatar, type CapiAvatarProps } from './CapiAvatar'
export {
  CapiEngineAvatar,
  type CapiAvatarAnimation,
  type CapiEngineAvatarProps,
} from './CapiEngineAvatar'
export {
  CapiVoiceProvider,
  useCapiVoice,
  useCapiVoiceOptional,
  type CapiVoiceProviderProps,
  type CapiVoiceValue,
} from './CapiVoiceProvider'
export {
  CAPI_LIPSYNC_FPS,
  useCapiLipSync,
  type CapiAudioSource,
  type CapiLipSyncState,
} from './useCapiLipSync'
export {
  CAPI_REST_FRAME,
  CAPI_SILENCE_DB,
  CAPI_VISEME_HOLD_MS,
  classifyFrame,
  holdViseme,
  intensityOf,
  levelWindow,
  pushLevel,
  quantile,
  type CapiLevelWindow,
  type CapiSpeechFrame,
} from './lipsync'
export {
  MOOD_LABEL_PT,
  compileGesturePlan,
  createRandom,
  moodFor,
  planGestureTimeline,
  type CapiMood,
  type GesturePlanOptions,
} from './gesture-plan'
