import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, nextTick, ref } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import EditorTabs from './EditorTabs.vue'
import WorkspaceEditor from './WorkspaceEditor.vue'
import { useEditorStore } from '@/stores/editor'
import { ApiRequestError } from '@opencuria/client/api'
import { readEditorFile, saveEditorFile } from '@/services/editor.api'
import { readGitFileContent, runGitOperation } from '@/services/git.api'
import {
  makeFileLink,
  resetWorkspaceFiles,
  workspaceFiles,
} from '@/services/workspaceFiles.fixtures'

enableAutoUnmount(afterEach)

const mocks = vi.hoisted(() => ({
  refreshGit: vi.fn().mockResolvedValue(undefined),
  downloadFile: vi.fn(),
}))

vi.mock('@/services/editor.api', () => ({
  readEditorFile: vi.fn(),
  saveEditorFile: vi.fn(),
}))
vi.mock('@/services/git.api', () => ({
  readGitFileContent: vi.fn(),
  runGitOperation: vi.fn(),
}))
vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))
vi.mock('@/lib/monaco', () => ({ disposeMonacoModel: vi.fn(), disposeMonacoModels: vi.fn() }))
vi.mock('./MonacoEditor.vue', () => ({
  __esModule: true,
  default: {
    name: 'MonacoEditor',
    props: [
      'modelValue',
      'original',
      'path',
      'modelKey',
      'readOnly',
      'diff',
      'staged',
      'gitActionsEnabled',
      'busy',
    ],
    emits: ['update:modelValue', 'save', 'stage', 'discard'],
    template: '<div data-testid="monaco-stub" />',
  },
}))
vi.mock('@/components/ui/sidebar', () => ({
  SidebarTrigger: { template: '<button aria-label="Toggle sidebar" />' },
}))
vi.mock('@/components/files/WorkspaceFileIcon.vue', () => ({ default: { template: '<span />' } }))
vi.mock('@/components/chat/SidePanelToggle.vue', () => ({
  default: {
    name: 'SidePanelToggle',
    props: ['open'],
    emits: ['toggle'],
    template: '<button aria-label="Toggle tools" @click="$emit(\'toggle\')" />',
  },
}))
vi.mock('@/components/ui/dialog', () => {
  const content = { template: '<div><slot /></div>' }
  return {
    Dialog: { props: ['open'], template: '<div v-if="open"><slot /></div>' },
    DialogContent: content,
    DialogDescription: content,
    DialogFooter: content,
    DialogHeader: content,
    DialogTitle: content,
  }
})
vi.mock('@/stores/fileExplorer', () => ({
  useFileExplorerStore: () => ({
    downloadFile: mocks.downloadFile,
  }),
}))
vi.mock('@/stores/git', () => ({ useGitStore: () => ({ refresh: mocks.refreshGit }) }))

const WS = 'editor-ui-workspace'
const FILE = '/workspace/repo/a.ts'
const frame = defineComponent({
  components: { EditorTabs, WorkspaceEditor },
  setup: () => ({ editor: ref<InstanceType<typeof WorkspaceEditor>>() }),
  template:
    '<EditorTabs @save="editor?.save()" @reload="editor?.reload()" @download="editor?.download()" /><WorkspaceEditor ref="editor" />',
})

function buttons(wrapper: ReturnType<typeof mount>, label: string) {
  return wrapper.findAll('button').find((button) => button.text() === label)!
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => { resolve = done })
  return { promise, resolve }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(readEditorFile).mockImplementation(async (_workspace, path) => ({
    path,
    content: 'before\n',
    revision: 'revision-1',
  }))
  vi.mocked(saveEditorFile).mockImplementation(async (_workspace, path, content) => ({
    path,
    content,
    revision: 'revision-2',
  }))
  vi.mocked(readGitFileContent).mockImplementation(async (_workspace, _repo, _path, revision) => ({
    ok: true,
    content: revision === 'worktree' ? 'after\n' : 'before\n',
    revision: `${revision}-revision`,
    exists: true,
  }))
  resetWorkspaceFiles()
})

