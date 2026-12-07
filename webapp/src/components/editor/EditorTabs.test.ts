import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { readEditorFile } from '@/services/editor.api'
import { readGitFileContent } from '@/services/git.api'
import { useEditorStore } from '@/stores/editor'
import EditorTabs from './EditorTabs.vue'

enableAutoUnmount(afterEach)

vi.mock('@/services/editor.api', () => ({ readEditorFile: vi.fn(), saveEditorFile: vi.fn() }))
vi.mock('@/services/git.api', () => ({ readGitFileContent: vi.fn() }))
vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))
vi.mock('@/components/ui/sidebar', () => ({ SidebarTrigger: { template: '<span />' } }))

const WS = 'tabs-ws'

/** Opens `/r/a.ts`, its staged diff and a commit diff; the commit tab is active. */
async function openTabs() {
  const store = useEditorStore()
  await store.openFile(WS, '/r/a.ts')
  await store.openDiff({ workspaceId: WS, repoPath: '/r', path: 'b.ts', staged: true })
  await store.openCommitDiff({
    workspaceId: WS,
    repoPath: '/r',
    path: 'c.ts',
    commitHash: '0123456789abcdef',
  })
  return store
}

function mountTabs(props: { chatOpen?: boolean } = {}) {
  return mount(EditorTabs, { props, attachTo: document.body })
}

function tabs(wrapper: ReturnType<typeof mountTabs>) {
  return wrapper.findAll('[role="tab"]')
}

function selected(wrapper: ReturnType<typeof mountTabs>): string {
  return wrapper.get('[role="tab"][aria-selected="true"]').text()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(readEditorFile).mockImplementation((_ws, path) =>
    Promise.resolve({ path, content: 'text', revision: 'r1' }),
  )
  vi.mocked(readGitFileContent).mockResolvedValue({
    ok: true,
    content: 'side',
    revision: 'x',
    exists: true,
  })
})

describe('EditorTabs', () => {
  it('labels file, index and commit tabs and selects one', async () => {
    await openTabs()
    const wrapper = mountTabs()
    expect(tabs(wrapper).map((tab) => tab.text())).toEqual(['a.ts', 'b.tsIndex', 'c.ts0123456'])
    expect(selected(wrapper)).toBe('c.ts0123456')
    await tabs(wrapper)[0]?.trigger('click')
    expect(selected(wrapper)).toBe('a.ts')
    expect(tabs(wrapper)[0]?.attributes('tabindex')).toBe('0')
    expect(tabs(wrapper)[1]?.attributes('tabindex')).toBe('-1')
  })

  it('moves between tabs with the arrow, Home and End keys', async () => {
    await openTabs()
    const wrapper = mountTabs()
    const keys: [string, string][] = [
      ['ArrowRight', 'a.ts'],
      ['ArrowLeft', 'c.ts0123456'],
      ['Home', 'a.ts'],
      ['End', 'c.ts0123456'],
      ['ArrowLeft', 'b.tsIndex'],
    ]
    for (const [key, expected] of keys) {
      await wrapper.get('[role="tab"][aria-selected="true"]').trigger('keydown', { key })
      await flushPromises()
      expect(selected(wrapper)).toBe(expected)
      expect(document.activeElement?.textContent).toBe(expected)
    }
    await wrapper.get('[role="tab"][aria-selected="true"]').trigger('keydown', { key: 'a' })
    expect(selected(wrapper)).toBe('b.tsIndex')
  })

  it('closes tabs with the close button, Delete or a middle click', async () => {
    await openTabs()
    const wrapper = mountTabs()
    await wrapper.findAll('[data-testid="editor-tab-close"]')[0]?.trigger('click')
    expect(tabs(wrapper).map((tab) => tab.text())).toEqual(['b.tsIndex', 'c.ts0123456'])
    await tabs(wrapper)[0]?.trigger('keydown', { key: 'Delete' })
    expect(tabs(wrapper)).toHaveLength(1)
    await wrapper.get('[role="tablist"] > div').trigger('mousedown', { button: 1 })
    expect(tabs(wrapper)).toHaveLength(0)
  })

  it('saves only a dirty, writable buffer and marks it', async () => {
    const store = await openTabs()
    const wrapper = mountTabs()
    expect(wrapper.get('[data-testid="editor-save"]').attributes('disabled')).toBeDefined()
    const [file] = store.tabs
    if (!file) throw new Error('no file tab')
    store.activateTab(file.id)
    await flushPromises()
    expect(wrapper.get('[data-testid="editor-save"]').attributes('disabled')).toBeDefined()
    store.updateContent(file.id, 'edited')
    await flushPromises()
    expect(wrapper.find('[data-testid="editor-tab-dirty"]').exists()).toBe(true)
    expect(wrapper.find('[aria-label="Close a.ts (unsaved changes)"]').exists()).toBe(true)
    const save = wrapper.get('[data-testid="editor-save"]')
    expect(save.attributes('disabled')).toBeUndefined()
    await save.trigger('click')
    expect(wrapper.emitted('save')).toHaveLength(1)
  })

  it('needs an open tab for reload and download and toggles chat and tools', async () => {
    const empty = mountTabs({ chatOpen: true })
    expect(empty.get('[aria-label="Reload from disk"]').attributes('disabled')).toBeDefined()
    expect(empty.get('[aria-label="Download file"]').attributes('disabled')).toBeDefined()
    await empty.get('[aria-label="Close chat"]').trigger('click')
    await empty.get('[data-testid="workspace-chat-header-toggle-side-panel"]').trigger('click')
    expect(empty.emitted('toggle-chat')).toHaveLength(1)
    expect(empty.emitted('toggle-side-panel')).toHaveLength(1)

    await openTabs()
    const wrapper = mountTabs()
    await wrapper.get('[aria-label="Reload from disk"]').trigger('click')
    await wrapper.get('[aria-label="Download file"]').trigger('click')
    expect(wrapper.emitted('reload')).toHaveLength(1)
    expect(wrapper.emitted('download')).toHaveLength(1)
    expect(wrapper.get('[aria-label="Open chat"]').attributes('aria-pressed')).toBe('false')
  })
})
