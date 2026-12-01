'use client'

import type { ReactNode } from 'react'
import { TargetLanguageText } from '@/components/TargetLanguageText'
import { cn } from '@/lib/utils'
import type {
  ReportCollocation,
  ReportErrorPattern,
  ReportEvidenceLink,
  ReportFluency,
  ReportPragmaticNote,
  ReportPronunciationFinding,
} from './contract'
import { fluencyRows, formatMetric } from './contract'

/**
 * Sections of the session report (ROADMAP §4.1, §7 T4.4).
 *
 * Presentation only: every section receives already-mapped view models and calls
 * nothing. Learned-language content (quotes, corrections, target sentences,
 * registers, suggested terms) goes through `TargetLanguageText`; the Portuguese
 * explanations do not (AGENTS.md, "Visual conventions").
 *
 * The tone is deliberately flat: no praise, no score out of ten, no gamification.
 * A finding is only rendered when the synthesizer cited evidence for it.
 */

export function Section({
  title,
  subtitle,
  children,
}: {
  title: string
  subtitle?: string
  children: ReactNode
}) {
  return (
    <section className="border-fl-border border-t pt-5" aria-label={title}>
      <div className="mb-3 flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <h2 className="text-fl-label text-fl-muted-2 font-mono tracking-widest uppercase">
          {title}
        </h2>
        {subtitle ? (
          <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">{subtitle}</span>
        ) : null}
      </div>
      {children}
    </section>
  )
}

function Chip({ children, tone = 'muted' }: { children: ReactNode; tone?: 'muted' | 'warning' }) {
  return (
    <span
      className={cn(
        'border px-1.5 py-0.5 font-mono text-fl-hint uppercase tracking-widest',
        tone === 'warning'
          ? 'border-fl-warning/40 text-fl-warning'
          : 'border-fl-border text-fl-muted-2'
      )}
    >
      {children}
    </span>
  )
}

/** Audio player of one cited turn; the URL is a signed MinIO link from the API. */
export function TurnAudioPlayer({
  audioUrl,
  label,
}: {
  audioUrl: string | null
  label: string
}) {
  if (!audioUrl) {
    return <span className="text-fl-hint text-fl-muted-4">Áudio do turno indisponível</span>
  }
  return (
    // The native `<audio>` controls are the smallest accessible player: no state,
    // no SDK and no provider call — the backend already signed the URL.
    <audio controls preload="none" src={audioUrl} aria-label={label} className="h-8 w-56" />
  )
}

/**
 * The literal quote of a finding plus the player of that turn (§7 T4.4).
 *
 * `quote` is the synthesizer's citation; when the contract only cites the
 * `utterance_id` (collocations, pragmatic note, suggested words) the verbatim
 * transcript of the turn is shown instead — still literal, never paraphrased.
 */
export function EvidenceQuote({
  link,
  languageCode,
}: {
  link: ReportEvidenceLink
  languageCode: string
}) {
  const literal = link.quote ?? link.transcript
  return (
    <figure className="border-fl-border-2 border-l-2 pl-3">
      <blockquote className="text-fl-caption text-fl-fg-2">
        {literal ? (
          <TargetLanguageText languageCode={languageCode} className="font-sans">
            {literal}
          </TargetLanguageText>
        ) : (
          <span className="text-fl-muted-4 font-code text-fl-hint">
            turno {link.utteranceId}
          </span>
        )}
      </blockquote>
      <figcaption className="mt-1 flex flex-wrap items-center gap-2">
        <span className="text-fl-hint text-fl-muted-4 font-mono uppercase">Evidência</span>
        <TurnAudioPlayer audioUrl={link.audioUrl} label="Áudio do turno" />
      </figcaption>
    </figure>
  )
}

function EvidenceList({
  links,
  languageCode,
}: {
  links: ReportEvidenceLink[]
  languageCode: string
}) {
  if (links.length === 0) return null
  return (
    <div className="space-y-2">
      {links.map((link, index) => (
        <EvidenceQuote key={`${link.utteranceId}:${index}`} link={link} languageCode={languageCode} />
      ))}
    </div>
  )
}

/**
 * Strengths, only when the synthesizer brought them *with evidence* (§4.1 rule
 * "sem bajulação"): at most two, factual, each citing a turn.
 */
export function StrengthsSection({
  strengths,
  languageCode,
}: {
  strengths: Array<{ text: string; evidence: ReportEvidenceLink[] }>
  languageCode: string
}) {
  const cited = strengths.filter((statement) => statement.evidence.length > 0)
  if (cited.length === 0) return null
  return (
    <Section title="Pontos fortes com evidência">
      <ul className="space-y-3">
        {cited.map((statement, index) => (
          <li key={`${statement.text}:${index}`}>
            <p className="text-fl-caption text-fl-fg-2">{statement.text}</p>
            <div className="mt-1">
              <EvidenceList links={statement.evidence} languageCode={languageCode} />
            </div>
          </li>
        ))}
      </ul>
    </Section>
  )
}

/** Error patterns: quote + turn player, correction and the Portuguese explanation. */
export function ErrorPatternsSection({
  patterns,
  languageCode,
}: {
  patterns: ReportErrorPattern[]
  languageCode: string
}) {
  if (patterns.length === 0) return null
  return (
    <Section title="Padrões de erro" subtitle={`${patterns.length} com evidência`}>
      <ol className="space-y-3">
        {patterns.map((pattern) => (
          <li
            key={`${pattern.taxonomy}:${pattern.patternKey}`}
            className="border-fl-border border p-3"
          >
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <Chip>{pattern.taxonomy}</Chip>
              <span className="font-code text-fl-hint text-fl-muted-3">{pattern.patternKey}</span>
              <Chip>gravidade {pattern.severity}/3</Chip>
              {pattern.recurring ? <Chip tone="warning">recorrente</Chip> : null}
            </div>
            <EvidenceList links={pattern.evidence} languageCode={languageCode} />
            <p className="mt-2 text-fl-caption">
              <span className="text-fl-muted-2">Correção: </span>
              <TargetLanguageText languageCode={languageCode} className="font-sans text-fl-fg">
                {pattern.correction}
              </TargetLanguageText>
            </p>
            <p className="text-fl-caption text-fl-muted-0 mt-1">{pattern.explanationPt}</p>
          </li>
        ))}
      </ol>
    </Section>
  )
}

