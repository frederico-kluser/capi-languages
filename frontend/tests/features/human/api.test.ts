import { describe, expect, it, vi } from 'vitest'
import {
  HumanFeatureError,
  createHumanSession,
  dossierExportUrl,
  fetchDossierExport,
  generateDossier,
  humanUploadFormData,
  loadDossier,
  loadHumanSession,
  mapDossier,
  mapHumanSession,
  parseTranscriptLines,
  statusSteps,
  hasDossierData,
  formatMetric,
  formatDossierDate,
  evidenceLabel,
} from '@/features/human'
import {
  DOSSIER_WIRE,
  HUMAN_PROCESSING_WIRE,
  HUMAN_QUEUED_WIRE,
  jsonResponse,
} from './fixtures'

/** Typed client, mappers and local validation of the human-tutor feature (T7.5). */

type Call = { url: string; init?: RequestInit }

function fetcherFrom(handler: (call: Call) => Response) {
  const calls: Call[] = []
  const fetcher = async (
    url: string,
    init?: RequestInit
  ): Promise<Response> => {
    const call = { url, init }
    calls.push(call)
    return handler(call)
  }
  return { fetcher, calls }
}

describe('mapDossier', () => {
  it('translates the wire dossier into the typed view model', () => {
    const snapshot = mapDossier(DOSSIER_WIRE)
    expect(snapshot.periodKey).toBe('2026-W49')
    expect(snapshot.periodKind).toBe('week')
    expect(snapshot.cacheHit).toBe(false)
    expect(snapshot.fossils).toHaveLength(2)
    expect(snapshot.fossils[0].patternKey).toBe('missing_dummy_it')
    expect(snapshot.fossils[0].evidence[0].quote).toBe(
      'is very important to align'
    )
    expect(snapshot.fossils[0].evidence[0].sessionId).toBe('session-aaaaaaaa')
    expect(snapshot.clips[0].audioUrl).toContain('https://audio.test/')
    expect(snapshot.pronunciation.measured).toBe(true)
    expect(snapshot.pronunciation.findings[0].word).toBe('timeline')
    expect(snapshot.fluency.direction).toBe('improving')
    expect(snapshot.fluency.points).toHaveLength(2)
    expect(snapshot.questions).toHaveLength(3)
    expect(snapshot.scripts.toastmasters?.durationMin).toEqual([5, 7])
    expect(snapshot.scripts.episoden[0].minutes).toBe(7)
    expect(snapshot.privacy.excluded).toContain(
      'a transcrição completa das sessões'
    )
    expect(snapshot.markdown).toContain('Dossiê para o tutor humano')
    expect(hasDossierData(snapshot)).toBe(true)
  })

  it('keeps missing numbers null instead of inventing zero', () => {
    const snapshot = mapDossier({
      period_key: '2026-W49',
      dossier: { summary_pt: 'x' },
    })
    expect(snapshot.fossils).toEqual([])
    expect(snapshot.fluency.wpm).toBeNull()
    expect(snapshot.pronunciation.measured).toBe(false)
    expect(snapshot.scripts.toastmasters).toBeNull()
    expect(hasDossierData(snapshot)).toBe(true)
    expect(hasDossierData(mapDossier({}))).toBe(false)
  })
})

describe('mapHumanSession', () => {
  it('maps the committed progress', () => {
    const session = mapHumanSession(HUMAN_PROCESSING_WIRE)
    expect(session.status).toBe('transcribing')
    expect(session.mode).toBe('audio')
    expect(session.progress.learnerTurns).toBe(2)
    expect(session.progress.transcribedTurns).toBe(1)
    expect(session.progress.insightsReady).toBe(false)
    expect(session.consent).toBe(true)
  })

  it('normalises unknown statuses and modes', () => {
    const session = mapHumanSession({ status: 'weird', mode: 'weird' })
    expect(session.status).toBe('unknown')
    expect(session.mode).toBe('unknown')
    expect(session.error).toBeNull()
  })
})

describe('statusSteps', () => {
  it('marks the pipeline progress without percentages', () => {
    expect(statusSteps('queued').map((step) => step.state)).toEqual([
      'active',
      'pending',
      'pending',
      'pending',
      'pending',
    ])
    expect(statusSteps('transcribing').map((step) => step.state)).toEqual([
      'done',
      'done',
      'active',
      'pending',
      'pending',
    ])
    expect(statusSteps('ready').map((step) => step.state)).toEqual([
      'done',
      'done',
      'done',
      'done',
      'done',
    ])
    expect(
      statusSteps('failed').every((step) => step.state === 'pending')
    ).toBe(true)
  })
})

