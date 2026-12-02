import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { HumanScreen, mapDossier, mapHumanSession } from '@/features/human'
import { DOSSIER_WIRE, HUMAN_READY_WIRE } from './fixtures'

/**
 * Component tests of the dossier panel (ROADMAP §7 T7.5).
 *
 * The screen is driven through the real mappers with fake ports, so the tests cover
 * the view model too: a quote always shows its session/turn link, pronunciation only
 * appears when measured, every section is labelled and the download buttons only act
 * on a generated dossier.
 */

function dossierPorts(snapshot = mapDossier(DOSSIER_WIRE)) {
  const load = vi.fn(async () => snapshot)
  const download = vi.fn(async () => {})
  return { load, download }
}

function uploadPorts() {
  return {
    create: vi.fn(async () => mapHumanSession(HUMAN_READY_WIRE)),
    loadStatus: vi.fn(async () => mapHumanSession(HUMAN_READY_WIRE)),
    pollMs: 0,
  }
}

async function renderScreen(ports: {
  dossier: ReturnType<typeof dossierPorts>
  upload: ReturnType<typeof uploadPorts>
}) {
  render(
    <HumanScreen dossierPorts={ports.dossier} uploadPorts={ports.upload} />
  )
  return ports
}

describe('DossierView', () => {
  it('renders the evidence-backed dossier sections', async () => {
    await renderScreen({ dossier: dossierPorts(), upload: uploadPorts() })

    expect(await screen.findByText(/2 sessões e 3 turnos/)).toBeInTheDocument()
    expect(screen.getByText('missing_dummy_it')).toBeInTheDocument()
    expect(
      screen.getAllByText(/is very important to align/).length
    ).toBeGreaterThan(0)
    expect(screen.getAllByText(/sessão session-/).length).toBeGreaterThan(0)
    expect(
      screen.getByText(/It is very important to align the scope/)
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'ouvir' })).toHaveAttribute(
      'href',
      'https://audio.test/session-aaaaaaaa/utt-1.wav'
    )
    expect(screen.getAllByText(/timeline/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/ˈtaɪmlaɪn → taɪmˈlaɪn/).length).toBeGreaterThan(
      0
    )
    expect(screen.getByText('melhorando')).toBeInTheDocument()
    expect(
      screen.getByText('Treino dirigido · missing_dummy_it')
    ).toBeInTheDocument()
    expect(screen.getByText(/Discurso Pathways · work/)).toBeInTheDocument()
    expect(screen.getByText('Episoden 1')).toBeInTheDocument()
    expect(
      screen.getByText('Qual padrão você trataria primeiro?')
    ).toBeInTheDocument()
    expect(
      screen.getByText('a transcrição completa das sessões')
    ).toBeInTheDocument()
  })

  it('downloads the Markdown and the JSON of the generated period', async () => {
    const ports = await renderScreen({
      dossier: dossierPorts(),
      upload: uploadPorts(),
    })
    await screen.findByText(/2 sessões e 3 turnos/)

    fireEvent.click(screen.getByRole('button', { name: 'Markdown' }))
    fireEvent.click(screen.getByRole('button', { name: 'JSON' }))

    await waitFor(() => expect(ports.dossier.download).toHaveBeenCalledTimes(2))
    expect(ports.dossier.download).toHaveBeenNthCalledWith(
      1,
      '2026-W49',
      'markdown'
    )
    expect(ports.dossier.download).toHaveBeenNthCalledWith(
      2,
      '2026-W49',
      'json'
    )
  })

  it('regenerates with refresh on the "Gerar de novo" action', async () => {
    const ports = await renderScreen({
      dossier: dossierPorts(),
      upload: uploadPorts(),
    })
    await screen.findByText(/2 sessões e 3 turnos/)

    fireEvent.click(screen.getByRole('button', { name: 'Gerar de novo' }))

    await waitFor(() => expect(ports.dossier.load).toHaveBeenCalledTimes(2))
    expect(ports.dossier.load).toHaveBeenNthCalledWith(1, {})
    expect(ports.dossier.load).toHaveBeenNthCalledWith(2, { refresh: true })
  })

  it('shows a loading state while the dossier is generated', () => {
    render(
      <HumanScreen
        dossierPorts={{ load: () => new Promise(() => {}) }}
        uploadPorts={uploadPorts()}
      />
    )
    expect(screen.getByText('Gerando o dossiê da semana…')).toBeInTheDocument()
  })

  it('shows the backend error and retries', async () => {
    const load = vi
      .fn()
      .mockRejectedValueOnce(new Error('dossier indisponível agora'))
      .mockResolvedValueOnce(mapDossier(DOSSIER_WIRE))
    render(<HumanScreen dossierPorts={{ load }} uploadPorts={uploadPorts()} />)

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'dossier indisponível agora'
    )
    fireEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))
    expect(await screen.findByText(/2 sessões e 3 turnos/)).toBeInTheDocument()
  })

  it('explains an empty dossier instead of inventing findings', async () => {
    await renderScreen({
      dossier: dossierPorts(mapDossier({})),
      upload: uploadPorts(),
    })

    expect(
      await screen.findByText(
        'Sem evidência suficiente nesta janela para um dossiê.'
      )
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Markdown' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'JSON' })).toBeEnabled()
  })
})