const REGISTER_LABELS: Array<[keyof ReportCollocation['better'], string]> = [
  ['casual', 'Casual'],
  ['native', 'Nativo'],
  ['formal', 'Formal'],
]

/** Collocations with the three registers of §4.1. */
export function CollocationsSection({
  collocations,
  languageCode,
}: {
  collocations: ReportCollocation[]
  languageCode: string
}) {
  if (collocations.length === 0) return null
  return (
    <Section title="Colocações" subtitle="três registros">
      <ol className="space-y-4">
        {collocations.map((collocation, index) => (
          <li key={`${collocation.userSaid}:${index}`} className="border-fl-border border p-3">
            <p className="text-fl-caption">
              <span className="text-fl-muted-2">Você disse: </span>
              <TargetLanguageText languageCode={languageCode} className="font-sans text-fl-fg-2">
                {collocation.userSaid}
              </TargetLanguageText>
            </p>
            <dl className="mt-2 grid gap-2 sm:grid-cols-3">
              {REGISTER_LABELS.map(([key, label]) => (
                <div key={key}>
                  <dt className="text-fl-hint text-fl-muted-2 font-mono uppercase">{label}</dt>
                  <dd className="text-fl-caption">
                    <TargetLanguageText languageCode={languageCode} className="font-sans">
                      {collocation.better[key]}
                    </TargetLanguageText>
                  </dd>
                </div>
              ))}
            </dl>
            <div className="mt-2">
              <EvidenceList links={collocation.evidence} languageCode={languageCode} />
            </div>
          </li>
        ))}
      </ol>
    </Section>
  )
}

/** Pragmatic note: situation, what went wrong, what to say instead (§4.1). */
export function PragmaticNoteSection({
  note,
  languageCode,
}: {
  note: ReportPragmaticNote | null
  languageCode: string
}) {
  if (!note) return null
  return (
    <Section title="Nota pragmática">
      <div className="border-fl-border border p-3">
        <dl className="space-y-2">
          <div>
            <dt className="text-fl-hint text-fl-muted-2 font-mono uppercase">Situação</dt>
            <dd className="text-fl-caption text-fl-fg-2">{note.situation}</dd>
          </div>
          <div>
            <dt className="text-fl-hint text-fl-muted-2 font-mono uppercase">O que passou</dt>
            <dd className="text-fl-caption text-fl-fg-2">{note.issue}</dd>
          </div>
          <div>
            <dt className="text-fl-hint text-fl-muted-2 font-mono uppercase">Alternativa</dt>
            <dd className="text-fl-caption text-fl-fg-2">{note.suggestion}</dd>
          </div>
        </dl>
        <div className="mt-2">
          <EvidenceList links={note.evidence} languageCode={languageCode} />
        </div>
      </div>
    </Section>
  )
}

/** Pronunciation findings — only rendered with acoustic evidence (§4.1 rule). */
export function PronunciationSection({
  findings,
}: {
  findings: ReportPronunciationFinding[]
}) {
  if (findings.length === 0) return null
  return (
    <Section title="Pronúncia" subtitle="evidência acústica">
      <ul className="space-y-2">
        {findings.map((finding, index) => (
          <li
            key={`${finding.word}:${finding.utteranceId}:${index}`}
            className="border-fl-border flex flex-wrap items-center gap-2 border p-2"
          >
            <span className="font-code text-fl-caption text-fl-fg">{finding.word}</span>
            <span className="font-code text-fl-hint text-fl-muted-2">
              esperado [{finding.expectedIpa}] · ouvido [{finding.heardIpa}]
            </span>
            <Chip>{finding.taxonomy}</Chip>
            <Chip>{finding.source}</Chip>
            <span className="text-fl-hint text-fl-muted-2 font-mono uppercase">
              nota {formatMetric(finding.score)}
            </span>
            <TurnAudioPlayer
              audioUrl={finding.audioUrl}
              label={`Áudio de ${finding.word}`}
            />
          </li>
        ))}
      </ul>
    </Section>
  )
}

/** The four fluency metrics of §4.1. */
export function FluencySection({ fluency }: { fluency: ReportFluency }) {
  return (
    <Section title="Fluência" subtitle="métricas medidas">
      <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {fluencyRows(fluency).map((row) => (
          <div key={row.key} className="border-fl-border border p-2">
            <dt className="text-fl-hint text-fl-muted-2 font-mono uppercase">{row.label}</dt>
            <dd className="font-code text-fl-fg text-base">{row.value}</dd>
          </div>
        ))}
      </dl>
    </Section>
  )
}

/** Targets of the next session (pattern keys or card ids, §4.1). */
export function NextFocusSection({ focus }: { focus: string[] }) {
  if (focus.length === 0) return null
  return (
    <Section title="Foco da próxima sessão">
      <ul className="flex flex-wrap gap-2">
        {focus.map((item) => (
          <li key={item}>
            <span className="border-fl-border text-fl-caption text-fl-muted-0 border px-2 py-1 font-code">
              {item}
            </span>
          </li>
        ))}
      </ul>
    </Section>
  )
}
