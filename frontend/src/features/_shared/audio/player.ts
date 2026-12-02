/**
 * Single-slot audio player of the shared audio primitives (ROADMAP T6.1, §6.3).
 *
 * The studio plays one guide clip at a time — 0,75x / 1,0x / 1,15x of the same
 * sentence — so a second press must replace the first one instead of stacking
 * two voices. The player is a tiny framework-free state machine around an
 * `<audio>` element: `play(url)` pauses whatever was playing, starts the new clip
 * and notifies the screen through {@link PlayerPorts.onStateChange}; `stop()`
 * silences it.
 *
 * Audio elements are created through {@link PlayerPorts}, so the tests drive the
 * player with fakes and no browser autoplay policy is involved.
 */

export interface AudioElementLike {
  play(): Promise<void> | void
  pause(): void
  addEventListener?(type: 'ended' | 'error', listener: () => void): void
  removeEventListener?(type: 'ended' | 'error', listener: () => void): void
}

export interface PlayerState {
  /** URL of the clip that is playing right now, `null` when silent. */
  url: string | null
  playing: boolean
}

export interface PlayerPorts {
  createAudio?: (url: string) => AudioElementLike
  onStateChange?: (state: PlayerState) => void
  onError?: (url: string, error: unknown) => void
}

function defaultCreateAudio(url: string): AudioElementLike {
  const Ctor = (globalThis as { Audio?: new (src: string) => AudioElementLike })
    .Audio
  if (!Ctor) throw new Error('Este navegador não expõe o elemento de áudio')
  return new Ctor(url)
}

export class SingleAudioPlayer {
  private readonly ports: PlayerPorts
  private audio: AudioElementLike | null = null
  private currentUrl: string | null = null
  private state: PlayerState = { url: null, playing: false }

  constructor(ports: PlayerPorts = {}) {
    this.ports = {
      createAudio: ports.createAudio ?? defaultCreateAudio,
      onStateChange: ports.onStateChange,
      onError: ports.onError,
    }
  }

  get current(): PlayerState {
    return this.state
  }

  /** Play one clip, replacing the previous one; `false` when playback is refused. */
  async play(url: string): Promise<boolean> {
    if (this.currentUrl === url && this.state.playing) {
      this.stop()
      return true
    }
    this.detach()
    let audio: AudioElementLike
    try {
      audio = this.ports.createAudio!(url)
    } catch (error) {
      this.ports.onError?.(url, error)
      this.emit({ url: null, playing: false })
      return false
    }
    this.audio = audio
    this.currentUrl = url
    audio.addEventListener?.('ended', this.handleEnded)
    audio.addEventListener?.('error', this.handleError)
    try {
      await audio.play()
    } catch (error) {
      this.ports.onError?.(url, error)
      this.detach()
      this.emit({ url: null, playing: false })
      return false
    }
    this.emit({ url, playing: true })
    return true
  }

  /** Pause the current clip and forget it. */
  stop(): void {
    const audio = this.audio
    this.detach()
    if (audio) {
      try {
        audio.pause()
      } catch {
        // A closed element is already silent.
      }
    }
    this.emit({ url: null, playing: false })
  }

  /** Play the clip when silent and stop it when it is the one playing. */
  async toggle(url: string): Promise<boolean> {
    if (this.currentUrl === url && this.state.playing) {
      this.stop()
      return false
    }
    return this.play(url)
  }

  private detach(): void {
    const audio = this.audio
    if (audio) {
      audio.removeEventListener?.('ended', this.handleEnded)
      audio.removeEventListener?.('error', this.handleError)
      try {
        audio.pause()
      } catch {
        // Already silent.
      }
    }
    this.audio = null
    this.currentUrl = null
  }

  private readonly handleEnded = (): void => {
    this.audio = null
    this.currentUrl = null
    this.emit({ url: null, playing: false })
  }

  private readonly handleError = (): void => {
    const failed = this.currentUrl ?? ''
    this.audio = null
    this.currentUrl = null
    if (failed) this.ports.onError?.(failed, new Error('a reprodução falhou'))
    this.emit({ url: null, playing: false })
  }

  private emit(state: PlayerState): void {
    this.state = state
    this.ports.onStateChange?.(state)
  }
}
