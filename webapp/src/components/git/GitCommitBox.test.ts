import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitCommitBox from './GitCommitBox.vue'
import {
  generateGitCommitMessage as generateMessage,
  getGitHistory as getHistory,
  getGitRepo as getRepo,
  getGitRepos as getRepos,
  runGitOperation as runOp,
  serveGitRepos,
} from './gitApi.fixtures'
import { boundGitStore as initStore } from './gitStore.fixtures'
import { useGitStore } from '@/stores/git'
import { makeRawChange, makeRepoSnapshot, setupGitRepos } from '@/stores/git.fixtures'
import { dropdownMenuStubs, menuItemStub, tooltipStubs } from '@/components/ui/stubs.fixtures'

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

function mountBox() {
  return mount(GitCommitBox, {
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

describe('GitCommitBox', () => {
  it('keeps commit disabled without a message and commits when filled', async () => {
    const store = await initStore()
    const wrapper = mountBox()
    await nextTick()
    const commitButton = wrapper.get('[data-testid="git-commit"]')

    expect(commitButton.attributes('disabled')).toBeDefined()

    await wrapper.get('[data-testid="git-commit-message"]').setValue('Add git panel')
    await nextTick()
    expect(commitButton.attributes('disabled')).toBeUndefined()

    // Mutation resolves with a fresh empty-changes snapshot.
    const empty = makeRepoSnapshot({ changes: [] })
    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: empty,
      repo_path: '/workspace/repo-app',
    })
    await commitButton.trigger('click')
    await flushPromises()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'commit',
      message: 'Add git panel',
    })
    expect(store.currentRepo?.changes).toEqual([])
    expect(
      (wrapper.get('[data-testid="git-commit-message"]').element as HTMLTextAreaElement).value,
    ).toBe('')
  })

  it('keeps the message box when generation fails and disables it without changes', async () => {
    await initStore()
    const wrapper = mountBox()
    await nextTick()
    await wrapper.find('[data-testid="git-commit-message"]').setValue('my draft')
    generateMessage.mockRejectedValueOnce(new Error('Set a small model'))

    await wrapper.find('[data-testid="git-generate-message"]').trigger('click')
    await flushPromises()

    const box = wrapper.find('[data-testid="git-commit-message"]').element as HTMLTextAreaElement
    expect(box.value).toBe('my draft')

    setupGitRepos(getRepos, getRepo, getHistory, [makeRepoSnapshot({ changes: [] })])
    await useGitStore().refresh({ force: true })
    await nextTick()
    expect(wrapper.get('[data-testid="git-generate-message"]').attributes('disabled')).toBeDefined()
  })

  it('commits with Ctrl+Enter and commits and pushes from the menu', async () => {
    await initStore()
    const wrapper = mountBox()
    await nextTick()
    const box = wrapper.get('[data-testid="git-commit-message"]')
    await box.setValue('First')
    await box.trigger('keydown', { key: 'Enter' })
    expect(runOp).not.toHaveBeenCalled()
    await box.trigger('keydown', { key: 'Enter', ctrlKey: true })
    await flushPromises()
    expect(runOp.mock.calls.map((call) => call[1].operation)).toEqual(['commit'])

    await box.setValue('Second')
    await wrapper.get('[data-testid="git-commit-push"]').trigger('click')
    await flushPromises()
    expect(runOp.mock.calls.map((call) => call[1].operation)).toEqual(['commit', 'commit', 'push'])
    expect((box.element as HTMLTextAreaElement).value).toBe('')
  })

  it('needs staged changes to commit and names the branch it commits on', async () => {
    setupGitRepos(getRepos, getRepo, getHistory, [
      makeRepoSnapshot({ currentBranch: 'feature/x', changes: [makeRawChange('a.ts')] }),
    ])
    await initStore()
    const wrapper = mountBox()
    await nextTick()
    const box = wrapper.get('[data-testid="git-commit-message"]')
    expect(box.attributes('placeholder')).toMatch(/Enter to commit on 'feature\/x'\)$/)
    await box.setValue('Nothing staged')
    expect(wrapper.get('[data-testid="git-commit"]').attributes('disabled')).toBeDefined()
    await box.trigger('keydown', { key: 'Enter', metaKey: true })
    expect(runOp).not.toHaveBeenCalled()

    setupGitRepos(getRepos, getRepo, getHistory, [makeRepoSnapshot({ currentBranch: null })])
    await useGitStore().refresh({ force: true })
    await nextTick()
    expect(box.attributes('placeholder')).toContain('on detached HEAD')
  })

  it('fills the box with a generated message', async () => {
    await initStore()
    const wrapper = mountBox()
    await nextTick()
    generateMessage.mockResolvedValueOnce({ message: '  Add commit box tests  ' })
    await wrapper.get('[data-testid="git-generate-message"]').trigger('click')
    await flushPromises()
    const box = wrapper.get('[data-testid="git-commit-message"]').element as HTMLTextAreaElement
    expect(box.value).toBe('Add commit box tests')
  })
})
