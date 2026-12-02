import { describe, expect, it } from 'vitest'
import {
  EXT_PROGRESS_CSV_PATH,
  EXT_PROGRESS_PATH,
  ProgressApiError,
  csvHref,
  downloadCsv,
  loadProgress,
} from '@/features/progress/api'
import type { Fetcher } from '@/features/progress/api'
import { WIRE_PROGRESS } from './fixtures'

/** Tests of the typed client of `GET /progress` (ROADMAP §7 T8.2, §3.7). */

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('loadProgress', () => {
  it('loads and maps the panel payload', async () => {
    const urls: string[] = []
    const fetcher: Fetcher = (url) => {
      urls.push(url)
      return Promise.resolve(jsonResponse(WIRE_PROGRESS))
    }
    const view = await loadProgress(4, fetcher)
    expect(urls).toEqual([`${EXT_PROGRESS_PATH}?weeks=4`])
    expect(view.window.weeks).toBe(2)
    expect(view.latestWeek?.cefr.pron).toBe('C1')
  })

  it('uses the backend default window without a query', async () => {
    const urls: string[] = []
    const fetcher: Fetcher = (url) => {
      urls.push(url)
      return Promise.resolve(jsonResponse(WIRE_PROGRESS))
    }
    await loadProgress(undefined, fetcher)
    expect(urls).toEqual([EXT_PROGRESS_PATH])
  })

  it('degrades a not-mounted route to an explicit message', async () => {
    const fetcher: Fetcher = () =>
      Promise.resolve(new Response('', { status: 501, statusText: 'Not Implemented' }))
    await expect(loadProgress(undefined, fetcher)).rejects.toBeInstanceOf(ProgressApiError)
    await expect(loadProgress(undefined, fetcher)).rejects.toThrow(/não disponível/)
  })

  it('surfaces the backend detail of a failure', async () => {
    const fetcher: Fetcher = () =>
      Promise.resolve(jsonResponse({ detail: 'invalid weeks' }, 422))
    await expect(loadProgress(0, fetcher)).rejects.toMatchObject({
      message: 'invalid weeks',
      status: 422,
    })
  })
})

describe('CSV export', () => {
  it('exposes the canonical path of the series', () => {
    expect(csvHref()).toBe(EXT_PROGRESS_CSV_PATH)
    expect(EXT_PROGRESS_CSV_PATH).toBe('/api/ext/progress/cefr.csv')
  })

  it('downloads the CSV text', async () => {
    const fetcher: Fetcher = () =>
      Promise.resolve(new Response('week_start,source\n2026-11-23,rubric\n', { status: 200 }))
    await expect(downloadCsv(fetcher)).resolves.toContain('week_start,source')
  })

  it('rejects a failed download', async () => {
    const fetcher: Fetcher = () =>
      Promise.resolve(new Response('', { status: 500, statusText: 'Server Error' }))
    await expect(downloadCsv(fetcher)).rejects.toBeInstanceOf(ProgressApiError)
  })
})
