import { describe, expect, it } from 'vitest'
import {
  ratingOfAction,
  shortcutFor,
  shouldIgnoreKeyEvent,
  type KeyEventLike,
  type ReviewPhase,
} from '@/features/review/keyboard'

describe('shortcutFor', () => {
  it('records with Space only while the cue is on screen', () => {
    expect(shortcutFor(' ', 'ready')).toBe('toggle-recording')
    expect(shortcutFor(' ', 'recording')).toBe('toggle-recording')
    // A failed transcription must not trap the learner with an unusable clip.
    expect(shortcutFor(' ', 'recorded')).toBe('toggle-recording')
    expect(shortcutFor(' ', 'revealed')).toBeNull()
    expect(shortcutFor('Spacebar', 'ready')).toBe('toggle-recording')
  })

  it('evaluates with Enter and advances after the reveal', () => {
    expect(shortcutFor('Enter', 'recorded')).toBe('submit')
    expect(shortcutFor('Enter', 'revealed')).toBe('next')
    expect(shortcutFor('Enter', 'ready')).toBeNull()
    expect(shortcutFor('Enter', 'grading')).toBeNull()
  })

  it('replays the native audio with R', () => {
    expect(shortcutFor('r', 'revealed')).toBe('replay')
    expect(shortcutFor('R', 'revealed')).toBe('replay')
    expect(shortcutFor('r', 'ready')).toBeNull()
  })

  it('maps 1-4 to the rating override only after the reveal', () => {
    const phases: ReviewPhase[] = [
      'loading',
      'ready',
      'recording',
      'recorded',
      'grading',
    ]
    for (const phase of phases) {
      expect(shortcutFor('1', phase)).toBeNull()
      expect(shortcutFor('4', phase)).toBeNull()
    }
    expect(shortcutFor('1', 'revealed')).toBe('rate-1')
    expect(shortcutFor('2', 'revealed')).toBe('rate-2')
    expect(shortcutFor('3', 'revealed')).toBe('rate-3')
    expect(shortcutFor('4', 'revealed')).toBe('rate-4')
    expect(shortcutFor('5', 'revealed')).toBeNull()
    expect(shortcutFor('x', 'revealed')).toBeNull()
  })
})

describe('ratingOfAction', () => {
  it('returns the rating of the four rate actions', () => {
    expect(ratingOfAction('rate-1')).toBe(1)
    expect(ratingOfAction('rate-2')).toBe(2)
    expect(ratingOfAction('rate-3')).toBe(3)
    expect(ratingOfAction('rate-4')).toBe(4)
    expect(ratingOfAction('submit')).toBeNull()
    expect(ratingOfAction('next')).toBeNull()
  })
})

describe('shouldIgnoreKeyEvent', () => {
  function event(overrides: Partial<KeyEventLike> = {}): KeyEventLike {
    return { key: ' ', ...overrides }
  }

  it('ignores modified and repeated keys', () => {
    expect(shouldIgnoreKeyEvent(event({ ctrlKey: true }))).toBe(true)
    expect(shouldIgnoreKeyEvent(event({ metaKey: true }))).toBe(true)
    expect(shouldIgnoreKeyEvent(event({ altKey: true }))).toBe(true)
    expect(shouldIgnoreKeyEvent(event({ repeat: true }))).toBe(true)
    expect(shouldIgnoreKeyEvent(event())).toBe(false)
  })

  it('leaves keys pressed inside controls to the browser', () => {
    for (const tagName of ['BUTTON', 'INPUT', 'TEXTAREA', 'SELECT', 'A']) {
      expect(
        shouldIgnoreKeyEvent(
          event({ target: { tagName } as unknown as EventTarget })
        )
      ).toBe(true)
    }
    expect(
      shouldIgnoreKeyEvent(
        event({
          target: {
            tagName: 'DIV',
            isContentEditable: true,
          } as unknown as EventTarget,
        })
      )
    ).toBe(true)
    expect(
      shouldIgnoreKeyEvent(
        event({ target: { tagName: 'DIV' } as unknown as EventTarget })
      )
    ).toBe(false)
  })
})
