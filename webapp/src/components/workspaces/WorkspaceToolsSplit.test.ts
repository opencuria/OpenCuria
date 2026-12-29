import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { onMounted, onUnmounted, provide, ref } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import WorkspaceToolsSplit from './WorkspaceToolsSplit.vue'
import { useEditorStore } from '@/stores/editor'
import { useSidePanelStore } from '@/stores/sidePanel'
import { useWorkspaceStore } from '@/stores/workspaces'
import { readEditorFile, saveEditorFile } from '@/services/editor.api'
import AppSidebar from '@/components/layout/AppSidebar.vue'
import { SidebarProvider } from '@/components/ui/sidebar'
import { sidebarChatTargetKey } from '@/stores/workspaceLayout'

import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import { readStored, STORED } from '@/lib/browserStorage'
import { present } from '@/components/queries.fixtures'

enableAutoUnmount(afterEach)

const mocks = vi.hoisted(() => ({
  download: vi.fn(),
  reset: vi.fn(),
  refresh: vi.fn(),
  chatMounts: 0,
  chatUnmounts: 0,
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
vi.mock('@/stores/fileExplorer', () => ({
  useFileExplorerStore: () => ({
    reset: mocks.reset,
    downloadFile: mocks.download,
  }),
}))
vi.mock('@/stores/git', () => ({
  useGitStore: () => ({
    reset: mocks.reset,
    refresh: mocks.refresh,
    $onAction: vi.fn(() => vi.fn()),
  }),
}))
vi.mock('@/stores/desktop', () => ({
  useDesktopStore: () => ({ reset: mocks.reset, close: vi.fn() }),
}))
vi.mock('@/components/ui/sidebar', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/components/ui/sidebar')>()),
  SidebarTrigger: { template: '<button aria-label="Toggle sidebar" />' },
}))
vi.mock('@/components/layout/ChatSidebar.vue', () => ({
  default: { template: '<nav data-testid="navigation"><slot name="rail" /></nav>' },
}))
vi.mock('@/components/files/WorkspaceFileIcon.vue', () => ({ default: { template: '<span />' } }))
vi.mock('@/components/editor/MonacoEditor.vue', () => ({
  __esModule: true,
  default: { template: '<div data-testid="monaco-stub" />' },
}))
vi.mock('./DesktopSurface.vue', () => ({ default: { template: '<div />' } }))
vi.mock('./WorkspaceDesktop.vue', () => ({ default: { template: '<div />' } }))

const Chat = {
  setup() {
    const draft = ref('')
    onMounted(() => {
      mocks.chatMounts += 1
    })
    onUnmounted(() => {
      mocks.chatUnmounts += 1
    })
    return { draft }
  },
  template: '<textarea aria-label="Chat draft" v-model="draft" />',
}

async function settle(): Promise<void> {
  await vi.dynamicImportSettled()
  await flushPromises()
}

function mountLayout() {
  return mount(
    {
      components: { AppSidebar, SidebarProvider, WorkspaceToolsSplit, Chat },
      setup() {
        provide(sidebarChatTargetKey, ref<HTMLElement | null>(null))
        return { workspaceId: ref('ws-1'), hostKey: ref(0) }
      },
      template: `<SidebarProvider>
      <AppSidebar />
      <WorkspaceToolsSplit :key="hostKey" :workspace-id="workspaceId">
        <Chat />
      </WorkspaceToolsSplit>
    </SidebarProvider>`,
    },
    {
      attachTo: document.body,
      global: {
        stubs: {
          FileExplorerPanel: { template: '<div data-testid="files-tool" />' },
          WorkspaceTerminal: { template: '<div data-testid="terminal-tool" />' },
        },
      },
    },
  )
}

beforeEach(() => {
  document.cookie = 'sidebar_state=true'
  Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true })
  setActivePinia(createPinia())
  useWorkspaceStore().workspaces = [buildWorkspace({ id: 'ws-1' })]
  vi.clearAllMocks()
  mocks.chatMounts = 0
  mocks.chatUnmounts = 0
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('1024'),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))
  vi.mocked(readEditorFile).mockImplementation((_ws, path) =>
    Promise.resolve({
      path,
      content: 'file\n',
      revision: 'version-1',
    }),
  )
  vi.mocked(saveEditorFile).mockImplementation((_ws, path, content) =>
    Promise.resolve({
      path,
      content,
      revision: 'version-2',
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('editor and sidebar chat layout', () => {
  it('docks the same chat over navigation and back, retaining drafts, edits and tools', async () => {
    const sidePanel = useSidePanelStore()
    sidePanel.open('files')
    const editor = useEditorStore()
    const wrapper = mountLayout()
    await settle()
    const chat = wrapper.get('textarea')
    await chat.setValue('Keep my draft')
    const tool = wrapper.get('[data-testid="files-tool"]').element
    await editor.openFile('ws-1', '/workspace/a.ts')
    editor.updateContent(present(editor.activeTab).id, 'Unsaved file')
    await settle()
    await wrapper.get('[aria-label="Open chat"]').trigger('click')
    await settle()
    await wrapper.get('[aria-label="Move chat to left"]').trigger('click')
    await settle()
    expect(wrapper.get('[data-testid="workspace-left-chat-target"] textarea').element).toBe(
      chat.element,
    )
    expect(wrapper.get('[data-testid="navigation"]').isVisible()).toBe(false)
    expect(wrapper.get('[data-testid="files-tool"]').isVisible()).toBe(true)
    expect(readStored(STORED.chatSide)).toBe('left')
    expect(editor.activeTab).toMatchObject({ content: 'Unsaved file', dirty: true })
    expect((chat.element as HTMLTextAreaElement).value).toBe('Keep my draft')

    await wrapper.get('[aria-label="Move chat to right"]').trigger('click')
    await settle()
    expect(wrapper.get('[data-testid="workspace-side-panel"] textarea').element).toBe(chat.element)
    expect(wrapper.get('[data-testid="navigation"]').isVisible()).toBe(true)
    expect(wrapper.get('[data-testid="files-tool"]').element).toBe(tool)
    expect(mocks.chatMounts).toBe(1)
    expect(mocks.chatUnmounts).toBe(0)
  })

  it('keeps the tools while the runner is away and closes them with the workspace', async () => {
    const workspaces = useWorkspaceStore()
    useSidePanelStore().open('terminal')
    const editor = useEditorStore()
    const wrapper = mountLayout()
    await settle()
    const terminal = wrapper.get('[data-testid="terminal-tool"]').element
    await editor.openFile('ws-1', '/workspace/a.ts')
    await settle()
    const reads = vi.mocked(readEditorFile).mock.calls.length

    // A restart of the runner: the open shell and the open file stay.
    workspaces.updateWorkspaceRunnerOnline('ws-1', false)
    window.dispatchEvent(new Event('focus'))
    await settle()
    expect(wrapper.get('[data-testid="terminal-tool"]').element).toBe(terminal)
    expect(wrapper.find('[data-testid="monaco-stub"]').exists()).toBe(true)
    expect(mocks.reset).not.toHaveBeenCalled()
    expect(readEditorFile).toHaveBeenCalledTimes(reads)

    // The file may have changed meanwhile.
    workspaces.updateWorkspaceRunnerOnline('ws-1', true)
    await settle()
    expect(readEditorFile).toHaveBeenCalledTimes(reads + 1)

    workspaces.workspaces = [buildWorkspace({ id: 'ws-1', status: 'stopped' })]
    await settle()
    expect(wrapper.find('[data-testid="terminal-tool"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="monaco-stub"]').exists()).toBe(false)
    expect(mocks.reset).toHaveBeenCalled()
  })
})
