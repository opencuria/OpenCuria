import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { VueWrapper } from '@vue/test-utils'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { resetWorkspaceFiles, workspaceFiles } from '@/services/workspaceFiles.fixtures'
import { CHAT_UPLOAD_DIR } from '@opencuria/chat-core/chatUploads'
import { FileTransferError } from '@opencuria/client/files'
import { composerTask, editorText, mountInput, setupComposer } from './HarnessChatInput.fixtures'
import { nth, present } from '@/components/queries.fixtures'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}))

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listEngineModels: vi.fn(),
    listHarnessEngines: vi.fn(),
    listAgentConfigs: vi.fn(),
    listRecentModels: vi.fn().mockResolvedValue([]),
    saveRecentModel: vi.fn(),
  }
})

/** Build a FileList-like with real File objects (jsdom has File but no DataTransfer). */
function makeFileList(files: File[]): FileList {
  const list = {
    length: files.length,
    item: (index: number) => files[index] ?? null,
  } as unknown as FileList & Record<number, File>
  for (let i = 0; i < files.length; i++) {
    list[i] = present(files[i])
  }
  return list
}

describe('HarnessChatInput chat upload', () => {
  const files = workspaceFiles()

  beforeEach(() => {
    setupComposer()
    resetWorkspaceFiles()
    vi.useRealTimers()
    vi.spyOn(useFileExplorerStore(), 'fetchDirectory').mockResolvedValue(undefined)
  })

  /** Keep uploads pending until the test settles them. */
  function holdUploads() {
    const pending: {
      input: { filename: string; signal?: AbortSignal | undefined }
      resolve: (path: string) => void
    }[] = []
    files.upload.mockImplementation(
      (_workspaceId, input) =>
        new Promise((resolve, reject) => {
          input.signal?.addEventListener('abort', () => {
            reject(new DOMException('Aborted', 'AbortError'))
          })
          pending.push({
            input,
            resolve: (path) => {
              resolve({ path, size: input.body.size })
            },
          })
        }),
    )
    return pending
  }

  async function pickFiles(wrapper: VueWrapper, picked: File[]): Promise<void> {
    const input = wrapper.find('[data-testid="composer-file-input"]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: makeFileList(picked),
    })
    await input.trigger('change')
  }

  it('uploads a picked file without overwriting and mentions the server path', async () => {
    const listSpy = vi.spyOn(useFileExplorerStore(), 'fetchDirectoryEntries')
    files.upload.mockResolvedValueOnce({ path: `${CHAT_UPLOAD_DIR}/my_notes_1.txt`, size: 5 })
    const file = new File(['hello'], 'my notes.txt', { type: 'text/plain' })
    const wrapper = mountInput()

    await pickFiles(wrapper, [file])
    await vi.waitFor(() => {
      expect(editorText(wrapper)).toContain(`@file:${CHAT_UPLOAD_DIR}/my_notes_1.txt `)
    })
    expect(files.upload).toHaveBeenCalledExactlyOnceWith('ws-1', {
      directory: CHAT_UPLOAD_DIR,
      filename: 'my_notes.txt',
      body: file,
      conflict: 'rename',
      signal: expect.any(AbortSignal),
    })
    expect(listSpy).not.toHaveBeenCalled()
    expect(useFileExplorerStore().fetchDirectory).toHaveBeenCalledWith('ws-1', '/workspace')
  })

  it('uploads dropped files on the composer card', async () => {
    const wrapper = mountInput()
    const card = wrapper.find('[data-testid="composer-card"]')

    const file = new File(['hi'], 'drop.txt', { type: 'text/plain' })
    const event = new Event('drop', { bubbles: true, cancelable: true }) as DragEvent
    Object.defineProperty(event, 'dataTransfer', {
      value: { files: makeFileList([file]), types: ['Files'] },
    })
    card.element.dispatchEvent(event)
    await vi.waitFor(() => {
      expect(editorText(wrapper)).toContain(`@file:${CHAT_UPLOAD_DIR}/drop.txt `)
    })
    expect(nth(files.upload.mock.calls, 0)[1]).toMatchObject({
      directory: CHAT_UPLOAD_DIR,
      body: file,
    })
  })

  it('uploads a doubly-handled drop only once (composer card + parent zone)', async () => {
    const pending = holdUploads()
    const wrapper = mountInput()
    const vm = wrapper.vm as unknown as {
      uploadChatFiles: (files: File[] | FileList) => Promise<void>
    }

    const list = makeFileList([new File(['hi'], 'drop.txt', { type: 'text/plain' })])
    // The composer card handler runs first; before it finishes, the parent
    // panel/home forwarder calls `uploadChatFiles` again with the same files.
    const first = vm.uploadChatFiles(list)
    await vi.waitFor(() => {
      expect(pending).toHaveLength(1)
    })
    const second = vm.uploadChatFiles(list)
    await new Promise((resolve) => setTimeout(resolve, 20))
    nth(pending, 0).resolve(`${CHAT_UPLOAD_DIR}/drop.txt`)
    await Promise.all([first, second])

    expect(files.upload).toHaveBeenCalledTimes(1)
    expect(editorText(wrapper).match(/@file:/g)).toHaveLength(1)
  })

  it('skips files above 500 MB with a visible toast and never reads them', async () => {
    const wrapper = mountInput()
    const big = new File(['x'], 'big.bin', { type: 'application/octet-stream' })
    Object.defineProperty(big, 'size', { value: 500 * 1024 * 1024 + 1 })
    const arrayBufferSpy = vi.spyOn(big, 'arrayBuffer')

    await pickFiles(wrapper, [big])
    const { toast } = await import('vue-sonner')
    await vi.waitFor(() => {
      expect(vi.mocked(toast.error)).toHaveBeenCalledWith(
        'Upload failed',
        expect.objectContaining({ description: expect.stringContaining('500 MB') }),
      )
    })
    expect(arrayBufferSpy).not.toHaveBeenCalled()
    expect(files.upload).not.toHaveBeenCalled()
    expect(editorText(wrapper)).toBe('')
  })

  it('fails visibly without inserting a token when the upload fails', async () => {
    files.upload.mockRejectedValueOnce(new FileTransferError('Disk full', 'http_507'))
    const wrapper = mountInput()

    await pickFiles(wrapper, [new File(['hi'], 'a.txt', { type: 'text/plain' })])
    const { toast } = await import('vue-sonner')
    await vi.waitFor(() => {
      expect(vi.mocked(toast.error)).toHaveBeenCalledWith(
        'Upload failed',
        expect.objectContaining({ description: 'Disk full' }),
      )
    })
    expect(editorText(wrapper)).toBe('')
  })

  it('cancels its pending scheduled upload when the workspace changes', async () => {
    const pending = holdUploads()
    const wrapper = mountInput({ task: composerTask({ filesAvailable: true }) })
    const vm = wrapper.vm as unknown as { uploadChatFiles: (files: File[]) => Promise<void> }
    const upload = vm.uploadChatFiles([new File(['hi'], 'task.txt')])
    await vi.waitFor(() => {
      expect(pending).toHaveLength(1)
    })
    expect(wrapper.emitted('uploading')?.slice(-1)[0]).toEqual([true])

    await wrapper.setProps({ session: { workspaceId: 'ws-2' } })
    await upload
    expect(nth(pending, 0).input.signal?.aborted).toBe(true)
    expect(wrapper.emitted('uploading')?.slice(-1)[0]).toEqual([false])
    expect(editorText(wrapper)).toBe('')
    expect(wrapper.emitted('update:prompt')).toBeUndefined()
    const { toast } = await import('vue-sonner')
    expect(vi.mocked(toast.error)).not.toHaveBeenCalled()

    const retry = vm.uploadChatFiles([new File(['hi'], 'retry.txt')])
    await vi.waitFor(() => {
      expect(pending).toHaveLength(2)
    })
    expect(nth(files.upload.mock.calls, 1)[0]).toBe('ws-2')
    nth(pending, 1).resolve(`${CHAT_UPLOAD_DIR}/retry.txt`)
    await retry
    expect(editorText(wrapper)).toContain(`@file:${CHAT_UPLOAD_DIR}/retry.txt `)
    wrapper.unmount()
  })
})
