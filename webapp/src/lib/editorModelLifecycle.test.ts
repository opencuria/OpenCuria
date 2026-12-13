import { describe, expect, it, vi } from 'vitest'

import { disposeEditorModel, onEditorModelDisposal } from './editorModelLifecycle'

describe('editorModelLifecycle', () => {
  it('tells every listener which model went away until it unsubscribes', () => {
    const first = vi.fn()
    const second = vi.fn()
    const stopFirst = onEditorModelDisposal(first)
    const stopSecond = onEditorModelDisposal(second)
    disposeEditorModel('ws:/workspace/a.ts')
    expect(first).toHaveBeenCalledWith('ws:/workspace/a.ts')
    expect(second).toHaveBeenCalledWith('ws:/workspace/a.ts')
    stopFirst()
    disposeEditorModel('ws:/workspace/b.ts')
    expect(first).toHaveBeenCalledTimes(1)
    expect(second).toHaveBeenCalledTimes(2)
    stopSecond()
    disposeEditorModel('ws:/workspace/c.ts')
    expect(second).toHaveBeenCalledTimes(2)
  })
})
