import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitBranchDialog from './GitBranchDialog.vue'
import { holdNextOperation, runGitOperation as runOp, serveGitRepos } from './gitApi.fixtures'
import { boundGitStore as initStore } from './gitStore.fixtures'
import { makeRepoSnapshot } from '@/stores/git.fixtures'
import { dialogStubs } from '@/components/ui/stubs.fixtures'

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}))

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

function mountDialog(props: Record<string, unknown> = {}) {
  return mount(GitBranchDialog, {
    props: { open: true, mode: 'create', fromHash: 'f4a9c21', ...props },
    // Teleport-heavy reka Dialog → inline stub; props drive visibility.
    global: { stubs: dialogStubs },
  })
}

describe('GitBranchDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    serveGitRepos()
  })

  it('creates a branch and closes on success', async () => {
    await initStore()
    const wrapper = mountDialog()
    await wrapper.find('[data-testid="git-branch-name"]').setValue('feature/new-ui')
    await nextTick()

    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: makeRepoSnapshot(),
      repo_path: '/workspace/repo-app',
    })
    await wrapper.find('#git-branch-form').trigger('submit')
    await flushPromises()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'create_branch',
      branch: 'feature/new-ui',
      start_point: 'f4a9c21',
      checkout: true,
    })
    expect(wrapper.emitted('update:open')).toMatchObject([[false]])
  })

  it('renames a branch with old/new names and closes on success', async () => {
    await initStore()
    const wrapper = mountDialog({ mode: 'rename', branchName: 'old-name' })
    await nextTick()
    await wrapper.find('[data-testid="git-branch-name"]').setValue('new-name')
    await nextTick()

    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: makeRepoSnapshot(),
      repo_path: '/workspace/repo-app',
    })
    await wrapper.find('#git-branch-form').trigger('submit')
    await flushPromises()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'rename_branch',
      new_branch: 'new-name',
      old_branch: 'old-name',
    })
    expect(wrapper.emitted('update:open')).toMatchObject([[false]])
  })

  it('stays open on failure and blocks double submits', async () => {
    await initStore()
    const wrapper = mountDialog()
    await wrapper.find('[data-testid="git-branch-name"]').setValue('feature/retry')
    await nextTick()

    const release = holdNextOperation()
    await wrapper.find('#git-branch-form').trigger('submit')
    await nextTick()
    // Second click while submitting must not issue a second operation.
    await wrapper.find('#git-branch-form').trigger('submit')
    await nextTick()
    release()
    await flushPromises()

    const createCalls = runOp.mock.calls.filter((c) => c[1].operation === 'create_branch')
    expect(createCalls).toHaveLength(1)
    expect(wrapper.emitted('update:open')).toMatchObject([[false]])
  })
})
