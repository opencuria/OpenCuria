import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import SparklineChart from './SparklineChart.vue'

function pathOf(props: { data: number[]; min?: number; max?: number }): string {
  return mount(SparklineChart, { props }).find('path').attributes('d') ?? ''
}

describe('SparklineChart', () => {
  it('draws the series across the full width on a 0-100 scale', () => {
    expect(pathOf({ data: [0, 50, 100] })).toBe('M 0.0 100.0 L 50.0 50.0 L 100.0 0.0')
  })

  it('needs two points for a line', () => {
    expect(pathOf({ data: [] })).toBe('')
    expect(pathOf({ data: [42] })).toBe('')
  })

  it('clamps values outside the range and scales to a custom one', () => {
    expect(pathOf({ data: [-20, 140] })).toBe('M 0.0 100.0 L 100.0 0.0')
    expect(pathOf({ data: [10, 15, 20], min: 10, max: 20 })).toBe(
      'M 0.0 100.0 L 50.0 50.0 L 100.0 0.0',
    )
  })

  it('draws a flat line when the range is empty', () => {
    expect(pathOf({ data: [5, 5], min: 5, max: 5 })).toBe('M 0.0 100.0 L 100.0 100.0')
  })

  it('passes stroke settings to the path', () => {
    const path = mount(SparklineChart, {
      props: { data: [1, 2], color: 'red', strokeWidth: 3 },
    }).find('path')
    expect(path.attributes('stroke')).toBe('red')
    expect(path.attributes('stroke-width')).toBe('3')
  })
})
