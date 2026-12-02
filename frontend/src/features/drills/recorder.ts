/**
 * Microphone recorder of the drills (ROADMAP §7 T6.4).
 *
 * A tiny wrapper over `navigator.mediaDevices` + `MediaRecorder` behind a port,
 * so the screens and their tests never depend on a real microphone. The recorded
 * take is the *last* attempt only (`recording.takes_kept: 1` of the protocol).
 */

export interface RecorderPort {
  start: () => Promise<void>
  stop: () => Promise<Blob>
  cancel: () => void
}

export class RecorderError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'RecorderError'
  }
}

export function mediaRecorderSupported(): boolean {
  return (
    typeof navigator !== 'undefined' &&
    typeof navigator.mediaDevices?.getUserMedia === 'function' &&
    typeof MediaRecorder !== 'undefined'
  )
}

export function createRecorder(): RecorderPort {
  let stream: MediaStream | null = null
  let recorder: MediaRecorder | null = null
  let chunks: BlobPart[] = []
  let pending: Promise<Blob> | null = null

  const release = () => {
    stream?.getTracks().forEach((track) => track.stop())
    stream = null
    recorder = null
    chunks = []
  }

  return {
    async start() {
      if (!mediaRecorderSupported()) {
        throw new RecorderError(
          'Microfone indisponível neste navegador: use um navegador com MediaRecorder.'
        )
      }
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      chunks = []
      recorder = new MediaRecorder(stream)
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) chunks.push(event.data)
      }
      pending = new Promise<Blob>((resolve) => {
        if (!recorder) return
        recorder.onstop = () => resolve(new Blob(chunks, { type: recorder?.mimeType || 'audio/webm' }))
      })
      recorder.start()
    },
    async stop() {
      if (!recorder || !pending) {
        throw new RecorderError('Nenhuma gravação em andamento.')
      }
      recorder.stop()
      const blob = await pending
      release()
      return blob
    },
    cancel() {
      try {
        recorder?.stop()
      } catch {
        // already stopped
      }
      release()
    },
  }
}
