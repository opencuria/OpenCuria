import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ComposerContextRing from './ComposerContextRing.vue'

const CIRCUMFERENCE = 2 * Math.PI * 6

function mountRing(percent: number, known = true) {
  return mount(ComposerContextRing, { props: { percent, known } })
}

function offset(wrapper: ReturnType<typeof mountRing>): number {
  return Number(wrapper.findAll('circle')[1]?.attributes('stroke-dashoffset'))
}

describe('ComposerContextRing', () => {
  it('fills the ring by the share of the context window in use', () => {
    expect(offset(mountRing(0))).toBeCloseTo(CIRCUMFERENCE)
    expect(offset(mountRing(25))).toBeCloseTo(CIRCUMFERENCE * 0.75)
    expect(offset(mountRing(100))).toBeCloseTo(0)
  })

  it('keeps the ring within bounds for out-of-range values', () => {
    expect(offset(mountRing(140))).toBeCloseTo(0)
    expect(offset(mountRing(-5))).toBeCloseTo(CIRCUMFERENCE)
  })

  it('labels known and unknown usage and toggles the sheet', async () => {
    const known = mountRing(42)
    expect(known.get('button').attributes('aria-label')).toBe('Context usage 42%')
    await known.get('button').trigger('click')
    expect(known.emitted('toggle')).toHaveLength(1)
    expect(mountRing(0, false).get('button').attributes('title')).toBe('Context usage unknown')
  })
})
