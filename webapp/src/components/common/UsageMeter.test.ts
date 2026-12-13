import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import UsageMeter from './UsageMeter.vue'

function meter(percent: number, level?: 'ok' | 'warning' | 'critical') {
  const wrapper = mount(UsageMeter, {
    props: { percent, label: 'Disk', ...(level ? { level } : {}) },
  })
  const bar = wrapper.get('[role="progressbar"]')
  const fill = bar.get('div').element as HTMLElement
  return { bar, fill }
}

describe('UsageMeter', () => {
  it('fills by the percentage and reports it to assistive technology', () => {
    const { bar, fill } = meter(42.6)
    expect(fill.style.width).toBe('42.6%')
    expect(bar.attributes('aria-valuenow')).toBe('43')
    expect(bar.attributes('aria-label')).toBe('Disk')
  })

  it('clamps out-of-range values', () => {
    expect(meter(130).fill.style.width).toBe('100%')
    expect(meter(-4).bar.attributes('aria-valuenow')).toBe('0')
  })

  it('colours the fill by level', () => {
    expect(meter(10).fill.className).toContain('bg-primary')
    expect(meter(92, 'warning').fill.className).toContain('bg-amber-500')
    expect(meter(99, 'critical').fill.className).toContain('bg-destructive')
  })
})
