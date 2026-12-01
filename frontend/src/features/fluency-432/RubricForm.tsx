'use client'

import { useState } from 'react'
import { RUBRIC_CRITERIA, SCALE, validateAssessment, type RubricCriterion } from './protocol'

/**
 * Self-assessment by rubric (canonical `self_assessment` of the protocol).
 *
 * Four criteria, 1 to 4, marked right after round 3 and *before* listening to the
 * recording. The anchors are the canonical ones: the screen asks what happened,
 * it does not congratulate the learner.
 */

export interface RubricFormProps {
  busy?: boolean
  onSubmit: (scores: Readonly<Record<string, number>>) => void
}

function criterionScore(
  scores: Readonly<Record<string, number>>,
  criterion: RubricCriterion
): number | null {
  const value = scores[criterion.id]
  return Number.isInteger(value) && value >= 1 && value <= 4 ? value : null
}

export function RubricForm({ busy = false, onSubmit }: RubricFormProps) {
  const [scores, setScores] = useState<Record<string, number>>({})
  const [error, setError] = useState<string | null>(null)

  function submit() {
    const invalid = validateAssessment(scores)
    if (invalid) {
      setError(invalid)
      return
    }
    setError(null)
    onSubmit(scores)
  }

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault()
        submit()
      }}
      aria-label="Autoavaliação por rubrica"
    >
      <p className="text-fl-caption text-fl-muted-2">
        Marque de 1 a 4 em cada critério agora, antes de ouvir a gravação. Só re marque se a nota
        mudar de faixa depois de ouvir.
      </p>
      {RUBRIC_CRITERIA.map((criterion) => (
        <fieldset key={criterion.id} className="border-fl-border space-y-2 border-t pt-3">
          <legend className="text-fl-caption text-fl-fg-2 font-medium">{criterion.labelPt}</legend>
          <div className="flex flex-wrap gap-2">
            {SCALE.map((value) => (
              <label
                key={value}
                className={`border-fl-border text-fl-caption flex cursor-pointer items-center gap-1 border px-2 py-1 ${
                  criterionScore(scores, criterion) === value
                    ? 'bg-fl-accent text-fl-accent-fg'
                    : 'text-fl-fg-2'
                }`}
              >
                <input
                  type="radio"
                  name={criterion.id}
                  value={value}
                  checked={criterionScore(scores, criterion) === value}
                  onChange={() =>
                    setScores((previous) => ({ ...previous, [criterion.id]: value }))
                  }
                  className="sr-only"
                />
                <span className="font-code">{value}</span>
              </label>
            ))}
          </div>
          <p className="text-fl-hint text-fl-muted-3">{criterion.anchorLowPt}</p>
          <p className="text-fl-hint text-fl-muted-3">{criterion.anchorHighPt}</p>
        </fieldset>
      ))}
      {error ? (
        <p role="alert" className="text-fl-caption text-fl-error-fg">
          {error}
        </p>
      ) : null}
      <button
        type="submit"
        disabled={busy}
        className="bg-fl-accent text-fl-accent-fg text-fl-caption px-4 py-2 disabled:opacity-50"
      >
        Encerrar a sessão
      </button>
    </form>
  )
}

export default RubricForm
