'use client'

import { useState } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import {
  cardEditsOf,
  cardStatusLabel,
  formatDateUtc,
  isCardActionable,
  type CardEdits,
  type ProposedCard,
} from './contract'
import { TurnAudioPlayer } from './sections'

/**
 * Cards of the session, before they enter FSRS (ROADMAP §7 T4.4).
 *
 * Every card arrives `proposed` and only the learner moves it: **aceitar**
 * (`status: active`), **editar** (fields only — it stays proposed until accepted)
 * or **descartar** (`status: archived`). The buttons are rendered from the
 * persisted status, so a reloaded report shows the decision that already happened
 * instead of offering it again.
 */

export interface CardReviewProps {
  cards: ProposedCard[]
  languageCode: string
  busyCardId: string | null
  onAccept: (card: ProposedCard) => void
  onDiscard: (card: ProposedCard) => void
  onSave: (card: ProposedCard, edits: CardEdits) => void
}

const REGISTER_FIELDS: Array<[keyof CardEdits['registers'], string]> = [
  ['casual', 'Casual'],
  ['native', 'Nativo'],
  ['formal', 'Formal'],
]

function StatusChip({ card }: { card: ProposedCard }) {
  const tone =
    card.status === 'active'
      ? 'border-fl-success/40 text-fl-success'
      : card.status === 'archived' || card.status === 'suspended'
        ? 'border-fl-border text-fl-muted-3'
        : 'border-fl-warning/40 text-fl-warning'
  return (
    <span
      className={`border px-1.5 py-0.5 font-mono text-fl-hint uppercase tracking-widest ${tone}`}
    >
      {cardStatusLabel(card.status)}
    </span>
  )
}

function ReadView({ card, languageCode }: { card: ProposedCard; languageCode: string }) {
  return (
    <div className="space-y-2">
      <p className="text-fl-caption">
        <span className="text-fl-muted-2">Pista: </span>
        <span className="text-fl-fg-2">{card.promptCue}</span>
      </p>
      <p className="text-fl-caption">
        <TargetLanguageText languageCode={languageCode} className="font-sans text-fl-fg">
          {card.targetSentence}
        </TargetLanguageText>
      </p>
      <p className="font-code text-fl-hint text-fl-muted-2">[{card.targetIpa}]</p>
      <dl className="grid gap-2 sm:grid-cols-3">
        {REGISTER_FIELDS.map(([key, label]) => (
          <div key={key}>
            <dt className="text-fl-hint text-fl-muted-2 font-mono uppercase">{label}</dt>
            <dd className="text-fl-caption">
              <TargetLanguageText languageCode={languageCode} className="font-sans">
                {card.registers[key]}
              </TargetLanguageText>
            </dd>
          </div>
        ))}
      </dl>
      {card.pbTrapTip ? (
        <p className="text-fl-caption text-fl-muted-0">
          <span className="text-fl-muted-2 font-mono text-fl-hint uppercase">Armadilha PB: </span>
          {card.pbTrapTip}
        </p>
      ) : null}
      {card.tags.length > 0 ? (
        <ul className="flex flex-wrap gap-1">
          {card.tags.map((tag) => (
            <li
              key={tag}
              className="border-fl-border text-fl-hint text-fl-muted-3 border px-1.5 py-0.5 font-mono uppercase"
            >
              {tag}
            </li>
          ))}
        </ul>
      ) : null}
      {card.audioUrl ? (
        <TurnAudioPlayer audioUrl={card.audioUrl} label="Áudio nativo do alvo" />
      ) : null}
    </div>
  )
}

