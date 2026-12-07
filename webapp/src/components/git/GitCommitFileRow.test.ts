import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { GitCommitFile } from '@opencuria/chat-core/gitTypes'

import { useGitStore } from '@/stores/git'
import GitCommitFileRow from './GitCommitFileRow.vue'

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

function commitFile(overrides: Partial<GitCommitFile> = {}): GitCommitFile {
  return {
    oldPath: 'src/a.ts',
    newPath: 'src/a.ts',
    status: 'M',
    additions: 0,
    deletions: 0,
    ...overrides,
  }
}

function mountRow(file: GitCommitFile, depth?: number) {
  return mount(GitCommitFileRow, {
    props: { file, ...(depth === undefined ? {} : { depth }) },
    global: { stubs: { CopyButton: { props: ['text'], template: '<button />' } } },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('GitCommitFileRow', () => {
  it('shows line counts and a rename in its title', () => {
    const wrapper = mountRow(
      commitFile({
        oldPath: 'src/old.ts',
        newPath: 'src/new.ts',
        status: 'R',
        additions: 4,
        deletions: 2,
      }),
    )
    const row = wrapper.get('[data-testid="git-cdv-file-src/new.ts"]')
    expect(row.attributes('title')).toBe('src/old.ts → src/new.ts')
    expect(row.text()).toContain('+4')
    expect(row.text()).toContain('−2')
    expect(wrapper.get('span.w-3').attributes('title')).toBe('Renamed')
    const unchanged = mountRow(commitFile())
    expect(unchanged.get('[title="src/a.ts"]').text()).not.toMatch(/[+−]/)
  })

  it('selects its diff and deselects on a second click', async () => {
    const store = useGitStore()
    const select = vi.spyOn(store, 'selectCommitFile')
    const wrapper = mountRow(commitFile())
    await wrapper.get('[data-testid="git-cdv-file-src/a.ts"]').trigger('click')
    expect(select).toHaveBeenLastCalledWith('src/a.ts')
    store.expandedFilePath = 'src/a.ts'
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[data-testid="git-cdv-file-src/a.ts"]').classes()).toContain('bg-muted')
    await wrapper.get('[data-testid="git-cdv-file-src/a.ts"]').trigger('click')
    expect(select).toHaveBeenLastCalledWith(null)
  })

  it('counts a renamed file as selected by its old path and indents tree rows', () => {
    useGitStore().expandedFilePath = 'src/old.ts'
    const wrapper = mountRow(commitFile({ oldPath: 'src/old.ts', newPath: 'src/new.ts' }), 2)
    const row = wrapper.get('[data-testid="git-cdv-file-src/new.ts"]')
    expect(row.classes()).toContain('bg-muted')
    expect((row.element as HTMLElement).style.paddingLeft).toBe('34px')
    expect((mountRow(commitFile()).element as HTMLElement).style.paddingLeft).toBe('')
  })
})
