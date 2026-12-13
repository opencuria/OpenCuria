import { assert, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import GitGraphSection from './GitGraphSection.vue'
import {
  getGitCommitDetails as getDetails,
  getGitHistory as getHistory,
  getGitRepo as getRepo,
  getGitRepos as getRepos,
  runGitOperation as runOp,
  serveGitRepos,
} from './gitApi.fixtures'
import { boundGitStore as initStore, headCommit } from './gitStore.fixtures'
import { FakeIntersectionObserver } from '@/components/observers.fixtures'
import { makeRawCommit, makeRepoSnapshot, setupGitRepos } from '@/stores/git.fixtures'

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}))

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

// Render menu contents inline (normally teleported and shown on demand) so
// menu items can be clicked directly in tests. Defined via vi.hoisted so
// the vi.mock factories (hoisted to the top of the file) can use them.
const { passthrough, menuItem } = vi.hoisted(() => ({
  passthrough: { template: '<div><slot /></div>' },
  menuItem: {
    inheritAttrs: false,
    props: { disabled: { type: Boolean, default: false } },
    emits: ['click'],
    template:
      '<button type="button" v-bind="$attrs" :disabled="disabled" @click="$emit(\'click\', $event)"><slot /></button>',
  },
}))

vi.mock('@/components/ui/context-menu', () => ({
  ContextMenu: passthrough,
  ContextMenuTrigger: passthrough,
  ContextMenuContent: passthrough,
  ContextMenuItem: menuItem,
  ContextMenuSeparator: { template: '<hr />' },
}))

vi.mock('@/components/ui/dropdown-menu', () => ({
  DropdownMenu: passthrough,
  DropdownMenuTrigger: passthrough,
  DropdownMenuContent: passthrough,
  DropdownMenuItem: menuItem,
  DropdownMenuSeparator: { template: '<hr />' },
}))

vi.mock('@/components/ui/tooltip', () => ({
  TooltipProvider: passthrough,
  Tooltip: passthrough,
  TooltipTrigger: passthrough,
  TooltipContent: passthrough,
}))

const dialogStubs = {
  GitBranchDialog: {
    props: ['open', 'mode', 'branchName', 'fromHash', 'stashSelector'],
    template: '<div v-if="open" data-testid="stub-branch-dialog" />',
  },
  GitDeleteBranchDialog: {
    props: ['open', 'branch'],
    template: '<div v-if="open" data-testid="stub-delete-dialog" :data-branch="branch" />',
  },
  GitDropStashDialog: {
    props: ['open', 'selector'],
    template: '<div v-if="open" data-testid="stub-drop-stash-dialog" :data-selector="selector" />',
  },
  GitMergeDialog: {
    props: ['open', 'direction', 'branch'],
    template: '<div v-if="open" data-testid="stub-merge-dialog" />',
  },
  GitCommitDetailsView: {
    props: ['hash'],
    template: '<div data-testid="stub-commit-details" :data-hash="hash" />',
  },
}

function mountSection() {
  return mount(GitGraphSection, { global: { stubs: dialogStubs } })
}

