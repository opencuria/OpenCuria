import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { mountComposable } from './composableHost.fixtures'
import { useInterruptionNotice } from './useInterruptionNotice'

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

it('speaks of a long interruption until it is over, and of no short one', () => {
  const { result: notice, wrapper } = mountComposable(useInterruptionNotice)
  notice.setAway(true)
  vi.advanceTimersByTime(999)
  notice.setAway(false)
  vi.advanceTimersByTime(5_000)
  expect(notice.shown.value).toBe(false)

  notice.setAway(true)
  vi.advanceTimersByTime(1_000)
  expect(notice.shown.value).toBe(true)
  notice.setAway(false)
  expect(notice.shown.value).toBe(false)

  notice.setAway(true)
  wrapper.unmount()
  expect(vi.getTimerCount()).toBe(0)
})
