import { beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, ref } from 'vue'
import { CHAT_UPLOAD_DIR } from '@opencuria/chat-core/chatUploads'
import { FILE_TRANSFER_MAX_BYTES } from '@opencuria/chat-core/workspaceFiles'

import { useComposerUploads, type ComposerUploadOptions } from './useComposerUploads'

const explorer = vi.hoisted(() => ({ uploadFile: vi.fn(), fetchDirectory: vi.fn() }))
const notifications = vi.hoisted(() => ({ error: vi.fn() }))
vi.mock('@/stores/fileExplorer', () => ({ useFileExplorerStore: () => explorer }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => notifications }))

function setup(overrides: { scheduled?: boolean; canManage?: boolean; workspace?: string } = {}) {
  const workspace = ref<string | undefined>(overrides.workspace ?? 'ws-1')
  const spies = { persistPrompt: vi.fn(), onUploading: vi.fn(), focusTextarea: vi.fn() }
  const options: ComposerUploadOptions = {
    workspaceId: () => workspace.value,
    isScheduledTask: computed(() => overrides.scheduled ?? false),
    canManageFiles: computed(() => overrides.canManage ?? true),
    prompt: ref('Look at'),
    resizeTextarea: vi.fn(),
    ...spies,
  }
  return { options, spies, workspace, uploads: useComposerUploads(options) }
}

function file(name: string, size = 1): File {
  const created = new File(['x'], name)
  Object.defineProperty(created, 'size', { value: size })
  return created
}

/** Resolve every upload with the path the server chose. */
function serverKeeps(paths: Record<string, string>) {
  explorer.uploadFile.mockImplementation((_workspace: string, request: { filename: string }) =>
    Promise.resolve({ path: paths[request.filename] ?? `${CHAT_UPLOAD_DIR}/${request.filename}` }),
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  serverKeeps({})
})

describe('useComposerUploads', () => {
  it('uploads into the chat folder without overwriting and mentions the server path', async () => {
    serverKeeps({ 'my_shot.png': `${CHAT_UPLOAD_DIR}/my_shot_1.png` })
    const { options, spies, uploads } = setup()
    await uploads.uploadChatFiles([file('my shot.png')])
    expect(explorer.uploadFile).toHaveBeenCalledWith(
      'ws-1',
      expect.objectContaining({
        directory: CHAT_UPLOAD_DIR,
        filename: 'my_shot.png',
        conflict: 'rename',
        refreshExplorer: true,
      }),
    )
    expect(options.prompt.value).toBe(`Look at\n@file:${CHAT_UPLOAD_DIR}/my_shot_1.png `)
    expect(spies.persistPrompt).toHaveBeenCalled()
    expect(spies.focusTextarea).toHaveBeenCalled()
    expect(explorer.fetchDirectory).toHaveBeenCalledWith('ws-1', '/workspace')
    expect(uploads.isUploading.value).toBe(false)
  })

  it('uploads a file handled twice only once', async () => {
    const { uploads } = setup()
    const shot = file('shot.png')
    await Promise.all([uploads.uploadChatFiles([shot]), uploads.uploadChatFiles([shot])])
    expect(explorer.uploadFile).toHaveBeenCalledTimes(1)
  })

  it('skips files above the transfer limit with a visible error', async () => {
    const { options, uploads } = setup()
    await uploads.uploadChatFiles([file('huge.iso', FILE_TRANSFER_MAX_BYTES + 1)])
    expect(explorer.uploadFile).not.toHaveBeenCalled()
    expect(notifications.error).toHaveBeenCalledWith(
      'Upload failed',
      expect.stringContaining('"huge.iso" was skipped.'),
    )
    expect(options.prompt.value).toBe('Look at')
  })

  it('reports scheduled task uploads and leaves the open explorer alone', async () => {
    const { spies, uploads } = setup({ scheduled: true })
    await uploads.uploadChatFiles([file('task.txt')])
    expect(explorer.uploadFile).toHaveBeenCalledWith(
      'ws-1',
      expect.objectContaining({ refreshExplorer: false }),
    )
    expect(spies.onUploading.mock.calls).toEqual([[true], [false]])
    expect(explorer.fetchDirectory).not.toHaveBeenCalled()
  })

  it('cancels a pending upload when reset and does not mention its late result', async () => {
    let finish!: (value: { path: string }) => void
    explorer.uploadFile.mockImplementationOnce(
      (_workspace: string, request: { signal: AbortSignal }) =>
        new Promise((resolve) => {
          finish = resolve
          expect(request.signal.aborted).toBe(false)
        }),
    )
    const { options, uploads } = setup()
    const pending = uploads.uploadChatFiles([file('a.txt')])
    await Promise.resolve()
    expect(uploads.isUploading.value).toBe(true)
    const [, request] = explorer.uploadFile.mock.calls[0] as [string, { signal: AbortSignal }]
    uploads.invalidateUploads()
    expect(request.signal.aborted).toBe(true)
    expect(uploads.isUploading.value).toBe(false)
    finish({ path: `${CHAT_UPLOAD_DIR}/a.txt` })
    await pending
    expect(options.prompt.value).toBe('Look at')
  })

  it('does nothing without file access or a workspace', async () => {
    await setup({ canManage: false }).uploads.uploadChatFiles([file('a.txt')])
    const noWorkspace = setup()
    noWorkspace.workspace.value = undefined
    await noWorkspace.uploads.uploadChatFiles([file('a.txt')])
    await setup().uploads.uploadChatFiles([])
    expect(explorer.uploadFile).not.toHaveBeenCalled()
  })

  it('takes files from the picker and from drops on the composer', async () => {
    const { uploads } = setup()
    const input = document.createElement('input')
    input.type = 'file'
    uploads.fileInputRef.value = input
    const click = vi.spyOn(input, 'click')
    uploads.triggerFileUpload()
    expect(click).toHaveBeenCalled()
    Object.defineProperty(input, 'files', { value: [file('picked.txt')] })
    input.addEventListener('change', uploads.handleFileInput)
    input.dispatchEvent(new Event('change'))
    const drop = new Event('drop', { cancelable: true, bubbles: true }) as DragEvent
    Object.defineProperty(drop, 'dataTransfer', {
      value: { types: ['Files'], files: [file('dropped.txt')] },
    })
    const stop = vi.spyOn(drop, 'stopPropagation')
    uploads.handleComposerDrop(drop)
    expect(drop.defaultPrevented).toBe(true)
    expect(stop).toHaveBeenCalled()
    await vi.waitFor(() => {
      expect(explorer.uploadFile).toHaveBeenCalledTimes(2)
    })
  })
})
