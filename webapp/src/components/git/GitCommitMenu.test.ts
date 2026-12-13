import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { GitCommit } from '@opencuria/chat-core/gitTypes'

import { copyToClipboard } from '@/stores/clipboard'
import { useGitStore } from '@/stores/git'
import { menuItemStub } from '@/components/ui/stubs.fixtures'
import GitCommitMenu from './GitCommitMenu.vue'
import { graphCommit, stashCommit } from './gitCommits.fixtures'

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))
vi.mock('@/stores/clipboard', () => ({ copyToClipboard: vi.fn(() => Promise.resolve(true)) }))

const stubs = {
  ContextMenuContent: { template: '<div><slot /></div>' },
  ContextMenuItem: menuItemStub,
  ContextMenuSeparator: { template: '<hr />' },
}

function mountMenu(commit: GitCommit, unborn = false) {
  return mount(GitCommitMenu, { props: { commit, unborn }, global: { stubs } })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(copyToClipboard).mockClear()
})

describe('GitCommitMenu', () => {
  it('checks out, branches from and copies a commit', async () => {
    const store = useGitStore()
    const checkout = vi.spyOn(store, 'checkoutCommit').mockResolvedValue(true)
    const wrapper = mountMenu(graphCommit('abc1234'))
    expect(wrapper.find('[data-testid="git-stash-apply-abc1234"]').exists()).toBe(false)
    await wrapper.get('[data-testid="git-commit-checkout-abc1234"]').trigger('click')
    await wrapper.get('[data-testid="git-commit-create-branch-abc1234"]').trigger('click')
    await wrapper.get('[data-testid="git-commit-copy-abc1234"]').trigger('click')
    expect(checkout).toHaveBeenCalledWith('abc1234')
    expect(wrapper.emitted('create-branch')).toEqual([['abc1234']])
    expect(copyToClipboard).toHaveBeenCalledWith('abc1234', 'commit hash')
  })

  it('cannot branch before the first commit', () => {
    const wrapper = mountMenu(graphCommit('abc1234'), true)
    expect(
      wrapper.get('[data-testid="git-commit-create-branch-abc1234"]').attributes('disabled'),
    ).toBeDefined()
  })

  it('offers stash actions for a stash row', async () => {
    const store = useGitStore()
    const apply = vi.spyOn(store, 'applyStash').mockResolvedValue(true)
    const pop = vi.spyOn(store, 'popStash').mockResolvedValue(true)
    const wrapper = mountMenu(stashCommit(1))
    expect(wrapper.find('[data-testid="git-commit-checkout-wip1"]').exists()).toBe(false)
    for (const action of ['apply', 'pop', 'branch', 'copy', 'drop']) {
      await wrapper.get(`[data-testid="git-stash-${action}-wip1"]`).trigger('click')
    }
    expect(apply).toHaveBeenCalledWith('stash@{1}')
    expect(pop).toHaveBeenCalledWith('stash@{1}')
    expect(wrapper.emitted('create-branch-from-stash')).toEqual([['stash@{1}']])
    expect(wrapper.emitted('drop-stash')).toEqual([['stash@{1}']])
    expect(copyToClipboard).toHaveBeenCalledWith('stash@{1}', 'stash selector')
  })
})
