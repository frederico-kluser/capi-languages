'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import {
  evaluateProduction,
  fetchMinimalPairs,
  type MinimalPair,
  type MinimalPairsPage,
  type ProductionDrill,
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
 * Minimal-pairs screen (ROADMAP §7 T6.4, `content/drills/minimal_pairs_pb.yaml`).
 *
 * Two steps, in the order the canonical file declares: **ABX perception** over
 * the ≥ 4 voices/sotaques of the T3.4 `tts_hvpt` clips, then **production** of
 * the target word graded by the T5.1 CAPT path. The feedback is immediate and
 * factual — correct/incorrect, reaction time, expected vs heard IPA and the
 * pair's `trap_pt` — never praise. The production grade is indicative and never
 * reaches the global error scoreboard or the FSRS.
 */

export interface MinimalPairsPorts {
  pairs?: (limit?: number) => Promise<MinimalPairsPage>
  production?: (pairId: string, audio: Blob) => Promise<ProductionDrill>
  recorder?: () => RecorderPort
  play?: (url: string) => void
  random?: () => number
  now?: () => number
}

export interface MinimalPairsScreenProps {
  sessionMinutes: [number, number]
  ports?: MinimalPairsPorts
  initialPage?: MinimalPairsPage
}

type Side = 'a' | 'b'

interface AbxTarget {
  side: Side
  url: string
  voice: string
  accent: string
}

function defaultPlay(url: string): void {
  try {
    const audio = new Audio(url)
    void audio.play().catch(() => undefined)
  } catch {
    // jsdom/blocked autoplay: the control still reports the state.
  }
}

