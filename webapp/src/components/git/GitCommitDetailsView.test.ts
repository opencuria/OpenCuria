import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitCommitDetailsView from './GitCommitDetailsView.vue'
import * as gitApi from '@/services/git.api'
import { useGitStore } from '@/stores/git'
import {
  makeCommitDetails,
  makeCommitFile,
  makeRepoSnapshot,
  setupGitRepos,
} from '@/stores/git.fixtures'

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}))

vi.mock('@/services/git.api', () => ({
  getGitCommitDetails: vi.fn(),
  getGitHistory: vi.fn(),
  getGitRepo: vi.fn(),
  getGitRepos: vi.fn(),
  runGitOperation: vi.fn(),
}))

const getRepos = vi.mocked(gitApi.getGitRepos)
const getRepo = vi.mocked(gitApi.getGitRepo)
const getHistory = vi.mocked(gitApi.getGitHistory)
const getDetails = vi.mocked(gitApi.getGitCommitDetails)

const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
let writeText: ReturnType<typeof vi.fn>

afterEach(() => {
  if (originalClipboardDescriptor) {
    Object.defineProperty(navigator, 'clipboard', originalClipboardDescriptor)
  } else {
    Reflect.deleteProperty(navigator, 'clipboard')
  }
})

function stubPointerCapture(): void {
  HTMLElement.prototype.setPointerCapture = vi.fn()
  HTMLElement.prototype.releasePointerCapture = vi.fn()
  HTMLElement.prototype.hasPointerCapture = vi.fn(() => true)
}

function mountDetails(hash: string) {
  return mount(GitCommitDetailsView, { props: { hash } })
}

async function initStore() {
  const store = useGitStore()
  store.bind('workspace-1', false)
  await store.refresh()
  return store
}

describe('GitCommitDetailsView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    stubPointerCapture()
    localStorage.clear()
    setupGitRepos(getRepos, getRepo, getHistory, [makeRepoSnapshot()])
    getDetails.mockImplementation(async (_ws, repo, hash) => ({
      ok: true,
      repo_path: repo,
      details: makeCommitDetails(hash),
    }))
  })

  it('renders summary and files for the expanded commit (lazy getDetails)', async () => {
    const store = await initStore()
    const hash = store.currentRepo!.commits[0]!.hash
    await store.toggleCommitDetails(hash)
    await flushPromises()
    const wrapper = mountDetails(hash)
    await nextTick()

    expect(getDetails).toHaveBeenCalledWith('workspace-1', '/workspace/repo-app', hash)
    expect(wrapper.find('[data-testid="git-commit-details"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="git-cdv-subject"]').text()).toBe(
      store.currentRepo!.commits[0]!.message,
    )
    expect(wrapper.find('[data-testid="git-cdv-hash"]').text()).toContain(hash)
    expect(wrapper.find('[data-testid="git-cdv-copy-hash"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="git-cdv-parents"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Files (')
    const fileCount = store.expandedCommitDetails!.fileChanges.length
    expect(fileCount).toBeGreaterThan(0)
    for (const file of store.expandedCommitDetails!.fileChanges) {
      expect(wrapper.find(`[data-testid="git-cdv-file-${file.newPath}"]`).exists()).toBe(true)
    }
  })

  it('shows parent navigation, body and diff stats in the summary', async () => {
    const store = await initStore()
    getDetails.mockResolvedValueOnce({
      ok: true,
      repo_path: '/workspace/repo-app',
      details: makeCommitDetails('9c2f1e7', {
        parents: ['3d8e5b2', 'b7c4a19'],
        body: 'Extended description',
        file_changes: [makeCommitFile('a.ts', { additions: 5, deletions: 2 })],
      }),
    })
    await store.toggleCommitDetails('9c2f1e7')
    await flushPromises()
    const wrapper = mountDetails('9c2f1e7')
    await nextTick()
    const details = store.expandedCommitDetails!

    for (const parent of details.parents) {
      expect(wrapper.find(`[data-testid="git-cdv-parent-${parent}"]`).exists()).toBe(true)
    }
    expect(wrapper.find('[data-testid="git-cdv-body"]').text()).toContain('Extended description')
    const additions = details.fileChanges.reduce((s, f) => s + f.additions, 0)
    const deletions = details.fileChanges.reduce((s, f) => s + f.deletions, 0)
    expect(wrapper.text()).toContain(`+${additions}`)
    expect(wrapper.text()).toContain(`−${deletions}`)
  })

  it('shows a root error state with retry', async () => {
    const { ApiRequestError } = await import('@opencuria/client/api')
    const store = await initStore()
    const hash = store.currentRepo!.commits[0]!.hash
    getDetails.mockRejectedValueOnce(new ApiRequestError(404, 'unknown commit', 'unknown_commit'))
    await store.toggleCommitDetails(hash)
    await flushPromises()
    const wrapper = mountDetails(hash)
    await nextTick()

    expect(wrapper.find('[data-testid="git-commit-details-error"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="git-commit-details-error"]').text()).toContain(
      'unknown commit',
    )

    getDetails.mockResolvedValueOnce({
      ok: true,
      repo_path: '/workspace/repo-app',
      details: makeCommitDetails(hash),
    })
    await wrapper.find('[data-testid="git-cdv-retry"]').trigger('click')
    await flushPromises()
    await nextTick()
    expect(store.expandedCommitDetails?.hash).toBe(hash)
  })

  it('selects a file for diff in the main area and toggles selection', async () => {
    const store = await initStore()
    const hash = store.currentRepo!.commits[0]!.hash
    await store.toggleCommitDetails(hash)
    await flushPromises()
    const wrapper = mountDetails(hash)
    await nextTick()
    const file = store.expandedCommitDetails!.fileChanges[0]!

    await wrapper.find(`[data-testid="git-cdv-file-${file.newPath}"]`).trigger('click')
    expect(store.expandedFilePath).toBe(file.newPath)
    expect(store.viewingCommitDiff?.hash).toBe(hash)
    // Working-tree diffs stay exclusive.
    expect(store.viewingDiffPath).toBeNull()

    await wrapper.find(`[data-testid="git-cdv-file-${file.newPath}"]`).trigger('click')
    expect(store.expandedFilePath).toBeNull()
    expect(store.viewingCommitDiff).toBeNull()
  })
})