describe('editor tabs and unsaved-close dialog', () => {
  it('switches files with accessible tabs and shows the dirty dot in place of the close icon', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const first = store.activeTab!.id
    await store.openFile(WS, '/workspace/repo/b.ts')
    store.updateContent(first, 'draft\n')
    const wrapper = mount(frame)
    await flushPromises()
    const tabs = wrapper.findAll('[role="tab"]')
    expect(tabs.map((tab) => tab.text())).toEqual(['a.ts', 'b.ts'])
    expect(tabs[1]!.attributes('aria-selected')).toBe('true')
    expect(wrapper.findAll('[data-testid="editor-tab-dirty"]')).toHaveLength(1)
    expect(wrapper.find('[data-dirty="true"]').attributes('aria-label')).toBe(
      'Close a.ts (unsaved changes)',
    )
    await tabs[1]!.trigger('keydown', { key: 'ArrowLeft' })
    expect(store.activeTab!.id).toBe(first)
    expect(wrapper.find('[role="tab"][aria-selected="true"]').text()).toBe('a.ts')
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).props('modelValue')).toBe('draft\n')
  })

  it('saves a dirty file before closing it and refreshes Git', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    store.updateContent(store.activeTab!.id, 'saved draft\n')
    const wrapper = mount(frame)
    await flushPromises()
    await wrapper.find('[data-testid="editor-tab-close"]').trigger('click')
    expect(wrapper.find('[data-testid="editor-unsaved-dialog"]').text()).toContain(
      'Save changes to a.ts?',
    )
    await buttons(wrapper, 'Save').trigger('click')
    await flushPromises()
    expect(saveEditorFile).toHaveBeenCalledWith(WS, FILE, 'saved draft\n', 'revision-1')
    expect(store.tabs).toHaveLength(0)
    expect(wrapper.find('[data-testid="editor-unsaved-dialog"]').exists()).toBe(false)
    expect(mocks.refreshGit).toHaveBeenCalledWith({ silent: true, force: true })
  })

  it('discards only after choosing Don’t save, and Cancel retains the draft', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    store.updateContent(store.activeTab!.id, 'draft\n')
    const wrapper = mount(frame)
    await flushPromises()
    await wrapper.find('[data-testid="editor-tab-close"]').trigger('click')
    await buttons(wrapper, 'Cancel').trigger('click')
    expect(store.activeTab!.content).toBe('draft\n')
    expect(store.pendingCloseId).toBeNull()
    await wrapper.find('[data-testid="editor-tab-close"]').trigger('click')
    await buttons(wrapper, "Don't save").trigger('click')
    expect(store.tabs).toHaveLength(0)
    expect(saveEditorFile).not.toHaveBeenCalled()
  })

  it('keeps the dialog and draft when saving fails', async () => {
    vi.mocked(saveEditorFile).mockRejectedValueOnce(new Error('Disk full'))
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    store.updateContent(store.activeTab!.id, 'draft\n')
    const wrapper = mount(frame)
    await flushPromises()
    await wrapper.find('[data-testid="editor-tab-close"]').trigger('click')
    await buttons(wrapper, 'Save').trigger('click')
    await flushPromises()
    expect(store.activeTab!.content).toBe('draft\n')
    expect(wrapper.find('[data-testid="editor-unsaved-dialog"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="editor-save-error"]').text()).toContain('Disk full')
  })

  it('emits chat toggles without hiding the editor or changing the active draft', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    store.updateContent(store.activeTab!.id, 'draft\n')
    const activeId = store.activeTab!.id
    const wrapper = mount(EditorTabs)
    const open = wrapper.find('[aria-label="Open chat"]')
    expect(open.attributes('aria-pressed')).toBe('false')
    await open.trigger('click')
    expect(wrapper.emitted('toggle-chat')).toHaveLength(1)
    expect(store.isOpen).toBe(true)
    expect(store.activeTab).toMatchObject({ id: activeId, content: 'draft\n', dirty: true })
    await wrapper.setProps({ chatOpen: true })
    const close = wrapper.find('[aria-label="Close chat"]')
    expect(close.attributes('aria-pressed')).toBe('true')
    await close.trigger('click')
    expect(wrapper.emitted('toggle-chat')).toHaveLength(2)
  })

  it('reflects the visible sidebar and delegates its toggle to the parent', async () => {
    const wrapper = mount(EditorTabs)
    const toggle = wrapper.findComponent({ name: 'SidePanelToggle' })
    expect(toggle.props('open')).toBe(false)
    await wrapper.setProps({ sidePanelOpen: true, chatOpen: true })
    expect(toggle.props('open')).toBe(true)
    await toggle.trigger('click')
    expect(wrapper.emitted('toggle-side-panel')).toHaveLength(1)
  })
})

