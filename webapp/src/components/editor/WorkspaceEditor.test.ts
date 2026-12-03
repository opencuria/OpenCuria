import { afterEach, assert, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, ref } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import EditorTabs from './EditorTabs.vue'
import WorkspaceEditor from './WorkspaceEditor.vue'
import { useEditorStore } from '@/stores/editor'
import { ApiRequestError } from '@opencuria/client/api'
import { readEditorFile, saveEditorFile } from '@/services/editor.api'
import { readGitFileContent } from '@/services/git.api'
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
vi.mock('@/lib/monaco', () => ({ disposeMonacoModel: vi.fn() }))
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
  const found = wrapper.findAll('button').find((button) => button.text() === label)
  assert.exists(found, `Missing ${label} button`)
  return found
}

function activeTab(store: ReturnType<typeof useEditorStore>) {
  const tab = store.activeTab
  assert.exists(tab)
  return tab
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(readEditorFile).mockImplementation((_workspace, path) =>
    Promise.resolve({ path, content: 'before\n', revision: 'revision-1' }),
  )
  vi.mocked(saveEditorFile).mockImplementation((_workspace, path, content) =>
    Promise.resolve({ path, content, revision: 'revision-2' }),
  )
  vi.mocked(readGitFileContent).mockImplementation((_workspace, _repo, _path, revision) =>
    Promise.resolve({
      ok: true,
      content: revision === 'worktree' ? 'after\n' : 'before\n',
      revision: `${revision}-revision`,
      exists: true,
    }),
  )
  resetWorkspaceFiles()
})

describe('editor tabs and unsaved-close dialog', () => {
  it('saves a dirty file before closing it and refreshes Git', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    store.updateContent(activeTab(store).id, 'saved draft\n')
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
    store.updateContent(activeTab(store).id, 'draft\n')
    const wrapper = mount(frame)
    await flushPromises()
    await wrapper.find('[data-testid="editor-tab-close"]').trigger('click')
    await buttons(wrapper, 'Cancel').trigger('click')
    expect(activeTab(store).content).toBe('draft\n')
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
    store.updateContent(activeTab(store).id, 'draft\n')
    const wrapper = mount(frame)
    await flushPromises()
    await wrapper.find('[data-testid="editor-tab-close"]').trigger('click')
    await buttons(wrapper, 'Save').trigger('click')
    await flushPromises()
    expect(activeTab(store).content).toBe('draft\n')
    expect(wrapper.find('[data-testid="editor-unsaved-dialog"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="editor-save-error"]').text()).toContain('Disk full')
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
      expect(preview?.attributes('aria-pressed')).toBe('true')
      expect(source?.attributes('aria-pressed')).toBe('false')
    },
  )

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

  it('requires confirmation before reloading a dirty draft', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    store.updateContent(activeTab(store).id, 'draft\n')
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
