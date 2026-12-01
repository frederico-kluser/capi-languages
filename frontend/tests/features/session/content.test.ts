import { existsSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import {
  loadSessionContent,
  parsePersonas,
  parseScenarios,
  DEFAULT_CONTENT_BASE,
} from '@/features/session/content'

function repoRoot(): string {
  let dir = process.cwd()
  for (let depth = 0; depth < 5; depth += 1) {
    if (existsSync(join(dir, 'ROADMAP.md'))) return dir
    dir = resolve(dir, '..')
  }
  throw new Error('cannot locate the repository root from the vitest cwd')
}

const ROOT = repoRoot()
const PERSONAS_YAML = join(ROOT, 'content', 'personas.yaml')
const PRAGMATICS_YAML = join(ROOT, 'content', 'scenarios', 'pragmatics.yaml')

describe('parsePersonas', () => {
  it('reads every persona of the real canonical file', () => {
    const personas = parsePersonas(readFileSync(PERSONAS_YAML, 'utf8'))

    expect(personas.length).toBeGreaterThanOrEqual(6)
    expect(new Set(personas.map((persona) => persona.id)).size).toBe(personas.length)
    const director = personas.find((persona) => persona.id === 'sceptical_director')
    expect(director).toBeDefined()
    expect(director?.name).toBe('Sceptical senior director')
    expect(director?.register).toBe('formal')
    expect(director?.rolePt).toContain('Diretor')
    expect(personas.map((persona) => persona.id)).toContain('procurement_lead')
  })

  it('returns an empty list when the section is absent', () => {
    expect(parsePersonas('version: 1\n')).toEqual([])
  })

  it('ignores comments, blank lines and block scalars', () => {
    const text = [
      '# comentário',
      'personas:',
      '  - id: alpha',
      '    name: "Alpha persona"',
      '    role_pt: |',
      '      linha ignorada do bloco',
      '    register: casual',
      '',
      '  - id: beta',
      "    name: 'Beta persona'",
      '    register: neutral',
    ].join('\n')

    const personas = parsePersonas(text)
    expect(personas.map((persona) => persona.id)).toEqual(['alpha', 'beta'])
    expect(personas[0].name).toBe('Alpha persona')
    expect(personas[1].name).toBe('Beta persona')
    expect(personas[0].rolePt).toBe('')
  })
})

describe('parseScenarios', () => {
  it('reads every pragmatics scenario of the real canonical file', () => {
    const scenarios = parseScenarios(readFileSync(PRAGMATICS_YAML, 'utf8'))

    expect(scenarios.length).toBe(24)
    expect(new Set(scenarios.map((scenario) => scenario.id)).size).toBe(24)
    const first = scenarios.find((scenario) => scenario.id === 'prag_refuse_01')
    expect(first).toBeDefined()
    expect(first?.speechAct).toBe('refuse_deadline')
    expect(first?.persona).toBe('busy_client')
    expect(first?.title).toContain('sexta')
    expect(first?.situationPt.length ?? 0).toBeGreaterThan(20)
  })

  it('keeps only the scenarios section', () => {
    const text = [
      'speech_acts:',
      '  - id: refuse_deadline',
      '    label_pt: "Recusar prazo"',
      'scenarios:',
      '  - id: prag_a',
      '    title: "Um cenário"',
      '    speech_act: refuse_deadline',
      '    persona: busy_client',
    ].join('\n')

    expect(parseScenarios(text)).toEqual([
      {
        id: 'prag_a',
        title: 'Um cenário',
        speechAct: 'refuse_deadline',
        persona: 'busy_client',
        situationPt: '',
      },
    ])
  })
})

describe('loadSessionContent', () => {
  it('fetches both canonical files from the public content path', async () => {
    const personasText = readFileSync(PERSONAS_YAML, 'utf8')
    const scenariosText = readFileSync(PRAGMATICS_YAML, 'utf8')
    const fetcher = vi.fn(async (url: string) => ({
      ok: true,
      status: 200,
      text: async () => (url.endsWith('personas.yaml') ? personasText : scenariosText),
    }))

    const content = await loadSessionContent(fetcher as unknown as typeof fetch)

    expect(fetcher).toHaveBeenCalledTimes(2)
    const urls = fetcher.mock.calls.map((call) => call[0])
    expect(urls).toContain(`${DEFAULT_CONTENT_BASE}/personas.yaml`)
    expect(urls).toContain(`${DEFAULT_CONTENT_BASE}/scenarios/pragmatics.yaml`)
    expect(content.personas.length).toBeGreaterThan(0)
    expect(content.scenarios.length).toBe(24)
  })

  it('throws when a content file cannot be loaded', async () => {
    const fetcher = vi.fn(async () => ({
      ok: false,
      status: 404,
      text: async () => '',
    }))

    await expect(loadSessionContent(fetcher as unknown as typeof fetch)).rejects.toThrow('HTTP 404')
  })
})
