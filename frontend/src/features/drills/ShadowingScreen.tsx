'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import {
  evaluateShadowing,
  fetchShadowingExcerpts,
  prepareShadowingAudio,
  type ShadowingAudio,
  type ShadowingEvaluation,
  type ShadowingExcerpts,
  type ShadowingProtocol,
} from './api'
import { createRecorder, type RecorderPort } from './recorder'
import { useDrillSession } from './session'
import {
  DrillsCard,
  FactNote,
  GhostButton,
  PrimaryButton,
  ScoreLine,
  SessionStatusBar,
  formatScore,
  formatSeconds,
  scoreBand,
  scoreBandClass,
} from './ui'

/**
 * Shadowing screen (ROADMAP §7 T6.4, `content/protocols/shadowing.yaml`).
 *
 * One 60–90 s excerpt with the sentence captions, the T3.4 reference audio in the
 * three guided speeds and auto-repeat bounded by the protocol's 5–8 repetitions.
 * Only the last take is recorded and compared through the T5.1 CAPT path
 * (ProsodyScore + word contour); the session warns at 10 minutes and ends at 15.
 * Every sentence of the feedback is a measured fact — no praise, no isolated
 * phoneme guessing (the protocol's `feedback.avoid`).
 */

export interface ShadowingPorts {
  excerpts?: () => Promise<ShadowingExcerpts>
  audio?: (input: { excerptId?: string; text?: string }) => Promise<ShadowingAudio>
  evaluate?: (input: {
    audio: Blob
    takes: number
    excerptId?: string
    text?: string
  }) => Promise<ShadowingEvaluation>
  recorder?: () => RecorderPort
}

export interface ShadowingScreenProps {
  protocol: ShadowingProtocol
  ports?: ShadowingPorts
  initialExcerpts?: ShadowingExcerpts
  initialAudio?: ShadowingAudio
  now?: () => number
}

const SPEED_LABELS: Record<number, string> = { 0.75: '0,75x', 1: '1,0x', 1.15: '1,15x' }

function safePlay(element: HTMLAudioElement | null): void {
  try {
    const played = element?.play()
    if (played && typeof played.catch === 'function') {
      void played.catch(() => undefined)
    }
  } catch {
    // Autoplay is blocked or jsdom has no media pipeline: the control still works.
  }
}

