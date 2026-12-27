import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { VueWrapper } from '@vue/test-utils'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { resetWorkspaceFiles, workspaceFiles } from '@/services/workspaceFiles.fixtures'
import { CHAT_UPLOAD_DIR } from '@opencuria/chat-core/chatUploads'
import { FileTransferError } from '@opencuria/client/files'
import { composerTask, editorText, mountInput, setupComposer } from './HarnessChatInput.fixtures'
import { nth } from '@/components/queries.fixtures'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

vi.mock('vue-sonner', async () => (await import('./composerModules.fixtures')).sonnerModule)

vi.mock('@/services/harness.api', async () =>
  (await import('./composerModules.fixtures')).harnessApiModule(),
)

/** A FileList over real File objects (jsdom has File but no DataTransfer). */
class TestFileList implements FileList {
  [index: number]: File
  readonly length: number

  constructor(private readonly files: File[]) {
    this.length = files.length
    files.forEach((file, index) => {
      this[index] = file
    })
  }

  item(index: number): File | null {
    return this.files[index] ?? null
  }

  [Symbol.iterator]() {
    return this.files[Symbol.iterator]()
  }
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
      value: new TestFileList(picked),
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

  it('goes on in the composer after an upload, unless the user types elsewhere', async () => {
    const pending = holdUploads()
    const wrapper = mountInput({}, document.body)
    const search = document.body.appendChild(document.createElement('input'))

    await pickFiles(wrapper, [new File(['a'], 'a.txt')])
    search.focus()
    nth(pending, 0).resolve(`${CHAT_UPLOAD_DIR}/a.txt`)
    await vi.waitFor(() => {
      expect(editorText(wrapper)).toContain('a.txt')
    })
    expect(document.activeElement).toBe(search)

    search.remove()
    await pickFiles(wrapper, [new File(['b'], 'b.txt')])
    nth(pending, 1).resolve(`${CHAT_UPLOAD_DIR}/b.txt`)
    await vi.waitFor(() => {
      expect(editorText(wrapper)).toContain('b.txt')
    })
    expect(wrapper.element.contains(document.activeElement)).toBe(true)
  })

  it('uploads dropped files on the composer card', async () => {
    const wrapper = mountInput()
    const card = wrapper.find('[data-testid="composer-card"]')

    const file = new File(['hi'], 'drop.txt', { type: 'text/plain' })
    const event = new Event('drop', { bubbles: true, cancelable: true }) as DragEvent
    Object.defineProperty(event, 'dataTransfer', {
      value: { files: new TestFileList([file]), types: ['Files'] },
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
    const vm = wrapper.vm

    const list = new TestFileList([new File(['hi'], 'drop.txt', { type: 'text/plain' })])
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
    const upload = wrapper.vm.uploadChatFiles([new File(['hi'], 'task.txt')])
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

    const retry = wrapper.vm.uploadChatFiles([new File(['hi'], 'retry.txt')])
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