describe('workspace editor content states and commands', () => {
  it.each(['README.md', 'guide.MD', 'notes.markdown'])(
    'opens %s in Markdown preview with the view controls in the status bar',
    async (filename) => {
      vi.mocked(readEditorFile).mockResolvedValueOnce({
        path: `/workspace/repo/docs/${filename}`,
        content: '# Hello\n\n**Markdown** preview',
        revision: 'markdown-1',
      })
      const store = useEditorStore()
      await store.openFile(WS, `/workspace/repo/docs/${filename}`)
      const wrapper = mount(frame)
      await flushPromises()
      expect(wrapper.get('[data-testid="editor-markdown-preview"] h1').text()).toBe('Hello')
      expect(wrapper.get('strong').text()).toBe('Markdown')
      expect(wrapper.findComponent({ name: 'MonacoEditor' }).exists()).toBe(false)
      const status = wrapper.get('[data-testid="editor-status-bar"]')
      expect(status.find('[aria-label="Markdown view"]').exists()).toBe(true)
      const [preview, source] = status.findAll('button')
      expect(preview!.attributes('aria-pressed')).toBe('true')
      expect(source!.attributes('aria-pressed')).toBe('false')
    },
  )

  it('previews the latest draft and retains the view per tab, including after remounting', async () => {
    const store = useEditorStore()
    await store.openFile(WS, '/workspace/repo/README.md')
    const first = store.activeTab!.id
    const wrapper = mount(frame)
    await flushPromises()
    await buttons(wrapper, 'Source').trigger('click')
    await flushPromises()
    const monaco = wrapper.findComponent({ name: 'MonacoEditor' })
    expect(monaco.props('readOnly')).toBe(false)
    monaco.vm.$emit('update:modelValue', '# Unsaved draft\n')
    await buttons(wrapper, 'Preview').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="editor-markdown-preview"] h1').text()).toBe('Unsaved draft')
    expect(store.activeTab).toMatchObject({ dirty: true, content: '# Unsaved draft\n' })
    expect(saveEditorFile).not.toHaveBeenCalled()

    await buttons(wrapper, 'Source').trigger('click')
    await store.openFile(WS, '/workspace/repo/other.md')
    await flushPromises()
    expect(wrapper.find('[data-testid="editor-markdown-preview"]').exists()).toBe(true)
    store.activateTab(first)
    await flushPromises()
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).props('modelValue')).toBe('# Unsaved draft\n')
    wrapper.unmount()
    const reopened = mount(frame)
    await flushPromises()
    expect(buttons(reopened, 'Source').attributes('aria-pressed')).toBe('true')
    expect(reopened.findComponent({ name: 'MonacoEditor' }).props('modelValue')).toBe('# Unsaved draft\n')
  })

  it('loads images using the Markdown document’s workspace and directory', async () => {
    vi.mocked(readEditorFile).mockResolvedValueOnce({
      path: '/workspace/repo/docs/README.md',
      content: '![Screenshot](../assets/screen%20shot.png)\n\n![Logo](/workspace/logo.png)',
      revision: 'markdown-1',
    })
    const store = useEditorStore()
    await store.openFile(WS, '/workspace/repo/docs/README.md')
    const wrapper = mount(frame)
    await flushPromises()
    const files = workspaceFiles()
    expect(files.link).toHaveBeenCalledWith(
      WS,
      '/workspace/repo/assets/screen shot.png',
      expect.any(AbortSignal),
    )
    expect(files.link).toHaveBeenCalledWith(WS, '/workspace/logo.png', expect.any(AbortSignal))
    expect(wrapper.findAll('[data-testid="editor-markdown-preview"] img')).toHaveLength(2)
  })

  it('keeps source access when a Markdown image cannot be loaded', async () => {
    vi.mocked(readEditorFile).mockResolvedValueOnce({
      path: '/workspace/README.md', content: '# Guide\n\n![Missing](missing.png)', revision: 'markdown-1',
    })
    workspaceFiles().link.mockRejectedValueOnce(new Error('File not found'))
    const store = useEditorStore()
    await store.openFile(WS, '/workspace/README.md')
    const wrapper = mount(frame)
    await flushPromises()
    expect(wrapper.get('h1').text()).toBe('Guide')
    expect(wrapper.get('[data-testid="harness-markdown-media-fallback"]').text()).toBe('Missing')
    await buttons(wrapper, 'Source').trigger('click')
    await flushPromises()
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).props('modelValue')).toContain('missing.png')
  })

  it('keeps Markdown diffs and ordinary text in Monaco without preview controls', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const wrapper = mount(frame)
    await flushPromises()
    expect(wrapper.find('[aria-label="Markdown view"]').exists()).toBe(false)
    await store.openDiff(WS, '/workspace/repo', 'README.md')
    await flushPromises()
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).props('diff')).toBe(true)
    expect(wrapper.find('[aria-label="Markdown view"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="editor-markdown-preview"]').exists()).toBe(false)
  })

  it('keeps file commands in the tab strip and runs them against the active tab', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const fileId = store.activeTab!.id
    const wrapper = mount(frame)
    await flushPromises()
    const tabs = wrapper.find('[data-testid="editor-tabs"]')
    const editor = wrapper.find('[data-testid="workspace-editor"]')
    expect(editor.find('[aria-label="Save file"]').exists()).toBe(false)
    expect(editor.find('[aria-label="Reload from disk"]').exists()).toBe(false)
    expect(editor.find('[aria-label="Download file"]').exists()).toBe(false)
    const saveButton = tabs.find('[aria-label="Save file"]')
    expect(saveButton.attributes('disabled')).toBeDefined()
    store.updateContent(fileId, 'saved from toolbar\n')
    await nextTick()
    expect(saveButton.attributes('disabled')).toBeUndefined()
    await saveButton.trigger('click')
    await flushPromises()
    expect(saveEditorFile).toHaveBeenCalledWith(WS, FILE, 'saved from toolbar\n', 'revision-1')
    expect(store.activeTab?.dirty).toBe(false)
    await tabs.find('[aria-label="Download file"]').trigger('click')
    expect(mocks.downloadFile).toHaveBeenLastCalledWith(WS, FILE)
    await store.openDiff(WS, '/workspace/repo', 'nested/b.ts')
    await nextTick()
    await tabs.find('[aria-label="Download file"]').trigger('click')
    expect(mocks.downloadFile).toHaveBeenLastCalledWith(WS, '/workspace/repo/nested/b.ts')
    store.activateTab(fileId)
    await nextTick()
    await tabs.find('[aria-label="Reload from disk"]').trigger('click')
    await flushPromises()
    expect(store.activeTab?.content).toBe('before\n')
  })

  it('renders an initial loading state and keeps the editor when a reload fails', async () => {
    let finish!: (value: { path: string; content: string; revision: string }) => void
    vi.mocked(readEditorFile).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    const store = useEditorStore()
    const pending = store.openFile(WS, FILE)
    const wrapper = mount(WorkspaceEditor)
    expect(wrapper.find('[data-testid="editor-loading"]').exists()).toBe(true)
    finish({ path: FILE, content: 'loaded\n', revision: 'loaded-revision' })
    await pending
    await flushPromises()
    expect(wrapper.find('[data-testid="editor-loading"]').exists()).toBe(false)
    const monaco = wrapper.findComponent({ name: 'MonacoEditor' })
    expect(monaco.props('modelValue')).toBe('loaded\n')
    vi.mocked(readEditorFile).mockRejectedValueOnce(new Error('Runner disconnected'))
    await store.reloadTab(store.activeTab!.id)
    await nextTick()
    expect(wrapper.find('[data-testid="editor-save-error"]').text()).toContain('Runner disconnected')
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).vm).toBe(monaco.vm)
    expect(monaco.props('modelValue')).toBe('loaded\n')
    await buttons(wrapper, 'Reload').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="editor-save-error"]').exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).vm).toBe(monaco.vm)
    expect(monaco.props('modelValue')).toBe('before\n')
  })

  it('supports retry after the initial read fails', async () => {
    vi.mocked(readEditorFile).mockRejectedValueOnce(new Error('Runner disconnected'))
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const wrapper = mount(WorkspaceEditor)
    expect(wrapper.find('[data-testid="editor-error"]').text()).toContain('Runner disconnected')
    expect(wrapper.find('[data-testid="monaco-stub"]').exists()).toBe(false)
    await buttons(wrapper, 'Retry').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="editor-error"]').exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).props('modelValue')).toBe('before\n')
  })

  it.each([
    ['staging', 'stage', false, 'stage_patch'],
    ['reverting', 'discard', false, 'discard_patch'],
    ['unstaging', 'stage', true, 'unstage_patch'],
  ] as const)('keeps the same editor throughout %s a selected line', async (_label, event, staged, operation) => {
    const before = 'before\nsecond before\n'
    const after = 'after\nsecond after\n'
    vi.mocked(readGitFileContent).mockImplementation(async (_ws, _repo, _path, revision) => ({
      ok: true,
      content: revision === 'head' || (revision === 'index' && !staged) ? before : after,
      revision: `${revision}-revision`,
      exists: true,
    }))
    const store = useEditorStore()
    await store.openDiff(WS, '/workspace/repo', 'a.ts', staged)
    const wrapper = mount(WorkspaceEditor)
    await flushPromises()
    const monaco = wrapper.findComponent({ name: 'MonacoEditor' })
    const documentRead = deferred<Awaited<ReturnType<typeof readEditorFile>>>()
    const diffReads = deferred<void>()
    const nextIndex = staged ? 'before\nsecond after\n' : event === 'stage' ? 'after\nsecond before\n' : before
    const nextWorktree = event === 'discard' ? 'before\nsecond after\n' : after
    if (!staged) vi.mocked(readEditorFile).mockReturnValueOnce(documentRead.promise)
    vi.mocked(readGitFileContent).mockImplementation(async (_ws, _repo, _path, revision) => {
      await diffReads.promise
      return {
        ok: true,
        content: revision === 'head' ? before : revision === 'index' ? nextIndex : nextWorktree,
        revision: `${revision}-updated`,
        exists: true,
      }
    })

    monaco.vm.$emit(event, {
      originalStart: 1, originalEnd: 3, modifiedStart: 1, modifiedEnd: 3,
      selection: { side: 'modified', startLine: 1, endLine: 2 },
    })
    await flushPromises()
    expect(runGitOperation).toHaveBeenCalledWith(WS, expect.objectContaining({ operation }))
    expect(store.activeTab?.loading).toBe(true)
    expect(wrapper.find('[data-testid="editor-loading"]').exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).vm).toBe(monaco.vm)
    expect(monaco.props()).toMatchObject({ modelValue: after, readOnly: true, busy: true })

    if (!staged) {
      documentRead.resolve({ path: FILE, content: nextWorktree, revision: 'worktree-updated' })
      await flushPromises()
      expect(store.activeTab?.loading).toBe(true)
      expect(wrapper.find('[data-testid="editor-loading"]').exists()).toBe(false)
      expect(wrapper.findComponent({ name: 'MonacoEditor' }).vm).toBe(monaco.vm)
      expect(monaco.props('busy')).toBe(true)
    }
    diffReads.resolve()
    await flushPromises()
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).vm).toBe(monaco.vm)
    expect(monaco.props()).toMatchObject({
      modelValue: staged ? nextIndex : nextWorktree,
      original: staged ? before : nextIndex,
      readOnly: staged,
      busy: false,
    })
  })

  it('keeps the loaded diff visible when a partial operation is stale', async () => {
    const store = useEditorStore()
    await store.openDiff(WS, '/workspace/repo', 'a.ts')
    const wrapper = mount(WorkspaceEditor)
    await flushPromises()
    const monaco = wrapper.findComponent({ name: 'MonacoEditor' })
    vi.mocked(runGitOperation).mockRejectedValueOnce(
      new ApiRequestError(409, 'Changed', 'stale_document'),
    )
    monaco.vm.$emit('stage', { originalStart: 1, originalEnd: 2, modifiedStart: 1, modifiedEnd: 2 })
    await flushPromises()
    expect(wrapper.find('[data-testid="editor-save-error"]').text()).toContain('Reload the diff')
    expect(wrapper.findComponent({ name: 'MonacoEditor' }).vm).toBe(monaco.vm)
    expect(monaco.props('modelValue')).toBe('after\n')
  })

  it('routes buffer edits, save shortcuts and diff actions to the shared store', async () => {
    const store = useEditorStore()
    await store.openDiff(WS, '/workspace/repo', 'a.ts')
    const wrapper = mount(WorkspaceEditor)
    await flushPromises()
    const monaco = wrapper.findComponent({ name: 'MonacoEditor' })
    expect(monaco.props()).toMatchObject({
      diff: true,
      staged: false,
      readOnly: false,
      gitActionsEnabled: true,
      original: 'before\n',
      modelValue: 'after\n',
    })
    monaco.vm.$emit('update:modelValue', 'edited\n')
    await nextTick()
    expect(monaco.props('gitActionsEnabled')).toBe(false)
    const event = new KeyboardEvent('keydown', { key: 's', ctrlKey: true, cancelable: true })
    document.dispatchEvent(event)
    await flushPromises()
    expect(event.defaultPrevented).toBe(true)
    expect(saveEditorFile).toHaveBeenCalledWith(WS, FILE, 'edited\n', 'worktree-revision')
    const apply = vi.spyOn(store, 'applyChange').mockResolvedValue(true)
    const range = { originalStart: 1, originalEnd: 2, modifiedStart: 1, modifiedEnd: 2 }
    monaco.vm.$emit('stage', range)
    await flushPromises()
    expect(apply).toHaveBeenLastCalledWith(store.activeTab!.id, 'stage', range)
    monaco.vm.$emit('discard', range)
    await flushPromises()
    expect(apply).toHaveBeenLastCalledWith(store.activeTab!.id, 'revert', range)
  })

  it('requires confirmation before reloading a dirty draft', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    store.updateContent(store.activeTab!.id, 'draft\n')
    const wrapper = mount(frame)
    await flushPromises()
    await wrapper.find('[aria-label="Reload from disk"]').trigger('click')
    expect(readEditorFile).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="editor-unsaved-dialog"]').text()).toContain(
      'Discard changes and reload?',
    )
    await buttons(wrapper, 'Discard and reload').trigger('click')
    await flushPromises()
    expect(store.activeTab).toMatchObject({ content: 'before\n', dirty: false })
    expect(wrapper.find('[data-testid="editor-unsaved-dialog"]').exists()).toBe(false)
  })

  it.each(['image.png', 'document.pdf', 'binary.dat'])(
    'keeps %s previews read-only outside Monaco',
    async (filename) => {
      if (filename.endsWith('.dat')) {
        vi.mocked(readEditorFile).mockRejectedValueOnce(
          new ApiRequestError(422, 'Binary', 'binary_file'),
        )
        workspaceFiles().readBytes.mockResolvedValueOnce({
          link: makeFileLink(`/workspace/${filename}`),
          bytes: new TextEncoder().encode('\0binary'),
          truncated: false,
        })
      }
      const store = useEditorStore()
      await store.openFile(WS, `/workspace/${filename}`)
      const wrapper = mount(frame)
      await flushPromises()
      expect(wrapper.find('[data-testid="monaco-stub"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="editor-save"]').attributes('disabled')).toBeDefined()
      const url = `https://files.test/content/workspace/${filename}`
      if (filename.endsWith('.png')) expect(wrapper.find('img').attributes('src')).toBe(url)
      else if (filename.endsWith('.pdf')) expect(wrapper.find('iframe').attributes('src')).toBe(url)
      else {
        const binary = wrapper.get('[data-testid="editor-binary"]')
        expect(binary.text()).toContain('Binary file · 1.0 KB')
        await binary.get('button').trigger('click')
        expect(mocks.downloadFile).toHaveBeenLastCalledWith(WS, `/workspace/${filename}`)
      }
    },
  )
})
