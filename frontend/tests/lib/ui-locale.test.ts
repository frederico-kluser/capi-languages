import { describe, expect, it } from 'vitest'

import { applyUiLocaleCookie, preferredUiLocale } from '@/lib/ui-locale'

describe('preferredUiLocale', () => {
  it('prefers the explicit UI locale over the native language', () => {
    expect(preferredUiLocale({ ui_locale: 'fr', native_language: 'pt-BR' })).toBe('fr')
  })

  it('falls back to the native language and normalizes regional codes', () => {
    expect(preferredUiLocale({ ui_locale: null, native_language: 'pt-BR' })).toBe('pt')
    expect(preferredUiLocale({ ui_locale: '', native_language: 'en-US' })).toBe('en')
  })

  it('returns null when the profile has no supported language', () => {
    expect(preferredUiLocale(null)).toBeNull()
    expect(preferredUiLocale({ native_language: 'ja-JP' })).toBeNull()
    expect(preferredUiLocale({ native_language: null })).toBeNull()
  })

  it('persists the locale in the i18n cookie', () => {
    applyUiLocaleCookie('pt')
    expect(document.cookie).toContain('NEXT_LOCALE=pt')
  })
})
