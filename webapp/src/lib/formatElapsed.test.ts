import { describe, expect, it } from 'vitest'

import { elapsedMs, formatElapsed } from '@opencuria/chat-core/formatElapsed'

describe('formatElapsed', () => {

  it('formats hours, minutes, and seconds', () => {
    expect(formatElapsed(3600_000 + 5 * 60_000 + 11_000)).toBe('1h 5m 11s')
  })
})

describe('elapsedMs', () => {

  it('returns null when a timestamp is missing', () => {
    expect(elapsedMs('2026-03-29T10:00:00.000Z', null)).toBeNull()
    expect(elapsedMs(undefined, '2026-03-29T10:00:00.000Z')).toBeNull()
  })
})
