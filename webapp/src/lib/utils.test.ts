import { describe, expect, it } from 'vitest'
import { reactive } from 'vue'
import { definedProps } from './utils'

describe('definedProps', () => {
  it('drops undefined values and keeps every other value', () => {
    expect(
      definedProps({ as: undefined, asChild: false, delayMs: 0, label: '', target: null }),
    ).toEqual({ asChild: false, delayMs: 0, label: '', target: null })
  })

  it('reads the keys of reactive props', () => {
    const props = reactive<{ side?: string; open?: boolean | undefined }>({
      side: 'left',
      open: undefined,
    })
    const defined = definedProps(props)
    expect(defined).toEqual({ side: 'left' })
    expect(Object.keys(defined)).toEqual(['side'])
  })
})