describe('formatting helpers', () => {
  it('formats dates and numbers deterministically', () => {
    expect(formatDossierDate('2026-11-30T12:00:00Z')).toBe('30/11/2026')
    expect(formatDossierDate(null)).toBe('—')
    expect(formatMetric(110)).toBe('110')
    expect(formatMetric(4.25)).toBe('4,3')
    expect(formatMetric(null)).toBe('—')
    expect(
      evidenceLabel({
        sessionId: 'session-aaaaaaaa',
        utteranceId: 'u',
        quote: 'x',
        sessionStartedAt: '2026-12-02T10:00:00Z',
        turnIndex: 1,
      })
    ).toBe('sessão session- · turno 1 · 02/12/2026')
  })
})

describe('parseTranscriptLines', () => {
  it('parses the learner and partner prefixes', () => {
    const turns = parseTranscriptLines(
      'eu: I said hello\noutro: They replied.\n\nprofessor: nice'
    )
    expect(turns).toEqual([
      { speaker: 'learner', text: 'I said hello' },
      { speaker: 'other', text: 'They replied.' },
      { speaker: 'other', text: 'nice' },
    ])
  })

  it('reports a line without a speaker and an unknown speaker', () => {
    expect(() => parseTranscriptLines('just a sentence')).toThrow('sem falante')
    expect(() => parseTranscriptLines('ghost: hello\neu: hi')).toThrow(
      'Falante desconhecido'
    )
    expect(() => parseTranscriptLines('outro: only partner')).toThrow(
      'pelo menos uma fala sua'
    )
  })
})

describe('generateDossier / loadDossier', () => {
  it('posts the generation request and maps the answer', async () => {
    const { fetcher, calls } = fetcherFrom(() => jsonResponse(DOSSIER_WIRE))
    const snapshot = await generateDossier(fetcher, {
      referenceDate: '2026-12-02',
      refresh: true,
    })
    expect(snapshot.periodKey).toBe('2026-W49')
    expect(calls[0].url).toBe('/api/ext/dossier')
    expect(calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      period: 'week',
      reference_date: '2026-12-02',
      refresh: true,
    })
  })

  it('surfaces the backend detail of a failed generation', async () => {
    const { fetcher } = fetcherFrom(() =>
      jsonResponse({ detail: 'config quebrada' }, 500)
    )
    await expect(generateDossier(fetcher)).rejects.toMatchObject({
      name: 'HumanFeatureError',
      status: 500,
      message: 'config quebrada',
    })
  })

  it('reads a cached period by key', async () => {
    const { fetcher, calls } = fetcherFrom(() => jsonResponse(DOSSIER_WIRE))
    await loadDossier(fetcher, '2026-W49')
    expect(calls[0].url).toBe('/api/ext/dossier/2026-W49')
    expect(calls[0].init?.method).toBeUndefined()
  })
})

describe('fetchDossierExport', () => {
  it('reads the export and its filename', async () => {
    const fetcher = async (): Promise<Response> =>
      new Response('conteúdo', {
        status: 200,
        headers: {
          'content-type': 'text/markdown; charset=utf-8',
          'content-disposition': 'attachment; filename="dossie-2026-W49.md"',
        },
      })
    const exported = await fetchDossierExport(fetcher, '2026-W49', 'markdown')
    expect(exported.filename).toBe('dossie-2026-W49.md')
    expect(exported.mediaType).toContain('text/markdown')
    expect(await exported.content.text()).toBe('conteúdo')
    expect(dossierExportUrl('2026-W49', 'json')).toBe(
      '/api/ext/dossier/2026-W49/export?format=json'
    )
  })

  it('maps a missing export to the typed error', async () => {
    const fetcher = async (): Promise<Response> =>
      jsonResponse({ detail: 'no dossier was generated' }, 404)
    await expect(
      fetchDossierExport(fetcher, '2026-W49', 'text')
    ).rejects.toBeInstanceOf(HumanFeatureError)
  })
})

