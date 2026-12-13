import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitRemoteActions from './GitRemoteActions.vue'
import {
  getGitHistory as getHistory,
  getGitRepo as getRepo,
  getGitRepos as getRepos,
  holdNextOperation,
  runGitOperation as runOp,
  serveGitRepos,
} from './gitApi.fixtures'
import { boundGitStore as initStore } from './gitStore.fixtures'
import { useGitStore } from '@/stores/git'
import { makeRepoSnapshot, setupGitRepos } from '@/stores/git.fixtures'
import { dropdownMenuStubs, menuItemStub, tooltipStubs } from '@/components/ui/stubs.fixtures'

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

function mountActions() {
  return mount(GitRemoteActions, {
    attachTo: document.body,
    global: {
      stubs: { ...dropdownMenuStubs, DropdownMenuItem: menuItemStub, ...tooltipStubs },
    },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  serveGitRepos()
})

describe('GitRemoteActions', () => {
  it('suggests sync when ahead and behind, pull when only behind', async () => {
    const diverged = makeRepoSnapshot({
      branches: [
        { name: 'main', tip_hash: 'f4a9c21', upstream: 'origin/main', ahead: 2, behind: 3 },
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [diverged])
    const store = await initStore()
    const wrapper = mountActions()
    await nextTick()

    expect(store.suggestedRemoteAction).toBe('sync')
    const primary = wrapper.get('[data-testid="git-remote-primary"]')
    expect(primary.attributes('data-action')).toBe('sync')
    expect(primary.text()).toContain('Sync')
    expect(primary.text()).toContain('↓3')
    expect(primary.text()).toContain('↑2')
    await primary.trigger('click')
    await flushPromises()
    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'sync',
    })

    const behindOnly = makeRepoSnapshot({
      branches: [
        { name: 'main', tip_hash: 'f4a9c21', upstream: 'origin/main', ahead: 0, behind: 1 },
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [behindOnly])
    await store.refresh({ force: true })
    await nextTick()
    expect(store.suggestedRemoteAction).toBe('pull')
    const pullPrimary = wrapper.get('[data-testid="git-remote-primary"]')
    expect(pullPrimary.attributes('data-action')).toBe('pull')
    expect(pullPrimary.text()).toContain('Pull')
    await pullPrimary.trigger('click')
    await flushPromises()
    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'pull',
    })
  })

  it('enables Publish for branches without upstream and publishes with set_upstream', async () => {
    const fresh = makeRepoSnapshot({
      currentBranch: 'feature/fresh',
      branches: [
        { name: 'feature/fresh', tip_hash: 'f4a9c21', upstream: null, ahead: 0, behind: 0 },
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [fresh])
    const store = await initStore()
    const wrapper = mountActions()
    await nextTick()

    expect(store.suggestedRemoteAction).toBe('publish')
    const primary = wrapper.get('[data-testid="git-remote-primary"]')
    expect(primary.attributes('data-action')).toBe('publish')
    expect(primary.attributes('disabled')).toBeUndefined()
    expect(primary.text()).toContain('Publish')
    expect(primary.attributes('title')).toContain('Publish')

    // Without an upstream, Pull/Sync stay disabled until the branch is published.
    expect(wrapper.find('[data-testid="git-pull"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="git-pull"]').attributes('title')).toContain(
      'Publish branch first',
    )
    expect(wrapper.find('[data-testid="git-sync"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="git-sync"]').attributes('title')).toContain(
      'Publish branch first',
    )

    await primary.trigger('click')
    await flushPromises()
    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'push',
      set_upstream: true,
    })
  })

  it('disables the primary and all dropdown items while detached or busy', async () => {
    setupGitRepos(getRepos, getRepo, getHistory, [
      makeRepoSnapshot({ currentBranch: null, headHash: 'e8b7d3a' }),
    ])
    const store = await initStore()
    const wrapper = mountActions()
    await nextTick()

    expect(store.suggestedRemoteAction).toBe('none')
    const primary = wrapper.get('[data-testid="git-remote-primary"]')
    expect(primary.attributes('data-action')).toBe('none')
    expect(primary.attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="git-push"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="git-pull"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="git-sync"]').attributes('disabled')).toBeDefined()
  })

  it('does not double-fire sync on parallel clicks (serialized)', async () => {
    await initStore()
    const wrapper = mountActions()
    await nextTick()

    const release = holdNextOperation()
    const first = wrapper.find('[data-testid="git-sync"]').trigger('click')
    // The store serializes mutations: while the first op is queued/running,
    // `busyOperation` is set — a second click must not fire another op.
    await flushPromises()
    await nextTick()
    const store = useGitStore()
    expect(store.busyOperation).toBe('sync')
    await wrapper.find('[data-testid="git-sync"]').trigger('click')
    await flushPromises()
    release()
    await first
    await flushPromises()

    expect(runOp.mock.calls.filter((c) => c[1].operation === 'sync')).toHaveLength(1)
  })

  it('pushes commits that are ahead and rests when everything is up to date', async () => {
    const ahead = makeRepoSnapshot({
      branches: [
        { name: 'main', tip_hash: 'f4a9c21', upstream: 'origin/main', ahead: 2, behind: 0 },
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [ahead])
    const store = await initStore()
    const wrapper = mountActions()
    await nextTick()
    const primary = wrapper.get('[data-testid="git-remote-primary"]')
    expect(primary.attributes('data-action')).toBe('push')
    expect(primary.text()).toContain('2')
    expect(wrapper.get('[data-testid="git-push"]').attributes('title')).toBe('Push to origin')
    await primary.trigger('click')
    await flushPromises()
    expect(runOp.mock.lastCall?.[1]).toMatchObject({ operation: 'push' })

    const upToDate = makeRepoSnapshot({
      branches: [
        { name: 'main', tip_hash: 'f4a9c21', upstream: 'origin/main', ahead: 0, behind: 0 },
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [upToDate])
    await store.refresh({ force: true })
    await nextTick()
    const resting = wrapper.get('[data-testid="git-remote-primary"]')
    expect(resting.attributes('disabled')).toBeDefined()
    expect(resting.attributes('title')).toBe('Everything up to date')
    const push = wrapper.get('[data-testid="git-push"]')
    expect(push.attributes('disabled')).toBeDefined()
    expect(push.attributes('title')).toBe('Everything up to date')
    expect(wrapper.get('[data-testid="git-pull"]').attributes('disabled')).toBeUndefined()
  })
})
