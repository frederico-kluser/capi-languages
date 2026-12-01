/**
 * Persona and scenario options of the session panel (ROADMAP T3.3, §3.2).
 *
 * The panel reads the same pedagogical content as the backend:
 * `content/personas.yaml` and `content/scenarios/pragmatics.yaml` (T0.4). Neither
 * file has a JSON twin and the frontend cannot import YAML, so this module parses
 * the small, stable subset those files use — a list of mappings under
 * `personas:` / `scenarios:` with flat scalar values.
 *
 * The parsers are pure and are tested against the real files; `loadSessionContent`
 * fetches them from the public path where the app serves `content/`.
 */

export interface PersonaOption {
  id: string
  name: string
  rolePt: string
  register: string
}

export interface ScenarioOption {
  id: string
  title: string
  speechAct: string
  persona: string
  situationPt: string
}

export interface SessionContent {
  personas: PersonaOption[]
  scenarios: ScenarioOption[]
}

export const DEFAULT_CONTENT_BASE = '/content'

function unquote(value: string): string {
  const trimmed = value.trim()
  if (
    (trimmed.startsWith('"') && trimmed.endsWith('"')) ||
    (trimmed.startsWith("'") && trimmed.endsWith("'"))
  ) {
    return trimmed.slice(1, -1)
  }
  return trimmed
}

function scalar(line: string): { key: string; value: string } | null {
  const match = /^\s+(?:- )?([a-z_]+):\s*(.*)$/.exec(line)
  if (!match) return null
  const value = unquote(match[2])
  if (!value || value === '|' || value === '>') return null
  return { key: match[1], value }
}

interface Section {
  key: string
  items: Array<Record<string, string>>
}

function parseSections(text: string, keys: string[]): Record<string, Section> {
  const sections: Record<string, Section> = {}
  let current: Section | null = null
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim() || line.trimStart().startsWith('#')) continue
    const top = /^([a-z_]+):\s*$/.exec(line)
    if (top && keys.includes(top[1])) {
      current = { key: top[1], items: [] }
      sections[top[1]] = current
      continue
    }
    if (!current) continue
    if (/^\s+-\s+[a-z_]+:/.test(line)) {
      current.items.push({})
    }
    if (!current.items.length) continue
    const field = scalar(line)
    if (field) current.items[current.items.length - 1][field.key] = field.value
  }
  return sections
}

/** Parse `content/personas.yaml` into the panel's persona options. */
export function parsePersonas(text: string): PersonaOption[] {
  const section = parseSections(text, ['personas']).personas
  if (!section) return []
  return section.items
    .filter((item) => item.id)
    .map((item) => ({
      id: item.id,
      name: item.name ?? item.id,
      rolePt: item.role_pt ?? '',
      register: item.register ?? 'neutral',
    }))
}

/** Parse `content/scenarios/pragmatics.yaml` into the panel's scenario options. */
export function parseScenarios(text: string): ScenarioOption[] {
  const section = parseSections(text, ['scenarios']).scenarios
  if (!section) return []
  return section.items
    .filter((item) => item.id)
    .map((item) => ({
      id: item.id,
      title: item.title ?? item.id,
      speechAct: item.speech_act ?? '',
      persona: item.persona ?? '',
      situationPt: item.situation_pt ?? '',
    }))
}

async function readText(url: string, fetcher: typeof fetch): Promise<string> {
  const response = await fetcher(url, { credentials: 'include' })
  if (!response.ok) {
    throw new Error(`cannot load ${url}: HTTP ${response.status}`)
  }
  return response.text()
}

/** Fetch and parse both content files (the panel's data source). */
export async function loadSessionContent(
  fetcher: typeof fetch = fetch,
  basePath: string = DEFAULT_CONTENT_BASE
): Promise<SessionContent> {
  const [personasText, scenariosText] = await Promise.all([
    readText(`${basePath}/personas.yaml`, fetcher),
    readText(`${basePath}/scenarios/pragmatics.yaml`, fetcher),
  ])
  return {
    personas: parsePersonas(personasText),
    scenarios: parseScenarios(scenariosText),
  }
}
