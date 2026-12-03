import { describe, expect, it } from 'vitest'
import { ref } from 'vue'
import { elementRef } from './elementRef'

describe('elementRef', () => {
  it('keeps only elements of the expected kind', () => {
    const input = ref<HTMLInputElement | null>(null)
    const setInput = elementRef(input, HTMLInputElement)
    const element = document.createElement('input')
    setInput(element)
    expect(input.value).toBe(element)
    setInput(document.createElement('div'))
    expect(input.value).toBeNull()
    setInput(element)
    setInput(null)
    expect(input.value).toBeNull()
  })
})
