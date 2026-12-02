import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

// The gate skips blocking on the management page, which owns the same form.
vi.mock('next/navigation', () => ({
  usePathname: () => '/settings/providers',
}))

import { ByokGate } from '@/features/providers'

describe('ByokGate on the key management page', () => {
  it('keeps the page reachable while the keys are missing', () => {
    render(
      <ByokGate ports={{ load: () => new Promise<never>(() => {}) }}>
        <div>Key management</div>
      </ByokGate>
    )

    expect(screen.getByText('Key management')).toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })
})
