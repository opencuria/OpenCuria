import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { GitCommit } from '@opencuria/chat-core/gitTypes'

import { makeRepoSnapshot } from '@/stores/git.fixtures'
import GitGraphRow from './GitGraphRow.vue'
import { serveGitRepos } from './gitApi.fixtures'
import { stashCommit } from './gitCommits.fixtures'
import { boundGitStore, headCommit } from './gitStore.fixtures'

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

const stubs = {
  ContextMenu: { template: '<div><slot /></div>' },
  ContextMenuTrigger: { template: '<div><slot /></div>' },
  GitCommitMenu: {
    name: 'GitCommitMenu',
    props: ['commit', 'unborn'],
    emits: ['create-branch', 'create-branch-from-stash', 'drop-stash'],
    template: '<div />',
  },
  GitRefGroupBadge: {
    name: 'GitRefGroupBadge',
    props: ['group', 'colour', 'busy', 'detached'],
    emits: ['rename', 'delete', 'merge'],
    template: '<button class="ref-badge">{{ group.local?.name }}</button>',
  },
  GitCommitDetailsView: {
    props: ['hash'],
    template: '<div data-testid="details">{{ hash }}</div>',
  },
}

const Table = {
  components: { GitGraphRow },
  props: ['commit'],
  emits: ['forwarded'],
  template: `<table><tbody><GitGraphRow :commit="commit" :colour="2" :vertex-colour="3"
    :unborn="false" :graph-width="48" :columns="3"
    @rename="$emit('forwarded', 'rename', $event)"
    @merge="(direction, name) => $emit('forwarded', 'merge', direction, name)"
    @create-branch="$emit('forwarded', 'create-branch', $event)"
    @drop-stash="$emit('forwarded', 'drop-stash', $event)" /></tbody></table>`,
}

function mountRow(commit: GitCommit) {
  return mount(Table, { props: { commit }, global: { stubs } })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  serveGitRepos()
})

describe('GitGraphRow', () => {
  it('shows the head commit bold with its branch badges', async () => {
    const store = await boundGitStore()
    const commit = headCommit(store)
    const wrapper = mountRow(commit)
    const row = wrapper.get('[data-testid="git-graph-row"]')
    expect(row.attributes('data-hash')).toBe(commit.hash)
    expect(row.attributes('data-color')).toBe('3')
    expect(row.get(`[title="${commit.message}"]`).classes()).toContain('font-medium')
    expect(wrapper.findAll('.ref-badge').map((badge) => badge.text())).toEqual(
      store.refGroupsFor(commit.hash).map((group) => group.local?.name ?? ''),
    )
  })

  it('toggles the details by click or Enter, not by clicks on its buttons', async () => {
    const store = await boundGitStore()
    const wrapper = mountRow(headCommit(store))
    const row = wrapper.get('[data-testid="git-graph-row"]')
    await wrapper.get('.ref-badge').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="git-commit-details-row"]').exists()).toBe(false)
    await row.trigger('click')
    await flushPromises()
    const details = wrapper.get('[data-testid="git-commit-details-row"] td')
    expect(details.attributes('colspan')).toBe('3')
    expect((details.element as HTMLElement).style.paddingLeft).toBe('48px')
    await row.trigger('keydown', { key: 'a' })
    await flushPromises()
    expect(wrapper.find('[data-testid="git-commit-details-row"]').exists()).toBe(true)
    await row.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.find('[data-testid="git-commit-details-row"]').exists()).toBe(false)
    await row.trigger('keydown', { key: ' ' })
    await flushPromises()
    expect(store.expandedCommitHash).toBe(headCommit(store).hash)
  })

  it('puts a HEAD badge first on a detached head', async () => {
    serveGitRepos([makeRepoSnapshot({ currentBranch: null, headHash: 'f4a9c21' })])
    const store = await boundGitStore()
    const commit = store.currentRepo?.commits.find((candidate) => candidate.hash === 'f4a9c21')
    if (!commit) throw new Error('no head commit')
    const badges = mountRow(commit).findAll('.ref-badge')
    expect(badges[0]?.text()).toBe('HEAD')
    expect(badges.length).toBe(store.refGroupsFor('f4a9c21').length + 1)
  })

  it('labels stash rows and forwards menu and badge actions', async () => {
    await boundGitStore()
    const wrapper = mountRow(stashCommit(1))
    expect(wrapper.get('[data-testid="git-stash-tag-stash@{1}"]').text()).toBe('@{1}')
    wrapper.getComponent(stubs.GitCommitMenu).vm.$emit('drop-stash', 'stash@{1}')
    wrapper.getComponent(stubs.GitCommitMenu).vm.$emit('create-branch', 'wip1')
    expect(wrapper.emitted('forwarded')).toEqual([
      ['drop-stash', 'stash@{1}'],
      ['create-branch', 'wip1'],
    ])
  })

  it('forwards branch badge actions', async () => {
    const store = await boundGitStore()
    const wrapper = mountRow(headCommit(store))
    const badge = wrapper.getComponent(stubs.GitRefGroupBadge)
    badge.vm.$emit('rename', 'main')
    badge.vm.$emit('merge', 'into-current', 'feature')
    expect(wrapper.emitted('forwarded')).toEqual([
      ['rename', 'main'],
      ['merge', 'into-current', 'feature'],
    ])
  })
})
