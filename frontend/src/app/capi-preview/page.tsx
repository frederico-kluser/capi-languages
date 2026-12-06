import type { Metadata } from 'next'

import { CapiPreviewStage } from '@/features/capi-avatar/CapiPreviewStage'

export const metadata: Metadata = {
  title: 'Capi — pré-visualização do tutor',
  robots: { index: false, follow: false },
}

export default function CapiPreviewPage() {
  return (
    <main className="mx-auto min-h-screen w-full px-4 py-10 sm:px-6 lg:px-10">
      <CapiPreviewStage />
    </main>
  )
}

