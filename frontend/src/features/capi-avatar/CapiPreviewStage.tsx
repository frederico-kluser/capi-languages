'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import type { CharacterId } from 'capi-animation-engine/contracts/character'

import { CapiAvatar } from './CapiAvatar'

const SAMPLE_SRC = '/capi/demo/capi-hello.m4a'

const CHARACTERS: { id: CharacterId; label: string }[] = [
  { id: 'capybara', label: 'Capivara (Capi)' },
  { id: 'anchor', label: 'Âncora' },
  { id: 'dog', label: 'Cachorro' },
  { id: 'cat', label: 'Gato' },
  { id: 'lion', label: 'Leão' },
  { id: 'einstein', label: 'Einstein' },
]

const OUTFITS = ['mundodev', 'casual', 'streamer', 'tech', 'scientist'] as const
type OutfitPreset = (typeof OUTFITS)[number]

/**
 * Preview of the Capi tutor mouth (Capi Languages).
 *
 * Three audio sources exercise the same live pipeline: the bundled TTS sample,
 * the microphone (real-time, never recorded) and a local audio file. The mouth
 * is classified from the audio at 30 fps; the body follows seeded acting plans.
 */
export function CapiPreviewStage() {
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const [source, setSource] = useState<HTMLMediaElement | MediaStream | null>(null)
  const [mode, setMode] = useState<'idle' | 'sample' | 'mic' | 'file'>('idle')
  const [character, setCharacter] = useState<CharacterId>('capybara')
  const [outfit, setOutfit] = useState<OutfitPreset>('mundodev')
  const [error, setError] = useState<string | null>(null)
  const micStreamRef = useRef<MediaStream | null>(null)

  const stopMic = useCallback(() => {
    micStreamRef.current?.getTracks().forEach((track) => track.stop())
    micStreamRef.current = null
  }, [])

  useEffect(() => () => stopMic(), [stopMic])

  const playSample = useCallback(async () => {
    const audio = audioRef.current
    if (!audio) return
    setError(null)
    setMode('sample')
    audio.src = SAMPLE_SRC
    setSource(audio)
    try {
      await audio.play()
    } catch {
      setError('O browser bloqueou a reprodução. Clique outra vez em “Tocar amostra”.')
    }
  }, [])

  const startMic = useCallback(async () => {
    setError(null)
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      micStreamRef.current = stream
      setMode('mic')
      setSource(stream)
    } catch {
      setError('Microfone indisponível. Autorize o microfone neste browser e tente de novo.')
    }
  }, [])

  const stopAll = useCallback(() => {
    audioRef.current?.pause()
    stopMic()
    setSource(null)
    setMode('idle')
  }, [stopMic])

  const playFile = useCallback(
    async (file: File) => {
      const audio = audioRef.current
      if (!audio) return
      setError(null)
      stopMic()
      audio.src = URL.createObjectURL(file)
      setMode('file')
      setSource(audio)
      try {
        await audio.play()
      } catch {
        setError('Não foi possível tocar o ficheiro escolhido.')
      }
    },
    [stopMic],
  )

  useEffect(() => {
    // Deep-link used by the automated visual check: `?autoplay=1` starts the
    // bundled sample after mount (Chrome needs --autoplay-policy for headless).
    if (new URLSearchParams(window.location.search).get('autoplay') === '1') {
      void playSample()
    }
  }, [playSample])

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-6">
      <div className="flex flex-col gap-2">
        <h1 className="font-mono text-fl-caption text-fl-muted-2 tracking-widest uppercase">
          Capi Languages · pré-visualização do tutor
        </h1>
        <p className="text-fl-fg-2 max-w-2xl text-base leading-relaxed">
          A boca da Capi é calculada em tempo real a partir do áudio (30 fps, sem chamadas de rede). O
          corpo segue um único plano de gestos com semente — transições suaves, sem trocar de animação a
          cada palavra.
        </p>
      </div>

      <div className="grid gap-6 md:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="border-fl-border bg-fl-surface-2 flex flex-col gap-3 border p-4">
          <div className="aspect-[5/4] w-full">
            <CapiAvatar
              source={source}
              character={character}
              outfit={{ preset: outfit }}
              className="h-full w-full"
              showStatus
            />
          </div>
          <audio
            ref={audioRef}
            data-testid="capi-preview-audio"
            className="w-full"
            controls
            preload="none"
            onPlay={() => setSource(audioRef.current)}
            onPause={() => {
              if (mode === 'mic') return
            }}
          />
        </div>

        <div className="flex flex-col gap-4">
          <section className="border-fl-border bg-fl-surface border p-4">
            <h2 className="font-mono text-fl-caption text-fl-muted-2 tracking-widest uppercase">
              Fonte de áudio
            </h2>
            <div className="mt-3 flex flex-col gap-2">
              <button
                type="button"
                onClick={playSample}
                className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-12 border px-4 py-3 font-mono text-xs tracking-widest uppercase"
              >
                Tocar amostra (7 s)
              </button>
              <button
                type="button"
                onClick={startMic}
                className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-12 border px-4 py-3 font-mono text-xs tracking-widest uppercase"
              >
                Falar no microfone
              </button>
              <label className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface flex min-h-12 cursor-pointer items-center justify-center border px-4 py-3 text-center font-mono text-xs tracking-widest uppercase">
                Carregar ficheiro
                <input
                  type="file"
                  accept="audio/*"
                  className="hidden"
                  onChange={(event) => {
                    const file = event.target.files?.[0]
                    if (file) void playFile(file)
                  }}
                />
              </label>
              <button
                type="button"
                onClick={stopAll}
                className="border-fl-border text-fl-muted-2 hover:text-fl-fg min-h-12 border px-4 py-3 font-mono text-xs tracking-widest uppercase"
              >
                Parar
              </button>
              {error ? <p className="text-fl-error text-sm leading-relaxed">{error}</p> : null}
              {mode === 'mic' ? (
                <p className="text-fl-caption text-fl-muted-2">
                  Microfone ativo — o áudio não sai deste browser nem é gravado.
                </p>
              ) : null}
            </div>
          </section>

          <section className="border-fl-border bg-fl-surface border p-4">
            <h2 className="font-mono text-fl-caption text-fl-muted-2 tracking-widest uppercase">
              Personagem
            </h2>
            <div className="mt-3 grid grid-cols-2 gap-2">
              {CHARACTERS.map((option) => (
                <button
                  key={option.id}
                  type="button"
                  onClick={() => setCharacter(option.id)}
                  aria-pressed={character === option.id}
                  className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-10 border px-3 py-2 text-left font-mono text-[0.65rem] tracking-wider uppercase aria-pressed:border-fl-fg"
                >
                  {option.label}
                </button>
              ))}
            </div>
            <h3 className="font-mono text-fl-caption text-fl-muted-2 mt-4 tracking-widest uppercase">
              Visual
            </h3>
            <div className="mt-3 flex flex-wrap gap-2">
              {OUTFITS.map((option) => (
                <button
                  key={option}
                  type="button"
                  onClick={() => setOutfit(option)}
                  aria-pressed={outfit === option}
                  className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface min-h-9 border px-3 py-1 font-mono text-[0.65rem] tracking-wider uppercase aria-pressed:border-fl-fg"
                >
                  {option}
                </button>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  )
}
