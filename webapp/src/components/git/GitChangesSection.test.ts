import { afterEach, assert, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitChangesSection from './GitChangesSection.vue'
import {
  getGitCommitDetails as getDetails,
  getGitHistory as getHistory,
  getGitRepo as getRepo,
  getGitRepos as getRepos,
  runGitOperation as runOp,
  serveGitRepos,
} from './gitApi.fixtures'
import { boundGitStore as initStore } from './gitStore.fixtures'
import {
  makeCommitDetails,
  makeRawChange,
  makeRepoSnapshot,
  setupGitRepos,
} from '@/stores/git.fixtures'
import { dropdownMenuStubs, menuItemStub, tooltipStubs } from '@/components/ui/stubs.fixtures'

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}))

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

function mountSection() {
  return mount(GitChangesSection, {
    attachTo: document.body,
    global: {
      stubs: { ...dropdownMenuStubs, DropdownMenuItem: menuItemStub, ...tooltipStubs },
    },
  })
}

describe('GitChangesSection', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    serveGitRepos()
    getDetails.mockResolvedValue({
      ok: true,
      repo_path: '/workspace/repo-app',
      details: makeCommitDetails('f4a9c21', { parents: [], file_changes: [] }),
    })
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('stages a file via its hover action with a typed payload', async () => {
    const store = await initStore()
    const wrapper = mountSection()
    await nextTick()

    const [unstaged] = store.unstagedChanges
    assert.exists(unstaged)
    const unstagedPath = unstaged.path
    // After staging, the mutation snapshot (default fixture: same snapshot)
    // is applied — assert the API payload instead of local list mutation.
    await wrapper.find('[data-testid="git-stage-file"]').trigger('click')
    await flushPromises()

    expect(runOp).toHaveBeenCalled()
    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'stage',
      repo_path: '/workspace/repo-app',
      paths: [unstagedPath],
    })
  })

  it('shows a merge banner with conflict count and aborts via confirmation', async () => {
    const merging = makeRepoSnapshot({
      mergeState: { merging: true, rebasing: false, cherry_picking: false },
      changes: [
        makeRawChange('conflicted.ts', {
          status: 'U',
          staged: true,
          staged_kind: 'U',
          unstaged: 'U',
          conflict: 'UU',
        }),
        makeRawChange('other.ts', {
          status: 'U',
          staged: true,
          staged_kind: 'U',
          unstaged: 'U',
          conflict: 'AA',
        }),
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [merging])
    const store = await initStore()
    const wrapper = mountSection()
    await nextTick()

    const banner = wrapper.find('[data-testid="git-merge-in-progress"]')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('2 conflicts')
    // Status U is labelled Unresolved.
    expect(wrapper.html()).toContain('title="Unresolved"')

    await wrapper.find('[data-testid="git-merge-abort"]').trigger('click')
    await nextTick()
    const confirm = document.body.querySelector('[data-testid="git-merge-abort-confirm"]')
    expect(confirm).not.toBeNull()

    const cleared = makeRepoSnapshot({ changes: [] })
    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: cleared,
      repo_path: '/workspace/repo-app',
    })
    ;(confirm as HTMLElement).click()
    await flushPromises()
    await nextTick()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'merge_abort',
    })
    expect(store.currentRepo?.mergeState.merging).toBe(false)
    expect(wrapper.find('[data-testid="git-merge-in-progress"]').exists()).toBe(false)
  })

  it('keeps the abort dialog open when abort fails', async () => {
    const { ApiRequestError } = await import('@opencuria/client/api')
    const merging = makeRepoSnapshot({
      mergeState: { merging: true, rebasing: false, cherry_picking: false },
      changes: [
        makeRawChange('conflicted.ts', {
          status: 'U',
          staged: true,
          staged_kind: 'U',
          unstaged: 'U',
          conflict: 'UU',
        }),
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [merging])
    await initStore()
    const wrapper = mountSection()
    await nextTick()

    await wrapper.find('[data-testid="git-merge-abort"]').trigger('click')
    await nextTick()
    const confirm = document.body.querySelector('[data-testid="git-merge-abort-confirm"]')
    expect(confirm).not.toBeNull()

    runOp.mockRejectedValueOnce(new ApiRequestError(400, 'abort failed', 'abort_failed'))
    ;(confirm as HTMLElement).click()
    await flushPromises()
    await nextTick()

    // Dialog stays open (confirm still mounted), banner still visible.
    expect(document.body.querySelector('[data-testid="git-merge-abort-confirm"]')).not.toBeNull()
    expect(wrapper.find('[data-testid="git-merge-in-progress"]').exists()).toBe(true)
  })

  it('renders only the rows in view and collapses either group', async () => {
    const changes = Array.from({ length: 300 }, (_, index) =>
      makeRawChange(`src/file${String(index)}.ts`),
    )
    setupGitRepos(getRepos, getRepo, getHistory, [makeRepoSnapshot({ changes })])
    const store = await initStore()
    const wrapper = mountSection()
    await nextTick()

    expect(store.unstagedChanges).toHaveLength(300)
    const rows = wrapper.findAll('[data-testid="git-changed-file"]')
    expect(rows.length).toBeGreaterThan(10)
    expect(rows.length).toBeLessThan(50)
    expect(wrapper.text()).toContain('No staged changes')

    const staged = wrapper.get('[data-testid="git-staged-trigger"]')
    expect(staged.attributes('aria-expanded')).toBe('true')
    await staged.trigger('click')
    expect(staged.attributes('aria-expanded')).toBe('false')
    expect(wrapper.text()).not.toContain('No staged changes')

    await wrapper.get('[data-testid="git-changes-trigger"]').trigger('click')
    expect(wrapper.findAll('[data-testid="git-changed-file"]')).toHaveLength(0)
    expect(wrapper.get('[data-testid="git-changes-trigger"]').text()).toContain('300')
  })

  it('asks for confirmation before discarding a change', async () => {
    const store = await initStore()
    const wrapper = mountSection()
    await nextTick()
    const [unstaged] = store.unstagedChanges
    assert.exists(unstaged)
    const target = unstaged.path

    await wrapper.find('[data-testid="git-discard-file"]').trigger('click')
    await nextTick()

    // Reka dialog content is teleported to body.
    const confirm = document.body.querySelector('[data-testid="git-discard-confirm"]')
    expect(confirm).not.toBeNull()

    const cleared = makeRepoSnapshot({ changes: [] })
    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: cleared,
      repo_path: '/workspace/repo-app',
    })
    ;(confirm as HTMLElement).click()
    await flushPromises()
    await nextTick()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'discard',
      paths: [target],
    })
  })
})
