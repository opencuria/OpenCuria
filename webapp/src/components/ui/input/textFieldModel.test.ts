import { describe, expect, it, vi } from 'vitest'
import { nextTick, reactive } from 'vue'

import { useTextFieldModel } from './textFieldModel'

describe('useTextFieldModel', () => {
  it('follows a bound value and reports edits', async () => {
    const props = reactive<{ modelValue?: string; defaultValue?: string }>({ modelValue: 'a' })
    const emit = vi.fn()
    const value = useTextFieldModel(props, emit)
    expect(value.value).toBe('a')
    value.value = 'b'
    await nextTick()
    expect(emit).toHaveBeenCalledWith('update:modelValue', 'b')
    props.modelValue = 'c'
    await nextTick()
    expect(value.value).toBe('c')
  })

  it('starts an unbound field at its default value and keeps local edits', async () => {
    const emit = vi.fn()
    const value = useTextFieldModel(reactive({ defaultValue: 'start' }), emit)
    expect(value.value).toBe('start')
    value.value = 'typed'
    await nextTick()
    expect(value.value).toBe('typed')
    expect(emit).toHaveBeenCalledWith('update:modelValue', 'typed')
    expect(useTextFieldModel(reactive({}), emit).value).toBeUndefined()
  })
})
