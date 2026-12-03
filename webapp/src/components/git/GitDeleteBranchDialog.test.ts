import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitDeleteBranchDialog from './GitDeleteBranchDialog.vue'
import { holdNextOperation, runGitOperation as runOp, serveGitRepos } from './gitApi.fixtures'
import { boundGitStore as initStore } from './gitStore.fixtures'
import { ApiRequestError } from '@opencuria/client/api'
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

function mountDialog(branch = 'feature/git-panel') {
  return mount(GitDeleteBranchDialog, {
    props: { open: true, branch },
    global: { stubs: dialogStubs },
  })
}

describe('GitDeleteBranchDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    serveGitRepos()
  })

  it('deletes the branch with a typed payload and closes on success', async () => {
    await initStore()
    const wrapper = mountDialog()
    await nextTick()

    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: makeRepoSnapshot(),
      repo_path: '/workspace/repo-app',
    })
    await wrapper.find('[data-testid="git-delete-branch-confirm"]').trigger('click')
    await flushPromises()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'delete_branch',
      branch: 'feature/git-panel',
    })
    expect(wrapper.emitted('update:open')).toMatchObject([[false]])
  })

  it('stays open on failure and prevents double submits', async () => {
    await initStore()
    const wrapper = mountDialog()
    await nextTick()

    runOp.mockRejectedValueOnce(new ApiRequestError(400, 'not fully merged', 'not_merged'))
    await wrapper.find('[data-testid="git-delete-branch-confirm"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:open')).toBeUndefined()

    vi.clearAllMocks()
    const release = holdNextOperation()
    await wrapper.find('[data-testid="git-delete-branch-confirm"]').trigger('click')
    await nextTick()
    await wrapper.find('[data-testid="git-delete-branch-confirm"]').trigger('click')
    await nextTick()
    release()
    await flushPromises()

    expect(runOp).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('update:open')).toMatchObject([[false]])
  })

  it('disables confirm for the current branch', async () => {
    await initStore()
    const wrapper = mountDialog('main')
    await nextTick()

    expect(
      wrapper.find('[data-testid="git-delete-branch-confirm"]').attributes('disabled'),
    ).toBeDefined()
    expect(runOp).not.toHaveBeenCalled()
  })
})