describe('GitGraphSection', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    serveGitRepos()
  })

  it('checks out a commit via its context menu with a typed payload', async () => {
    await initStore()
    const wrapper = mountSection()
    await nextTick()

    // Default fixture parents: 9c2f1e7 (merge) is a stable commit hash.
    const checkedOut = makeRepoSnapshot({ currentBranch: null, headHash: '9c2f1e7' })
    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: checkedOut,
      repo_path: '/workspace/repo-app',
    })
    await wrapper.find('[data-testid="git-commit-checkout-9c2f1e7"]').trigger('click')
    await flushPromises()

    expect(runOp.mock.lastCall?.[1]).toMatchObject({
      operation: 'checkout_commit',
      commit: '9c2f1e7',
    })
  })

  it('filters the graph to a single branch', async () => {
    // fixture: main tip f4a9c21 has parents e8b7d3a; feature tip g5h1k83 is
    // unreachable → filtering to feature shrinks the row count.
    const filtered = makeRepoSnapshot({
      branches: [
        { name: 'main', tip_hash: 'f4a9c21', upstream: 'origin/main', ahead: 2, behind: 0 },
        { name: 'feature/git-panel', tip_hash: 'g5h1k83', upstream: null, ahead: 0, behind: 0 },
      ],
      commits: [
        makeRawCommit('f4a9c21', { message: 'main tip', parents: ['base'] }),
        makeRawCommit('base', { message: 'base', parents: [] }),
        makeRawCommit('g5h1k83', { message: 'feature tip', parents: ['other'] }),
        makeRawCommit('other', { message: 'other', parents: [] }),
      ],
    })
    setupGitRepos(getRepos, getRepo, getHistory, [filtered])
    const store = await initStore()
    const wrapper = mountSection()
    await nextTick()
    const total = store.currentRepo?.commits.length ?? 0
    expect(total).toBe(4)

    await wrapper.find('[data-testid="git-graph-filter-branch-feature/git-panel"]').trigger('click')
    await nextTick()

    const rows = wrapper.findAll('[data-testid="git-graph-row"]')
    expect(rows.length).toBe(2)
    expect(rows.length).toBeLessThan(total)
  })

  it('disables merge actions while detached', async () => {
    const withFeature = makeRepoSnapshot({
      currentBranch: null,
      headHash: 'f4a9c21',
    })
    setupGitRepos(getRepos, getRepo, getHistory, [withFeature])
    await initStore()
    const wrapper = mountSection()
    await nextTick()

    expect(
      wrapper
        .find('[data-testid="git-tag-merge-into-current-feature/git-panel"]')
        .attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper
        .find('[data-testid="git-tag-merge-current-into-feature/git-panel"]')
        .attributes('disabled'),
    ).toBeDefined()
  })

  it('expands a commit row on click via lazy details and collapses on second click', async () => {
    const store = await initStore()
    const wrapper = mountSection()
    await nextTick()
    const hash = headCommit(store).hash
    const row = wrapper.get('[data-testid="git-graph-row"]')

    await row.trigger('click')
    await flushPromises()
    await nextTick()
    expect(store.expandedCommitHash).toBe(hash)
    expect(getDetails).toHaveBeenCalledWith('workspace-1', '/workspace/repo-app', hash)
    expect(wrapper.find('[data-testid="git-commit-details-row"]').exists()).toBe(true)

    await row.trigger('click')
    await flushPromises()
    await nextTick()
    expect(store.expandedCommitHash).toBeNull()
    expect(wrapper.find('[data-testid="git-commit-details-row"]').exists()).toBe(false)
  })

  it('virtualizes long histories to a window with a bottom spacer', async () => {
    const commits = Array.from({ length: 120 }, (_, i) =>
      makeRawCommit(`c${String(i).padStart(4, '0')}`, {
        message: `commit ${String(i)}`,
        parents: i + 1 < 120 ? [`c${String(i + 1).padStart(4, '0')}`] : [],
      }),
    )
    setupGitRepos(getRepos, getRepo, getHistory, [makeRepoSnapshot({ commits })])
    await initStore()
    const wrapper = mountSection()
    await nextTick()

    const rows = wrapper.findAll('[data-testid="git-graph-row"]')
    expect(rows.length).toBeGreaterThan(0)
    expect(rows.length).toBeLessThan(120)
    // Spacer rows preserve total table height for off-window commits.
    expect(wrapper.find('[data-testid="git-graph-spacer-bottom"]').exists()).toBe(true)
    const spacer = wrapper.find('[data-testid="git-graph-spacer-bottom"] td')
    expect(Number.parseInt((spacer.element as HTMLElement).style.height, 10)).toBeGreaterThan(0)
    // SVG overlay renders only the visible window's nodes.
    const graphSvg = wrapper.find('[data-testid="git-graph-svg"]')
    expect(graphSvg.findAll('circle').length).toBe(rows.length)
  })

  it('loads more history when the sentinel intersects, without double requests', async () => {
    const store = await initStore()
    const repo = store.currentRepo
    assert.exists(repo)
    repo.hasMore = true
    await nextTick()

    FakeIntersectionObserver.instances = []
    vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
    try {
      const wrapper = mountSection()
      await nextTick()
      await flushPromises()

      const sentinel = wrapper.find('[data-testid="git-history-sentinel"]')
      expect(sentinel.exists()).toBe(true)
      // The section re-observes after each render; the newest observer is live.
      const { instances } = FakeIntersectionObserver
      const observer = instances[instances.length - 1]
      assert.exists(observer)
      expect([...observer.observed]).toContain(sentinel.element)

      getHistory.mockResolvedValue({
        ok: true,
        repo_path: '/workspace/repo-app',
        commits: [],
        has_more: false,
        history_skip: 4,
        history_limit: 50,
      })
      const loadSpy = vi.spyOn(store, 'loadMoreHistory')
      // Fire twice while the first request is in flight — only one call.
      observer.fire(true)
      observer.fire(true)
      await flushPromises()
      await nextTick()

      expect(loadSpy.mock.calls.length).toBe(1)
      expect(getHistory).toHaveBeenCalledTimes(1)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
