/**
 * BYOK providers feature (plan §1, §5): instance status, online validation and the
 * encrypted-at-rest key management for OpenAI and OpenRouter.
 *
 * The feature owns the setup gate that wraps the authenticated app (`ByokGate`),
 * the shared two-card form (`ProvidersForm`) and the controller that validates
 * before persisting. It never receives or stores the key after the request.
 */

export { ByokGate, PROVIDERS_SETTINGS_PATH } from './ByokGate'
export type { ByokGateProps } from './ByokGate'
export { ProvidersForm } from './ProvidersForm'
export type { ProvidersFormProps } from './ProvidersForm'
export { describeFailure, useProviders } from './useProviders'
export type {
  ProviderAction,
  ProviderMessage,
  ProvidersController,
  ProvidersPorts,
  ProvidersState,
  ProvidersStatus,
} from './useProviders'
export {
  EXT_PROVIDERS_PATH,
  ProvidersApiError,
  loadProviders,
  providerKeyPath,
  providerValidatePath,
  revokeProviderKey,
  saveProviderKey,
  validateProviderKey,
} from './api'
export type { Fetcher } from './api'
export {
  PROVIDER_IDS,
  PROVIDER_KEY_HINT,
  PROVIDER_KEY_URL,
  PROVIDER_LABEL,
  VALIDATION_CODES,
  VALIDATION_FAILURE_TEXT,
  findProviderStatus,
  formatValidatedAt,
  isProviderValidation,
  isProvidersSnapshot,
  mapProviderStatus,
  mapProviderValidation,
  mapProvidersSnapshot,
  sourceLabel,
  validationFailureText,
} from './types'
export type {
  ProviderId,
  ProviderSource,
  ProviderStatus,
  ProviderValidation,
  ProvidersSnapshot,
  ValidationCode,
} from './types'
