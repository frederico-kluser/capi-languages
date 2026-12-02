'use client'

import { DossierView } from './DossierView'
import { HumanUploadForm } from './HumanUploadForm'
import { useDossier, type DossierPorts } from './useDossier'
import { useHumanUpload, type HumanUploadPorts } from './useHumanUpload'

/**
 * Human-tutor screen (ROADMAP §7 T7.5).
 *
 * Two panels, both mobile-first:
 * * the dossier the learner takes to the human tutor (generated once per period and
 *   downloadable as Markdown/JSON);
 * * the upload of the human conversation that feeds the same insight pipeline
 *   (post-session form, pasted transcript or diarised recording).
 *
 * The route `src/app/(app)/human/page.tsx` is the additive integration seam: it only
 * mounts this screen, so no other feature (in particular T4.4's Today) changes.
 */

export interface HumanScreenProps {
  dossierPorts?: DossierPorts
  uploadPorts?: HumanUploadPorts
}

export function HumanScreen({ dossierPorts, uploadPorts }: HumanScreenProps) {
  const dossier = useDossier(dossierPorts)
  const upload = useHumanUpload(uploadPorts)

  return (
    <main className="mx-auto w-full max-w-3xl space-y-4 p-4 sm:p-6">
      <header className="space-y-1">
        <h1 className="text-fl-fg text-fl-caption font-mono tracking-widest uppercase">
          Tutor humano
        </h1>
        <p className="text-fl-caption text-fl-muted-2">
          Dossiê baseado em evidência para levar à aula e conversa humana no
          mesmo ciclo de insights.
        </p>
      </header>
      <DossierView controller={dossier} />
      <HumanUploadForm controller={upload} />
    </main>
  )
}

export default HumanScreen
