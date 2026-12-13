import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { GitRefGroup } from '@opencuria/chat-core/gitRefGroups'

import { copyToClipboard } from '@/stores/clipboard'
import { useGitStore } from '@/stores/git'
import { dropdownMenuStubs, menuItemStub } from '@/components/ui/stubs.fixtures'
import GitRefGroupBadge from './GitRefGroupBadge.vue'

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))
vi.mock('@/stores/clipboard', () => ({ copyToClipboard: vi.fn(() => Promise.resolve(true)) }))

const ORIGIN = { full: 'origin/feature', remote: 'origin' }

function group(overrides: Partial<GitRefGroup> = {}): GitRefGroup {
  return {
    key: 'feature',
    local: { name: 'feature', current: false },
    remotes: [ORIGIN],
    isHead: false,
    ...overrides,
  }
}

function mountBadge(refs: GitRefGroup, state: { busy?: boolean; detached?: boolean } = {}) {
  return mount(GitRefGroupBadge, {
    props: { group: refs, colour: 1, busy: false, detached: false, ...state },
    global: { stubs: { ...dropdownMenuStubs, DropdownMenuItem: menuItemStub } },
  })
}

function item(wrapper: ReturnType<typeof mountBadge>, testId: string) {
  return wrapper.get(`[data-testid="${testId}"]`)
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('GitRefGroupBadge', () => {
  it('names a local branch with its remotes and acts on it', async () => {
    const store = useGitStore()
    const checkout = vi.spyOn(store, 'checkoutBranch').mockResolvedValue(true)
    const tracking = vi.spyOn(store, 'checkoutRemoteBranch').mockResolvedValue(true)
    const wrapper = mountBadge(group())
    const badge = item(wrapper, 'git-branch-tag-feature')
    expect(badge.attributes('title')).toBe('feature · origin/feature')
    expect(item(wrapper, 'git-remote-chip-origin/feature').text()).toBe('origin')
    for (const id of [
      'git-tag-checkout-feature',
      'git-tag-rename-feature',
      'git-tag-delete-feature',
      'git-tag-merge-into-current-feature',
      'git-tag-merge-current-into-feature',
      'git-remote-checkout-origin/feature',
      'git-remote-copy-origin/feature',
    ]) {
      await item(wrapper, id).trigger('click')
    }
    expect(checkout).toHaveBeenCalledWith('feature')
    expect(tracking).toHaveBeenCalledWith('origin/feature')
    expect(wrapper.emitted('rename')).toEqual([['feature']])
    expect(wrapper.emitted('delete')).toEqual([['feature']])
    expect(wrapper.emitted('merge')).toEqual([
      ['into-current', 'feature'],
      ['current-into', 'feature'],
    ])
    expect(copyToClipboard).toHaveBeenCalledWith('origin/feature', 'branch name')
    expect(item(wrapper, 'git-remote-checkout-origin/feature').text()).toContain(
      "tracking 'origin/feature'",
    )
  })

  it('protects the current branch and refuses merges while detached or deletes while busy', () => {
    const current = mountBadge(group({ local: { name: 'feature', current: true } }))
    for (const id of ['checkout', 'delete', 'merge-into-current', 'merge-current-into']) {
      expect(item(current, `git-tag-${id}-feature`).attributes('disabled')).toBeDefined()
    }
    expect(item(current, 'git-branch-tag-feature').classes()).toContain('font-medium')

    const detached = mountBadge(group(), { detached: true })
    expect(
      item(detached, 'git-tag-merge-into-current-feature').attributes('disabled'),
    ).toBeDefined()
    expect(item(detached, 'git-tag-delete-feature').attributes('disabled')).toBeUndefined()

    const busy = mountBadge(group(), { busy: true })
    expect(item(busy, 'git-tag-delete-feature').attributes('disabled')).toBeDefined()
    expect(item(busy, 'git-remote-checkout-origin/feature').attributes('disabled')).toBeDefined()
  })

  it('shows a remote-only ref muted and the detached HEAD as a plain label', () => {
    const remote = mountBadge(
      group({
        key: 'origin/main',
        local: null,
        remotes: [{ full: 'origin/main', remote: 'origin' }],
      }),
    )
    const badge = item(remote, 'git-ref-tag-origin/main')
    expect(badge.text()).toBe('origin/main')
    expect((badge.element as HTMLElement).style.color).toBe('var(--muted-foreground)')
    expect(remote.find('[data-testid^="git-tag-"]').exists()).toBe(false)
    expect(item(remote, 'git-remote-checkout-origin/main').text()).toBe('Checkout')

    const head = mountBadge(
      group({
        key: 'head:HEAD',
        local: { name: 'HEAD', current: true },
        remotes: [],
        isHead: true,
      }),
    )
    expect(item(head, 'git-ref-tag-HEAD').text()).toBe('HEAD')
    expect(head.find('button').exists()).toBe(false)
  })
})