export function ShadowingScreen({
  protocol,
  ports,
  initialExcerpts,
  initialAudio,
  now,
}: ShadowingScreenProps) {
  const [excerpts, setExcerpts] = useState<ShadowingExcerpts | null>(
    initialExcerpts ?? null
  )
  const [selectedId, setSelectedId] = useState<string>(
    initialAudio?.excerpt.id ?? initialExcerpts?.items[0]?.id ?? ''
  )
  const [audio, setAudio] = useState<ShadowingAudio | null>(initialAudio ?? null)
  const [speed, setSpeed] = useState<number>(1)
  const [autoRepeat, setAutoRepeat] = useState(true)
  const [importText, setImportText] = useState('')
  const [showImport, setShowImport] = useState(false)
  const [evaluation, setEvaluation] = useState<ShadowingEvaluation | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<'loading' | 'evaluating' | null>(null)
  const [recording, setRecording] = useState(false)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const recorderRef = useRef<RecorderPort | null>(null)

  const session = useDrillSession({
    sessionMinutes: protocol.sessionMinutes,
    maxRepetitions: protocol.repetitions.max,
    minRepetitions: protocol.repetitions.min,
    now,
  })

  const loadExcerpts = useCallback(async () => {
    const load = ports?.excerpts ?? fetchShadowingExcerpts
    try {
      const loaded = await load()
      setExcerpts(loaded)
      setSelectedId((current) => current || loaded.items[0]?.id || '')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }, [ports])

  useEffect(() => {
    if (initialExcerpts) return
    void loadExcerpts()
  }, [initialExcerpts, loadExcerpts])

  const loadAudio = useCallback(
    async (input: { excerptId?: string; text?: string }) => {
      const load = ports?.audio ?? prepareShadowingAudio
      setBusy('loading')
      setError(null)
      try {
        const prepared = await load(input)
        setAudio(prepared)
        setSpeed(1)
        setEvaluation(null)
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
      } finally {
        setBusy(null)
      }
    },
    [ports]
  )

  const loadSelected = useCallback(() => {
    if (!selectedId) return
    void loadAudio({ excerptId: selectedId })
  }, [loadAudio, selectedId])

  const loadImported = useCallback(() => {
    const text = importText.trim()
    if (!text) return
    void loadAudio({ text })
  }, [importText, loadAudio])

  const playReference = useCallback(() => {
    if (!audio || session.ended) return
    if (session.atCap) return
    session.start()
    session.registerRepetition()
    safePlay(audioRef.current)
  }, [audio, session])

  const handleEnded = useCallback(() => {
    if (!autoRepeat || session.ended || session.atCap) return
    session.registerRepetition()
    safePlay(audioRef.current)
  }, [autoRepeat, session])

  const startRecording = useCallback(async () => {
    const factory = ports?.recorder ?? createRecorder
    setError(null)
    try {
      const recorder = factory()
      recorderRef.current = recorder
      await recorder.start()
      setRecording(true)
      setEvaluation(null)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }, [ports])

  const stopAndEvaluate = useCallback(async () => {
    const recorder = recorderRef.current
    if (!recorder || !audio) return
    setRecording(false)
    setBusy('evaluating')
    setError(null)
    try {
      const take = await recorder.stop()
      const evaluate = ports?.evaluate ?? evaluateShadowing
      const result = await evaluate({
        audio: take,
        takes: Math.max(1, session.count),
        excerptId: audio.excerpt.source === 'built_in' ? audio.excerpt.id : undefined,
        text: audio.excerpt.source === 'imported' ? audio.excerpt.text : undefined,
      })
      setEvaluation(result)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      recorderRef.current = null
      setBusy(null)
    }
  }, [audio, ports, session.count])

  const resetSession = useCallback(() => {
    recorderRef.current?.cancel()
    recorderRef.current = null
    setRecording(false)
    setEvaluation(null)
    setError(null)
    session.reset()
  }, [session])

  const guideUrl = audio
    ? (audio.audio.find((clip) => clip.speed === speed) ?? audio.audio[0])?.url ??
      audio.referenceAudioUrl
    : null
  const ended = session.ended
  const canRecord = Boolean(audio) && !ended && !recording && busy !== 'evaluating'

  return (
    <div className="space-y-4">
      <DrillsCard
        title="Shadowing"
        aside={
          <span className="text-fl-muted-2 font-mono text-xs tabular-nums">
            {session.count}/{protocol.repetitions.max} repetições
          </span>
        }
      >
        <div className="space-y-3">
          <SessionStatusBar session={session} />
          <p className="text-fl-caption text-fl-muted-2 font-sans">
            Trecho de {protocol.passageSeconds[0]}–{protocol.passageSeconds[1]} s,
            repetido {protocol.repetitions.min}–{protocol.repetitions.max} vezes; a
            última tentativa é gravada e comparada com o áudio-guia.
          </p>

          <div className="flex flex-col gap-2 sm:flex-row">
            <label className="flex-1">
              <span className="text-fl-label text-fl-muted-2 mb-1 block font-mono uppercase">
                Trecho
              </span>
              <select
                value={selectedId}
                onChange={(event) => setSelectedId(event.target.value)}
                disabled={ended}
                className="border-fl-border bg-fl-surface-2 text-fl-fg min-h-11 w-full border px-3 font-sans text-sm"
              >
                {(excerpts?.items ?? []).map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.titlePt}
                  </option>
                ))}
                {initialAudio && !excerpts ? (
                  <option value={initialAudio.excerpt.id}>
                    {initialAudio.excerpt.titlePt}
                  </option>
                ) : null}
              </select>
            </label>
            <PrimaryButton onClick={loadSelected} disabled={ended || busy === 'loading'}>
              Carregar áudio-guia
            </PrimaryButton>
          </div>

          <button
            type="button"
            onClick={() => setShowImport((current) => !current)}
            className="text-fl-accent font-sans text-xs underline-offset-4 hover:underline"
            aria-expanded={showImport}
          >
            {showImport ? 'Ocultar trecho importado' : 'Importar um trecho (60–90 s)'}
          </button>
          {showImport ? (
            <div className="space-y-2">
              <textarea
                value={importText}
                onChange={(event) => setImportText(event.target.value)}
                rows={4}
                placeholder="Cole o transcrito em inglês de 60 a 90 segundos."
                className="border-fl-border bg-fl-surface-2 text-fl-fg w-full border p-2 font-sans text-sm"
              />
              <GhostButton onClick={loadImported} disabled={ended || !importText.trim()}>
                Preparar trecho importado
              </GhostButton>
            </div>
          ) : null}

          {error ? (
            <p className="text-fl-error font-sans text-sm" role="alert">
              {error}
            </p>
          ) : null}

          {audio ? (
            <div className="space-y-3">
              <h3 className="text-fl-fg font-sans text-sm font-semibold">
                {audio.excerpt.titlePt}
              </h3>
              <div className="space-y-2">
                {audio.excerpt.sentences.map((sentence) => (
                  <TargetLanguageText
                    key={sentence}
                    languageCode="en-GB"
                    as="p"
                    className="text-fl-fg-2 font-sans text-sm leading-relaxed"
                  >
                    {sentence}
                  </TargetLanguageText>
                ))}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {audio.audio.map((clip) => (
                  <GhostButton
                    key={clip.speed}
                    data-testid={`guide-speed-${clip.speed}`}
                    aria-pressed={clip.speed === speed}
                    onClick={() => setSpeed(clip.speed)}
                    disabled={ended}
                    className={clip.speed === speed ? 'border-fl-accent text-fl-fg' : ''}
                  >
                    {SPEED_LABELS[clip.speed] ?? `${clip.speed}x`}
                  </GhostButton>
                ))}
                <label className="text-fl-caption text-fl-muted-2 flex items-center gap-2 font-sans">
                  <input
                    type="checkbox"
                    checked={autoRepeat}
                    onChange={(event) => setAutoRepeat(event.target.checked)}
                    disabled={ended}
                  />
                  repetir automaticamente
                </label>
              </div>

              <audio
                ref={audioRef}
                data-testid="shadowing-reference"
                src={guideUrl ?? undefined}
                onEnded={handleEnded}
                preload="none"
                className="w-full"
                controls
              />

              <div className="flex flex-wrap items-center gap-2">
                <PrimaryButton
                  onClick={playReference}
                  disabled={ended || session.atCap}
                  data-testid="shadowing-play"
                >
                  {session.count === 0 ? 'Começar (ouvir e sombrear)' : 'Ouvir de novo'}
                </PrimaryButton>
                <span
                  className="text-fl-caption text-fl-muted-2 font-mono tabular-nums"
                  data-testid="shadowing-repetitions"
                >
                  Repetição {session.count} de {protocol.repetitions.max}
                </span>
              </div>
              {session.belowMinimum && session.count > 0 ? (
                <FactNote>
                  O protocolo pede pelo menos {protocol.repetitions.min} repetições do
                  mesmo trecho antes de gravar a última tentativa.
                </FactNote>
              ) : null}
              {session.atCap ? (
                <p
                  className="text-fl-warning font-sans text-sm"
                  data-testid="shadowing-repetition-cap"
                  role="status"
                >
                  Teto de {protocol.repetitions.max} repetições atingido: troque de
                  trecho em vez de repetir de novo.
                </p>
              ) : null}

              <div className="border-fl-border border-t pt-3">
                {recording ? (
                  <PrimaryButton
                    onClick={() => void stopAndEvaluate()}
                    data-testid="shadowing-stop"
                  >
                    Parar e comparar
                  </PrimaryButton>
                ) : (
                  <PrimaryButton
                    onClick={() => void startRecording()}
                    disabled={!canRecord}
                    data-testid="shadowing-record"
                  >
                    Gravar última tentativa
                  </PrimaryButton>
                )}
                {busy === 'evaluating' ? (
                  <span className="text-fl-muted-2 ml-3 font-mono text-xs">
                    comparando…
                  </span>
                ) : null}
              </div>

              {evaluation ? (
                <div className="space-y-3" data-testid="shadowing-evaluation">
                  <h3 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
                    Comparação com o áudio-guia
                  </h3>
                  <div className="space-y-1">
                    <ScoreLine
                      label="ProsodyScore"
                      value={formatScore(evaluation.prosodyScore)}
                    />
                    <ScoreLine
                      label="Acurácia de fala"
                      value={formatScore(evaluation.accuracyScore)}
                    />
                    <ScoreLine
                      label="Fluência"
                      value={formatScore(evaluation.fluencyScore)}
                    />
                    <ScoreLine
                      label="Duração falada"
                      value={`${formatSeconds(evaluation.rhythm.spokenSeconds)} de ${formatSeconds(
                        evaluation.rhythm.targetSeconds
                      )}`}
                    />
                    <ScoreLine
                      label="Ritmo"
                      value={
                        evaluation.rhythm.ratio === null
                          ? '—'
                          : `${evaluation.rhythm.ratio.toFixed(2).replace('.', ',')}×`
                      }
                    />
                    <ScoreLine label="Pausas" value={String(evaluation.pauses.length)} />
                  </div>
                  <ul className="flex flex-wrap gap-1" aria-label="Contorno por palavra">
                    {evaluation.contour.map((point) => {
                      const band = scoreBand(point.accuracyScore)
                      return (
                        <li
                          key={`${point.word}-${point.offsetMs}`}
                          data-testid={`contour-${point.word}`}
                          className={`border-fl-border border px-2 py-1 font-mono text-xs ${scoreBandClass(band)}`}
                        >
                          {point.word} · {formatScore(point.accuracyScore)}
                        </li>
                      )
                    })}
                  </ul>
                  <ul className="text-fl-caption text-fl-muted-2 space-y-1 font-sans">
                    {evaluation.missingBreak ? <li>Faltou pausa prevista.</li> : null}
                    {evaluation.unexpectedBreak ? <li>Pausa inesperada.</li> : null}
                    {evaluation.monotone ? <li>Contorno monótono.</li> : null}
                  </ul>
                  <FactNote>{evaluation.notePt}</FactNote>
                  <FactNote>{evaluation.scoreboardNotePt}</FactNote>
                </div>
              ) : null}
            </div>
          ) : null}

          {ended ? (
            <div className="space-y-2">
              <FactNote>
                A sessão de drills terminou no teto de {protocol.sessionMinutes[1]}{' '}
                minutos. Uma nova sessão recomeça o contador.
              </FactNote>
              <GhostButton onClick={resetSession} data-testid="shadowing-reset">
                Iniciar nova sessão
              </GhostButton>
            </div>
          ) : null}
        </div>
      </DrillsCard>
    </div>
  )
}