export function MinimalPairsScreen({
  sessionMinutes,
  ports,
  initialPage,
}: MinimalPairsScreenProps) {
  const [page, setPage] = useState<MinimalPairsPage | null>(initialPage ?? null)
  const [index, setIndex] = useState(0)
  const [target, setTarget] = useState<AbxTarget | null>(null)
  const [guess, setGuess] = useState<Side | null>(null)
  const [reactionMs, setReactionMs] = useState<number | null>(null)
  const [playedAt, setPlayedAt] = useState<number | null>(null)
  const [production, setProduction] = useState<ProductionDrill | null>(null)
  const [recording, setRecording] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const recorderRef = useRef<RecorderPort | null>(null)

  const clock = ports?.now ?? Date.now
  const random = ports?.random ?? Math.random
  const session = useDrillSession({
    sessionMinutes,
    maxRepetitions: Number.MAX_SAFE_INTEGER,
    now: ports?.now,
  })

  const pairs = useMemo(
    () => (page?.items ?? []).filter((item) => item.perception),
    [page]
  )
  const pair: MinimalPair | null = pairs[index] ?? null

  const load = useCallback(async () => {
    const fetchPairs = ports?.pairs ?? fetchMinimalPairs
    try {
      setPage(await fetchPairs())
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }, [ports])

  useEffect(() => {
    if (initialPage) return
    void load()
  }, [initialPage, load])

  const playX = useCallback(() => {
    if (!pair || !pair.audioReady || session.ended) return
    session.start()
    const side: Side = random() < 0.5 ? 'a' : 'b'
    const clips = side === 'a' ? pair.audioA : pair.audioB
    if (!clips.length) return
    const clip = clips[Math.min(clips.length - 1, Math.floor(random() * clips.length))]
    setTarget({ side, url: clip.url, voice: clip.voice, accent: clip.accent })
    setGuess(null)
    setReactionMs(null)
    setProduction(null)
    setPlayedAt(clock())
    const play = ports?.play ?? defaultPlay
    play(clip.url)
  }, [clock, pair, ports, random, session])

  const answer = useCallback(
    (side: Side) => {
      if (!target || guess !== null) return
      setGuess(side)
      setReactionMs(playedAt === null ? null : Math.max(0, clock() - playedAt))
    },
    [clock, guess, playedAt, target]
  )

  const next = useCallback(() => {
    setIndex((current) => (pairs.length ? (current + 1) % pairs.length : 0))
    setTarget(null)
    setGuess(null)
    setReactionMs(null)
    setProduction(null)
    setError(null)
  }, [pairs.length])

  const startRecording = useCallback(async () => {
    const factory = ports?.recorder ?? createRecorder
    setError(null)
    try {
      const recorder = factory()
      await recorder.start()
      setRecording(true)
      setProduction(null)
      recorderRef.current = recorder
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }, [ports])

  const finishRecording = useCallback(async () => {
    const recorder = recorderRef.current
    if (!recorder || !pair) return
    setRecording(false)
    setBusy(true)
    setError(null)
    try {
      const take = await recorder.stop()
      const grade = ports?.production ?? evaluateProduction
      setProduction(await grade(pair.id, take))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      recorderRef.current = null
      setBusy(false)
    }
  }, [pair, ports])

  const correct = guess !== null && target !== null ? guess === target.side : null

  return (
    <div className="space-y-4">
      <DrillsCard
        title="Pares mínimos (HVPT)"
        aside={
          <span className="text-fl-muted-2 font-mono text-xs tabular-nums">
            {pairs.length ? index + 1 : 0}/{pairs.length}
          </span>
        }
      >
        <div className="space-y-3">
          <SessionStatusBar session={session} />
          {page ? (
            <p className="text-fl-caption text-fl-muted-2 font-sans">
              {page.count} pares na página, priorizados pela família mais fraca
              ({page.prioritizedBy[0]?.label ?? '—'}); cada palavra tem ≥{' '}
              {page.voicesMin} vozes/sotaques.
            </p>
          ) : null}
          {page?.noticePt ? (
            <p className="text-fl-warning font-sans text-sm" role="status">
              {page.noticePt}
            </p>
          ) : null}
          {error ? (
            <p className="text-fl-error font-sans text-sm" role="alert">
              {error}
            </p>
          ) : null}

          {pair ? (
            <div className="space-y-4">
              <div className="border-fl-border bg-fl-surface-2 border p-4">
                <h3 className="text-fl-label text-fl-muted-2 mb-2 font-mono tracking-widest uppercase">
                  Percepção ABX
                </h3>
                {pair.audioReady ? (
                  <>
                    <PrimaryButton
                      onClick={playX}
                      disabled={session.ended || busy}
                      data-testid="abx-play"
                    >
                      {playedAt === null ? 'Ouvir X' : 'Ouvir X de novo'}
                    </PrimaryButton>
                    {playedAt !== null ? (
                      <p
                        className="text-fl-caption text-fl-muted-2 mt-2 font-mono text-xs"
                        data-testid="abx-played"
                      >
                        X tocado com a voz {target?.voice} · sotaque {target?.accent}
                      </p>
                    ) : null}
                    <div className="mt-3 flex gap-2">
                      {(['a', 'b'] as const).map((side) => {
                        const word = side === 'a' ? pair.a : pair.b
                        return (
                          <GhostButton
                            key={side}
                            data-testid={`abx-answer-${side}`}
                            onClick={() => answer(side)}
                            disabled={playedAt === null || guess !== null || session.ended}
                            className={
                              guess === side ? 'border-fl-accent text-fl-fg' : ''
                            }
                          >
                            {side.toUpperCase()}: {word.word}
                          </GhostButton>
                        )
                      })}
                    </div>
                    {correct !== null ? (
                      <div className="mt-3 space-y-2" data-testid="abx-feedback">
                        <p
                          className={`font-mono text-sm ${correct ? 'text-fl-success' : 'text-fl-error'}`}
                        >
                          {correct ? 'Correto' : 'Incorreto'} · X era{' '}
                          {target?.side.toUpperCase()}:{' '}
                          {target?.side === 'a' ? pair.a.word : pair.b.word}
                        </p>
                        <p className="text-fl-caption text-fl-muted-2 font-mono">
                          Tempo de reação: {formatSeconds(
                            reactionMs === null ? null : reactionMs / 1000
                          )}
                        </p>
                        <div className="text-fl-caption text-fl-muted-2 flex flex-wrap gap-3 font-mono">
                          <span>
                            A {pair.a.word} {pair.a.ipa}
                          </span>
                          <span>
                            B {pair.b.word} {pair.b.ipa}
                          </span>
                        </div>
                        <FactNote>{pair.trapPt}</FactNote>
                      </div>
                    ) : null}
                  </>
                ) : (
                  <FactNote>
                    Áudio HVPT insuficiente para o ABX deste par; a produção continua
                    disponível.
                  </FactNote>
                )}
              </div>

              <div className="border-fl-border border p-4">
                <h3 className="text-fl-label text-fl-muted-2 mb-2 font-mono tracking-widest uppercase">
                  Produção
                </h3>
                <p className="text-fl-caption text-fl-muted-2 mb-3 font-sans">
                  Fale a palavra-alvo{' '}
                  <TargetLanguageText languageCode="en-GB" as="span" className="text-fl-fg">
                    {pair.a.word} {pair.a.ipa}
                  </TargetLanguageText>{' '}
                  — a nota do CAPT é indicativa.
                </p>
                {recording ? (
                  <PrimaryButton
                    onClick={() => void finishRecording()}
                    data-testid="production-stop"
                  >
                    Parar e avaliar
                  </PrimaryButton>
                ) : (
                  <PrimaryButton
                    onClick={() => void startRecording()}
                    disabled={session.ended || busy}
                    data-testid="production-record"
                  >
                    Gravar produção
                  </PrimaryButton>
                )}
                {busy ? (
                  <span className="text-fl-muted-2 ml-3 font-mono text-xs">
                    avaliando…
                  </span>
                ) : null}
                {production ? (
                  <div className="mt-3 space-y-2" data-testid="production-feedback">
                    <ScoreLine
                      label="Acurácia da palavra"
                      value={formatScore(production.accuracyScore)}
                    />
                    <ScoreLine
                      label="Pronúncia (indicativa)"
                      value={formatScore(production.pronScore)}
                    />
                    <ScoreLine label="IPA esperado" value={production.expectedIpa} />
                    <ScoreLine label="IPA ouvido" value={production.heardIpa ?? '—'} />
                    <ul className="flex flex-wrap gap-1" aria-label="Fonemas avaliados">
                      {production.phonemes.map((phoneme, phonemeIndex) => (
                        <li
                          key={`${phoneme.phoneme}-${phonemeIndex}`}
                          className={`border-fl-border border px-2 py-1 font-mono text-xs ${scoreBandClass(
                            scoreBand(phoneme.score)
                          )}`}
                        >
                          {phoneme.phoneme} {formatScore(phoneme.score)}
                          {phoneme.heard ? ` → /${phoneme.heard}/` : ''}
                        </li>
                      ))}
                    </ul>
                    {production.deviations.map((deviation) => (
                      <p
                        key={`${deviation.word}-${deviation.rule}`}
                        className="text-fl-caption text-fl-muted-2 font-mono text-xs"
                      >
                        {deviation.taxonomy}: {deviation.expectedIpa} →{' '}
                        {deviation.heardIpa} · {deviation.rule}
                      </p>
                    ))}
                    <FactNote>{production.notePt}</FactNote>
                    <FactNote>{production.scoreboardNotePt}</FactNote>
                  </div>
                ) : null}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <GhostButton onClick={next} disabled={pairs.length < 2 || session.ended}>
                  Próximo par
                </GhostButton>
                {session.ended ? (
                  <span className="text-fl-error font-mono text-xs" role="status">
                    Sessão encerrada no teto de duração.
                  </span>
                ) : null}
              </div>
            </div>
          ) : (
            <p className="text-fl-muted-2 font-mono text-sm">
              Nenhum par de percepção disponível agora.
            </p>
          )}
        </div>
      </DrillsCard>
    </div>
  )
}
