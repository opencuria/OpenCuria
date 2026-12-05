import { afterEach, describe, expect, it, vi } from 'vitest'
import { effectScope, ref, type MaybeRefOrGetter } from 'vue'

import { useSidebarWorkspaceCollapse } from './useSidebarWorkspaceCollapse'
import { STORED_FAMILIES, readStored, storedFamilyKey, writeStored } from '@/lib/browserStorage'
import { present } from '@/components/queries.fixtures'

const key = (scope: string) => storedFamilyKey(STORED_FAMILIES.collapsedWorkspaces, scope)
const scopes: ReturnType<typeof effectScope>[] = []

function mount(scope: MaybeRefOrGetter<string> = 'user-a:org-a') {
  const instanceScope = effectScope()
  scopes.push(instanceScope)
  return present(instanceScope.run(() => useSidebarWorkspaceCollapse(scope)))
}

describe('useSidebarWorkspaceCollapse', () => {
  afterEach(() => {
    scopes.splice(0).forEach((scope) => {
      scope.stop()
    })
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('defaults to expanded and persists explicit collapse/expand actions for fresh instances', () => {
    const state = mount()
    expect(state.collapsedWorkspaceIds.value).toEqual([])
    state.setCollapsed('workspace-a', true)
    state.setCollapsed('workspace-a', true)
    state.setCollapsed('workspace-b', true)
    expect(state.collapsedWorkspaceIds.value).toEqual(['workspace-a', 'workspace-b'])
    expect(readStored(key('user-a:org-a'))).toBe('["workspace-a","workspace-b"]')
    expect(mount().collapsedWorkspaceIds.value).toEqual(['workspace-a', 'workspace-b'])
    state.setCollapsed('workspace-a', false)
    expect(state.collapsedWorkspaceIds.value).toEqual(['workspace-b'])
    expect(mount().collapsedWorkspaceIds.value).toEqual(['workspace-b'])
  })

  it('loads each user/org synchronously on switching away and back without bleeding IDs', () => {
    const identity = ref('user-a:org-a')
    const state = mount(() => identity.value)
    state.setCollapsed('a', true)
    identity.value = 'user-a:org-b'
    expect(state.collapsedWorkspaceIds.value).toEqual([])
    state.setCollapsed('b', true)
    identity.value = 'user-b:org-b'
    expect(state.collapsedWorkspaceIds.value).toEqual([])
    state.setCollapsed('c', true)
    identity.value = 'user-a:org-a'
    expect(state.collapsedWorkspaceIds.value).toEqual(['a'])
    identity.value = 'user-a:org-b'
    expect(state.collapsedWorkspaceIds.value).toEqual(['b'])
    expect(mount('user-b:org-b').collapsedWorkspaceIds.value).toEqual(['c'])
    expect(readStored(key('user-a:org-a'))).toBe('["a"]')
  })

  it.each([
    'not-json',
    'null',
    '{}',
    '"a"',
    '42',
    '["a",null]',
    '["a",1]',
    '["a",{}]',
    '["a",""]',
    '["a"," "]',
  ])('safely rejects the entire invalid stored value %s', (raw) => {
    writeStored(key('user-a:org-a'), raw)
    expect(mount().collapsedWorkspaceIds.value).toEqual([])
  })

  it('keeps functioning when reading or writing storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('disabled')
    })
    const state = mount()
    expect(state.collapsedWorkspaceIds.value).toEqual([])
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      expect(state.collapsedWorkspaceIds.value).toEqual(['a'])
      throw new Error('quota')
    })
    expect(() => {
      state.setCollapsed('a', true)
    }).not.toThrow()
    expect(state.collapsedWorkspaceIds.value).toEqual(['a'])
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('disabled')
    })
    expect(() => {
      state.setCollapsed('a', false)
    }).not.toThrow()
    expect(state.collapsedWorkspaceIds.value).toEqual([])
  })
})
