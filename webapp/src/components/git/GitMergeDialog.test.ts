import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitMergeDialog from './GitMergeDialog.vue'
import { holdNextOperation, runGitOperation as runOp, serveGitRepos } from './gitApi.fixtures'
import { boundGitStore as initStore } from './gitStore.fixtures'
import { ApiRequestError } from '@opencuria/client/api'
import { makeRawChange, makeRepoSnapshot } from '@/stores/git.fixtures'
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
  return mount(GitMergeDialog, {
    props: { open: true, direction: 'into-current', branch: 'feature/git-panel', ...props },
    global: { stubs: dialogStubs },
  })
}

describe('GitMergeDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    serveGitRepos()
  })

  it('merges into the current branch and closes on success', async () => {
    await initStore()
    const wrapper = mountDialog()
    await nextTick()

    // Fast-forward wording, no unconditional merge-commit claim.
    expect(wrapper.text()).toContain('fast-forward')

    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: makeRepoSnapshot(),
      repo_path: '/workspace/repo-app',
    })
    await wrapper.find('[data-testid="git-merge-confirm"]').trigger('click')
    await flushPromises()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'merge_into_current',
      branch: 'feature/git-panel',
    })
    expect(wrapper.emitted('update:open')).toMatchObject([[false]])
  })

  it('closes on conflict after the snapshot was applied (guides to the banner)', async () => {
    const store = await initStore()
    const wrapper = mountDialog()
    await nextTick()

    const conflicted = makeRepoSnapshot({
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
    runOp.mockRejectedValueOnce(
      new ApiRequestError(409, 'Merge conflict — resolve or run merge_abort', 'conflict', {
        ok: false,
        code: 'conflict',
        message: 'Merge conflict — resolve or run merge_abort',
        snapshot: conflicted,
      }),
    )
    await wrapper.find('[data-testid="git-merge-confirm"]').trigger('click')
    await flushPromises()

    expect(store.lastConflict).toBe(true)
    expect(store.currentRepo?.mergeState.merging).toBe(true)
    // Conflict closes the dialog (banner takes over), unlike plain failures.
    expect(wrapper.emitted('update:open')).toMatchObject([[false]])
  })

  it('stays open on generic failure and blocks double submits', async () => {
    await initStore()
    const wrapper = mountDialog()
    await nextTick()

    runOp.mockRejectedValueOnce(new ApiRequestError(400, 'merge failed', 'merge_failed'))
    await wrapper.find('[data-testid="git-merge-confirm"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:open')).toBeUndefined()

    // Double submit guard.
    vi.clearAllMocks()
    const release = holdNextOperation()
    await wrapper.find('[data-testid="git-merge-confirm"]').trigger('click')
    await nextTick()
    await wrapper.find('[data-testid="git-merge-confirm"]').trigger('click')
    await nextTick()
    release()
    await flushPromises()

    expect(runOp.mock.calls.filter((c) => c[1].operation.startsWith('merge'))).toHaveLength(1)
  })
})