function EditForm({
  card,
  busy,
  onSave,
  onCancel,
}: {
  card: ProposedCard
  busy: boolean
  onSave: (edits: CardEdits) => void
  onCancel: () => void
}) {
  const [edits, setEdits] = useState<CardEdits>(() => cardEditsOf(card))
  const [tags, setTags] = useState(() => card.tags.join(', '))
  const field = 'border-fl-border bg-fl-surface-2 w-full border px-2 py-1 text-fl-caption'
  const label = 'text-fl-hint text-fl-muted-2 font-mono uppercase'
  const id = card.id ?? 'draft'

  return (
    <form
      className="space-y-2"
      onSubmit={(event) => {
        event.preventDefault()
        onSave({
          ...edits,
          tags: tags
            .split(',')
            .map((tag) => tag.trim())
            .filter(Boolean),
        })
      }}
    >
      <div>
        <label className={label} htmlFor={`card-${id}-cue`}>
          Pista em português
        </label>
        <textarea
          id={`card-${id}-cue`}
          className={field}
          rows={2}
          value={edits.promptCue}
          onChange={(event) =>
            setEdits((previous) => ({ ...previous, promptCue: event.target.value }))
          }
        />
      </div>
      <div>
        <label className={label} htmlFor={`card-${id}-target`}>
          Frase-alvo
        </label>
        <input
          id={`card-${id}-target`}
          className={field}
          value={edits.targetSentence}
          onChange={(event) =>
            setEdits((previous) => ({ ...previous, targetSentence: event.target.value }))
          }
        />
      </div>
      <div className="grid gap-2 sm:grid-cols-3">
        {REGISTER_FIELDS.map(([key, text]) => (
          <div key={key}>
            <label className={label} htmlFor={`card-${id}-register-${key}`}>
              {text}
            </label>
            <input
              id={`card-${id}-register-${key}`}
              className={field}
              value={edits.registers[key]}
              onChange={(event) =>
                setEdits((previous) => ({
                  ...previous,
                  registers: { ...previous.registers, [key]: event.target.value },
                }))
              }
            />
          </div>
        ))}
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        <div>
          <label className={label} htmlFor={`card-${id}-ipa`}>
            IPA alvo
          </label>
          <input
            id={`card-${id}-ipa`}
            className={field}
            value={edits.targetIpa}
            onChange={(event) =>
              setEdits((previous) => ({ ...previous, targetIpa: event.target.value }))
            }
          />
        </div>
        <div>
          <label className={label} htmlFor={`card-${id}-tags`}>
            Tags (separadas por vírgula)
          </label>
          <input
            id={`card-${id}-tags`}
            className={field}
            value={tags}
            onChange={(event) => setTags(event.target.value)}
          />
        </div>
      </div>
      <div>
        <label className={label} htmlFor={`card-${id}-trap`}>
          Dica da armadilha PB
        </label>
        <textarea
          id={`card-${id}-trap`}
          className={field}
          rows={2}
          value={edits.pbTrapTip}
          onChange={(event) =>
            setEdits((previous) => ({ ...previous, pbTrapTip: event.target.value }))
          }
        />
      </div>
      <div className="flex flex-wrap gap-2">
        <button
          type="submit"
          disabled={busy}
          className="border-fl-border bg-fl-surface-2 hover:bg-fl-surface px-3 py-1 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50"
        >
          Salvar
        </button>
        <button
          type="button"
          onClick={onCancel}
          disabled={busy}
          className="border-fl-border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50"
        >
          Cancelar
        </button>
      </div>
    </form>
  )
}

function CardItem({
  card,
  index,
  languageCode,
  busy,
  onAccept,
  onDiscard,
  onSave,
}: {
  card: ProposedCard
  index: number
  languageCode: string
  busy: boolean
  onAccept: (card: ProposedCard) => void
  onDiscard: (card: ProposedCard) => void
  onSave: (card: ProposedCard, edits: CardEdits) => void
}) {
  const [editing, setEditing] = useState(false)
  const actionable = isCardActionable(card)
  const due = formatDateUtc(card.dueAt)
  const actionClass =
    'border px-3 py-1 font-mono text-fl-hint uppercase tracking-widest disabled:opacity-50'

  return (
    <li className="border-fl-border border p-3" aria-label={`Cartão ${index + 1}`}>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="text-fl-label text-fl-muted-2 font-mono uppercase tracking-widest">
          Cartão {index + 1}
        </span>
        <StatusChip card={card} />
        {card.status === 'active' && due ? (
          <span className="text-fl-hint text-fl-muted-3 font-mono uppercase">
            vence em {due}
          </span>
        ) : null}
        {card.status === 'proposed' && card.id === null ? (
          <span className="text-fl-hint text-fl-warning font-mono uppercase">sem id</span>
        ) : null}
      </div>

      {editing ? (
        <EditForm
          card={card}
          busy={busy}
          onSave={(edits) => {
            onSave(card, edits)
            setEditing(false)
          }}
          onCancel={() => setEditing(false)}
        />
      ) : (
        <>
          <ReadView card={card} languageCode={languageCode} />
          {actionable ? (
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className={`${actionClass} border-fl-border bg-fl-surface-2 hover:bg-fl-surface`}
                disabled={busy}
                onClick={() => onAccept(card)}
              >
                Aceitar
              </button>
              <button
                type="button"
                className={`${actionClass} border-fl-border hover:border-fl-border-2`}
                disabled={busy}
                onClick={() => setEditing(true)}
              >
                Editar
              </button>
              <button
                type="button"
                className={`${actionClass} border-fl-error/40 text-fl-error-fg hover:border-fl-error`}
                disabled={busy}
                onClick={() => onDiscard(card)}
              >
                Descartar
              </button>
            </div>
          ) : null}
        </>
      )}
    </li>
  )
}

export function CardReview({
  cards,
  languageCode,
  busyCardId,
  onAccept,
  onDiscard,
  onSave,
}: CardReviewProps) {
  if (cards.length === 0) return null
  return (
    <ol className="space-y-3">
      {cards.map((card, index) => (
        <CardItem
          key={card.id ?? `${card.targetSentence}:${index}`}
          card={card}
          index={index}
          languageCode={languageCode}
          busy={busyCardId === card.id}
          onAccept={onAccept}
          onDiscard={onDiscard}
          onSave={onSave}
        />
      ))}
    </ol>
  )
}

export default CardReview
