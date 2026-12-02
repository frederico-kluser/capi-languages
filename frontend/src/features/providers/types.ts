/**
 * BYOK provider configuration: wire shapes, view models and the PT copy of the
 * generic validation errors (plan §1, §5).
 *
 * The backend is the only owner of the provider calls and of the stored secret:
 * the wire contract carries `last4` and never the key, and every mapper below
 * rebuilds the object from an explicit allow-list so an accidental extra field
 * (including a key) can never reach the UI.
 */

export const PROVIDER_IDS = ['openai', 'openrouter'] as const
export type ProviderId = (typeof PROVIDER_IDS)[number]

export type ProviderSource = 'db' | 'env'

export const VALIDATION_CODES = [
  'ok',
  'invalid',
  'forbidden',
  'quota',
  'rate_limited',
  'unreachable',
  'timeout',
  'management_key',
  'unknown',
] as const
export type ValidationCode = (typeof VALIDATION_CODES)[number]

export interface ProviderStatus {
  id: ProviderId
  label: string
  configured: boolean
  source: ProviderSource | null
  last4: string | null
  validatedAt: string | null
  error: string | null
}

export interface ProvidersSnapshot {
  /** Server-owned flag: true only when every provider has a validated key. */
  ready: boolean
  providers: ProviderStatus[]
}

export interface ProviderValidation {
  provider: ProviderId
  ok: boolean
  code: ValidationCode
  message: string
  last4: string
}

export const PROVIDER_LABEL: Record<ProviderId, string> = {
  openai: 'OpenAI',
  openrouter: 'OpenRouter',
}

export const PROVIDER_KEY_URL: Record<ProviderId, string> = {
  openai: 'https://platform.openai.com/api-keys',
  openrouter: 'https://openrouter.ai/keys',
}

export const PROVIDER_KEY_HINT: Record<ProviderId, string> = {
  openai: 'sk-proj-…',
  openrouter: 'sk-or-v1-…',
}

/** Generic, provider-agnostic PT error per code — never the raw provider body. */
export const VALIDATION_FAILURE_TEXT: Record<
  Exclude<ValidationCode, 'ok'>,
  string
> = {
  invalid:
    'Chave inválida. Confirme que copiou a chave completa e que continua ativa.',
  forbidden: 'A chave não tem permissões para ser usada nesta conta.',
  quota:
    'A conta do provedor está sem saldo ou com o limite de gasto esgotado.',
  rate_limited:
    'Demasiados pedidos ao provedor. Aguarde um pouco e tente de novo.',
  unreachable:
    'Não foi possível contactar o provedor. Verifique a ligação e tente de novo.',
  timeout: 'O provedor demorou demasiado tempo a responder. Tente de novo.',
  management_key:
    'Esta chave é de gestão ou provisionamento. Use uma chave de inferência.',
  unknown: 'Não foi possível validar a chave.',
}

export function validationFailureText(
  code: ValidationCode | null | undefined
): string {
  if (!code || code === 'ok') return VALIDATION_FAILURE_TEXT.unknown
  return VALIDATION_FAILURE_TEXT[code]
}

/** Label of the provider origin shown next to the masked key. */
export function sourceLabel(status: ProviderStatus): string {
  if (!status.configured) return 'não configurada'
  if (status.source === 'db') return 'guardada no site'
  if (status.source === 'env') return 'variável de ambiente'
  return 'configurada'
}

/** `YYYY-MM-DD` in UTC, so the rendered page is stable across timezones. */
export function formatValidatedAt(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const two = (part: number) => String(part).padStart(2, '0')
  return `${two(date.getUTCDate())}/${two(date.getUTCMonth() + 1)}/${date.getUTCFullYear()}`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function textOrNull(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function sourceOrNull(value: unknown): ProviderSource | null {
  return value === 'db' || value === 'env' ? value : null
}

function codeOrUnknown(value: unknown): ValidationCode {
  return VALIDATION_CODES.includes(value as ValidationCode)
    ? (value as ValidationCode)
    : 'unknown'
}

/** Rebuild one provider status from the wire, dropping everything else. */
export function mapProviderStatus(raw: unknown): ProviderStatus | null {
  if (!isRecord(raw)) return null
  const id = raw.id
  if (!PROVIDER_IDS.includes(id as ProviderId)) return null
  const provider = id as ProviderId
  return {
    id: provider,
    label: textOrNull(raw.label) ?? PROVIDER_LABEL[provider],
    configured: raw.configured === true,
    source: sourceOrNull(raw.source),
    last4: textOrNull(raw.last4),
    validatedAt: textOrNull(raw.validated_at),
    error: textOrNull(raw.error),
  }
}

/** Structural guard so a malformed 200 becomes a retryable error, not a setup screen. */
export function isProvidersSnapshot(
  raw: unknown
): raw is { ready: boolean; providers: unknown[] } {
  return (
    isRecord(raw) &&
    typeof raw.ready === 'boolean' &&
    Array.isArray(raw.providers)
  )
}

export function mapProvidersSnapshot(raw: unknown): ProvidersSnapshot {
  const record = isRecord(raw) ? raw : {}
  const list = Array.isArray(record.providers) ? record.providers : []
  return {
    ready: record.ready === true,
    providers: list
      .map(mapProviderStatus)
      .filter((provider): provider is ProviderStatus => provider !== null),
  }
}

/** Fallback status for a provider missing from the snapshot. */
export function findProviderStatus(
  snapshot: ProvidersSnapshot | null,
  id: ProviderId
): ProviderStatus {
  return (
    snapshot?.providers.find((provider) => provider.id === id) ?? {
      id,
      label: PROVIDER_LABEL[id],
      configured: false,
      source: null,
      last4: null,
      validatedAt: null,
      error: null,
    }
  )
}

export function isProviderValidation(
  raw: unknown
): raw is { provider: ProviderId; ok: boolean } {
  return (
    isRecord(raw) &&
    PROVIDER_IDS.includes(raw.provider as ProviderId) &&
    typeof raw.ok === 'boolean'
  )
}

export function mapProviderValidation(raw: unknown): ProviderValidation {
  const record = isRecord(raw) ? raw : {}
  return {
    provider: PROVIDER_IDS.includes(record.provider as ProviderId)
      ? (record.provider as ProviderId)
      : 'openai',
    ok: record.ok === true,
    code: codeOrUnknown(record.code),
    message: typeof record.message === 'string' ? record.message : '',
    last4: typeof record.last4 === 'string' ? record.last4 : '',
  }
}
