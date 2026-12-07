import { SUPPORTED_LOCALES } from './locales'

type LocaleCarrier = {
  ui_locale?: string | null
  native_language?: string | null
}

/**
 * The interface language of a signed-in user: the explicit UI preference wins,
 * otherwise the native language they registered with (regional codes such as
 * `pt-BR` fall back to the supported base locale). Returns `null` when the
 * profile has no supported language, so callers keep the detected locale.
 */
export function preferredUiLocale(
  user: LocaleCarrier | null | undefined,
): string | null {
  if (!user) return null
  for (const value of [user.ui_locale, user.native_language]) {
    const base = value?.trim().toLowerCase().split('-')[0]
    if (base && (SUPPORTED_LOCALES as readonly string[]).includes(base)) {
      return base
    }
  }
  return null
}

/** Persist the locale in the same cookie the i18n middleware reads. */
export function applyUiLocaleCookie(locale: string): void {
  if (typeof document === 'undefined') return
  document.cookie = `NEXT_LOCALE=${locale}; path=/; max-age=31536000; SameSite=Lax`
}
