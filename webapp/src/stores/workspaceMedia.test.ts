import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useWorkspaceMediaStore } from './workspaceMedia'

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('workspace media store', () => {
  it('remembers which media the user chose to load, per workspace', () => {
    const store = useWorkspaceMediaStore()
    expect(store.isRequested('ws-1', '/workspace/a.png')).toBe(false)
    store.request('ws-1', '/workspace/a.png')
    expect(store.isRequested('ws-1', '/workspace/a.png')).toBe(true)
    expect(store.isRequested('ws-2', '/workspace/a.png')).toBe(false)
    expect(store.isRequested('ws-1', '/workspace/b.png')).toBe(false)
  })

  it('keeps workspace and path apart in its keys', () => {
    const store = useWorkspaceMediaStore()
    store.request('ws', '1/a.png')
    expect(store.isRequested('ws1', '/a.png')).toBe(false)
  })
})