describe('humanUploadFormData', () => {
  it('requires consent before anything else', () => {
    expect(() => humanUploadFormData({ mode: 'form', consent: false })).toThrow(
      /consentimento/
    )
  })

  it('builds the form mode payload', () => {
    const form = humanUploadFormData({
      mode: 'form',
      consent: true,
      source: 'italki',
      context: ' cliente ',
      notes: { blocked: 'travei', corrections: 'corrigiu' },
    })
    expect(form.get('mode')).toBe('form')
    expect(form.get('consent')).toBe('true')
    expect(form.get('source')).toBe('italki')
    expect(form.get('context')).toBe('cliente')
    expect(JSON.parse(String(form.get('notes')))).toEqual({
      blocked: 'travei',
      corrections: 'corrigiu',
      context: '',
    })
  })

  it('requires "o que travou" in the form mode', () => {
    expect(() =>
      humanUploadFormData({
        mode: 'form',
        consent: true,
        notes: { blocked: '  ' },
      })
    ).toThrow('travou')
  })

  it('builds the transcript mode payload', () => {
    const form = humanUploadFormData({
      mode: 'transcript',
      consent: true,
      turns: [
        { speaker: 'learner', text: 'eu falei' },
        { speaker: 'other', text: 'ele respondeu' },
      ],
    })
    expect(JSON.parse(String(form.get('turns')))).toHaveLength(2)
  })

  it('requires a learner turn in the transcript mode', () => {
    expect(() =>
      humanUploadFormData({
        mode: 'transcript',
        consent: true,
        turns: [{ speaker: 'other', text: 'só o parceiro' }],
      })
    ).toThrow('learner')
  })

  it('requires the recording and keeps the learner speaker label', () => {
    expect(() => humanUploadFormData({ mode: 'audio', consent: true })).toThrow(
      'gravação'
    )
    const file = new File([new Uint8Array([1, 2, 3])], 'call.wav', {
      type: 'audio/wav',
    })
    const form = humanUploadFormData({
      mode: 'audio',
      consent: true,
      file,
      fileName: 'call.wav',
      learnerSpeaker: 'A',
    })
    expect(form.get('file')).toBeInstanceOf(File)
    expect(form.get('learner_speaker')).toBe('A')
  })
})

describe('createHumanSession / loadHumanSession', () => {
  it('posts the multipart body and maps the created session', async () => {
    const { fetcher, calls } = fetcherFrom(() =>
      jsonResponse(HUMAN_QUEUED_WIRE, 201)
    )
    const session = await createHumanSession(fetcher, {
      mode: 'audio',
      consent: true,
      file: new File([new Uint8Array([1])], 'call.wav', { type: 'audio/wav' }),
      fileName: 'call.wav',
    })
    expect(session.status).toBe('queued')
    expect(session.mode).toBe('audio')
    expect(calls[0].url).toBe('/api/ext/human-sessions')
    expect(calls[0].init?.method).toBe('POST')
    expect(calls[0].init?.body).toBeInstanceOf(FormData)
  })

  it('surfaces a rejected upload', async () => {
    const { fetcher } = fetcherFrom(() =>
      jsonResponse({ detail: 'consent is required' }, 422)
    )
    await expect(
      createHumanSession(fetcher, {
        mode: 'form',
        consent: true,
        notes: { blocked: 'travei' },
      })
    ).rejects.toMatchObject({ status: 422, message: 'consent is required' })
  })

  it('polls one session by id', async () => {
    const { fetcher, calls } = fetcherFrom(() =>
      jsonResponse(HUMAN_PROCESSING_WIRE)
    )
    const session = await loadHumanSession(fetcher, 'human-session-1')
    expect(calls[0].url).toBe('/api/ext/human-sessions/human-session-1')
    expect(session.progress.transcribedTurns).toBe(1)
  })
})

describe('saveBlob', () => {
  it('does nothing when the DOM has no createObjectURL', async () => {
    const { saveBlob } = await import('@/features/human')
    const original = URL.createObjectURL
    // jsdom does not implement it; the guard must keep the download silent.
    Object.defineProperty(URL, 'createObjectURL', {
      value: undefined,
      configurable: true,
    })
    expect(() =>
      saveBlob({
        content: new Blob(['x']),
        filename: 'x.md',
        mediaType: 'text/markdown',
      })
    ).not.toThrow()
    Object.defineProperty(URL, 'createObjectURL', {
      value: original,
      configurable: true,
    })
    vi.restoreAllMocks()
  })
})
