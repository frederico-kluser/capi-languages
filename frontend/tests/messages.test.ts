import { describe, expect, it } from 'vitest'
import { SUPPORTED_LOCALES } from '@/lib/locales'
import da from '../messages/da.json'
import de from '../messages/de.json'
import en from '../messages/en.json'
import es from '../messages/es.json'
import fi from '../messages/fi.json'
import fr from '../messages/fr.json'
import hr from '../messages/hr.json'
import itMessages from '../messages/it.json'
import nl from '../messages/nl.json'
import pl from '../messages/pl.json'
import pt from '../messages/pt.json'
import ro from '../messages/ro.json'
import ru from '../messages/ru.json'
import sv from '../messages/sv.json'
import tr from '../messages/tr.json'

/**
 * Guard for the recovered i18n catalogs (`frontend/messages/*.json`).
 *
 * The 15 JSON files are the upstream catalogs rebuilt from the published build; the
 * site cannot render without them. This test only checks the structural contract:
 * every supported locale parses, exposes the same top-level namespaces and keeps
 * the namespaces the app shell already reads.
 */

const CATALOGS: Record<string, Record<string, unknown>> = {
  en,
  es,
  fr,
  pt,
  de,
  it: itMessages,
  pl,
  nl,
  ro,
  ru,
  tr,
  sv,
  da,
  fi,
  hr,
}

const SHELL_NAMESPACES = ['nav', 'common', 'billing', 'settings'] as const

describe('recovered i18n catalogs', () => {
  it('covers exactly the supported locales', () => {
    expect(Object.keys(CATALOGS).sort()).toEqual([...SUPPORTED_LOCALES].sort())
  })

  it('parses every catalog into top-level namespaces', () => {
    for (const [locale, messages] of Object.entries(CATALOGS)) {
      const namespaces = Object.keys(messages)
      expect(namespaces.length, locale).toBeGreaterThan(0)
      for (const namespace of namespaces) {
        expect(typeof messages[namespace], `${locale}.${namespace}`).toBe(
          'object'
        )
      }
    }
  })

  it('shares the same top-level namespace set in every locale', () => {
    const expected = Object.keys(en).sort()
    expect(expected.length).toBeGreaterThan(40)
    for (const [locale, messages] of Object.entries(CATALOGS)) {
      expect(Object.keys(messages).sort(), locale).toEqual(expected)
    }
  })

  it('keeps the namespaces the application shell reads', () => {
    for (const namespace of SHELL_NAMESPACES) {
      expect(en, namespace).toHaveProperty(namespace)
    }
  })
})
