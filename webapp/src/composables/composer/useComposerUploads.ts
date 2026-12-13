/**
 * Chat uploads of the composer: browser files go to the chat upload directory
 * and come back as `@file:` mentions.
 *
 * Uploads never overwrite: names are sanitized (`[^a-zA-Z0-9._-] → _`) and
 * the server keeps existing files by renaming the new one (`_1`, `_2`, …);
 * the mention uses the path it returns. The explorer tree is refreshed
 * afterwards so the files show up under Files and `@` search.
 *
 * Concurrent calls are serialized: a second drop that arrives while an
 * upload is in flight waits for the first batch instead of uploading the
 * same files twice. Resetting or unmounting the composer cancels its uploads.
 */
import { nextTick, ref, type ComputedRef, type Ref } from 'vue'
import type { WorkspaceFileUploadResult } from '@opencuria/client/files'
import {
  appendUploadMentions,
  CHAT_UPLOAD_DIR,
  sanitizeUploadFilename,
} from '@opencuria/chat-core/chatUploads'
import { canTransferFile, fileTransferLimitMessage } from '@opencuria/chat-core/workspaceFiles'
import { getDroppedFiles, isFileDrag } from '@/lib/chatUpload'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useNotificationStore } from '@/stores/notifications'

export interface ComposerUploadOptions {
  workspaceId: () => string | undefined
  isScheduledTask: ComputedRef<boolean>
  canManageFiles: ComputedRef<boolean>
  prompt: Ref<string>
  /** Store the prompt with its new mentions (parent model or draft cache). */
  persistPrompt(): void
  onUploading(value: boolean): void
  resizeTextarea(): void
  focusTextarea(): void
}

/** Upload batches of one composer: serialized, cancellable, each file once. */
interface UploadState {
  /**
   * Serializes concurrent `uploadChatFiles` calls (e.g. a drop handled by
   * both the composer card and the panel zone): later batches chain onto the
   * in-flight upload instead of sending the same files a second time.
   */
  queue: Promise<void>
  /** Files already uploaded or in flight, so a doubly handled drop uploads once. */
  readonly handled: WeakSet<File>
  generation: number
  disposed: boolean
  abortController: AbortController | null
}

/** One batch: its files, target workspace and cancellation. */
interface UploadBatch {
  files: File[]
  workspaceId: string
  generation: number
  signal: AbortSignal
  /** Chat uploads refresh the open explorer; scheduled-task uploads do not. */
  refreshExplorer: boolean
}

function startUpload(
  file: File,
  batch: UploadBatch,
  handled: WeakSet<File>,
): Promise<WorkspaceFileUploadResult | null> {
  handled.add(file)
  if (!canTransferFile(file.size)) {
    useNotificationStore().error(
      'Upload failed',
      `"${file.name}" was skipped. ${fileTransferLimitMessage()}`,
    )
    return Promise.resolve(null)
  }
  return useFileExplorerStore().uploadFile(batch.workspaceId, {
    directory: CHAT_UPLOAD_DIR,
    filename: sanitizeUploadFilename(file.name),
    body: file,
    conflict: 'rename',
    // Scheduled tasks upload to their own workspace, not the open explorer.
    refreshExplorer: batch.refreshExplorer,
    signal: batch.signal,
  })
}

/** Mention the uploaded paths in the prompt and show them in the explorer. */
function mentionUploads(options: ComposerUploadOptions, paths: string[], workspaceId: string) {
  options.prompt.value = appendUploadMentions(options.prompt.value, paths)
  options.persistPrompt()
  void nextTick(() => {
    options.resizeTextarea()
  })
  options.focusTextarea()
  if (!options.isScheduledTask.value) {
    void useFileExplorerStore().fetchDirectory(workspaceId, '/workspace')
  }
}

function createUploadBatches(options: ComposerUploadOptions, isUploading: Ref<boolean>) {
  const { isScheduledTask } = options
  const fileInputRef = ref<HTMLInputElement | null>(null)
  const state: UploadState = {
    queue: Promise.resolve(),
    handled: new WeakSet(),
    generation: 0,
    disposed: false,
    abortController: null,
  }

  function finishBatch(batch: UploadBatch, abortController: AbortController): void {
    // A cancelled file may be uploaded again later.
    if (abortController.signal.aborted) for (const file of batch.files) state.handled.delete(file)
    if (state.abortController === abortController) state.abortController = null
    if (batch.generation !== state.generation) return
    isUploading.value = false
    if (isScheduledTask.value && !state.disposed) options.onUploading(false)
    if (fileInputRef.value) fileInputRef.value.value = ''
  }

  async function runChatUpload(files: File[], workspaceId: string, generation: number) {
    const current = () =>
      !state.disposed && generation === state.generation && workspaceId === options.workspaceId()
    if (!current()) return
    const pending = files.filter((file) => !state.handled.has(file))
    if (pending.length === 0) return
    isUploading.value = true
    if (isScheduledTask.value) options.onUploading(true)
    const abortController = new AbortController()
    state.abortController = abortController
    const batch: UploadBatch = {
      files: pending,
      workspaceId,
      generation,
      signal: abortController.signal,
      refreshExplorer: !isScheduledTask.value,
    }
    try {
      const results = await Promise.all(
        pending.map((file) => startUpload(file, batch, state.handled)),
      )
      const uploaded = results.flatMap((result) => (result ? [result.path] : []))
      if (uploaded.length > 0 && current()) mentionUploads(options, uploaded, workspaceId)
    } finally {
      finishBatch(batch, abortController)
    }
  }

  function invalidateUploads(): void {
    state.generation += 1
    state.abortController?.abort()
    state.abortController = null
    isUploading.value = false
    if (isScheduledTask.value && !state.disposed) options.onUploading(false)
  }

  async function uploadChatFiles(fileList: File[] | FileList): Promise<void> {
    const files = Array.from(fileList)
    const workspaceId = options.workspaceId()
    if (files.length === 0 || !options.canManageFiles.value || !workspaceId) return
    const generation = state.generation
    // Chain onto an in-flight batch so the same files are never uploaded
    // twice (double `@file:` references from reentrant drop handlers).
    const run = state.queue.then(() => runChatUpload(files, workspaceId, generation))
    state.queue = run.catch(() => undefined)
    await run
  }

  return {
    fileInputRef,
    invalidateUploads,
    uploadChatFiles,
    dispose: (): void => {
      state.disposed = true
      invalidateUploads()
    },
  }
}

export function useComposerUploads(options: ComposerUploadOptions) {
  const { canManageFiles } = options
  const isUploading = ref(false)
  const batches = createUploadBatches(options, isUploading)

  /** Paperclip: open the native system file dialog for upload only. */
  function triggerFileUpload(): void {
    if (!canManageFiles.value) return
    batches.fileInputRef.value?.click()
  }

  function handleFileInput(event: Event): void {
    if (!canManageFiles.value) return
    const files = event.target instanceof HTMLInputElement ? event.target.files : null
    if (!files || files.length === 0) return
    void batches.uploadChatFiles(files)
  }

  function handleComposerDrop(event: DragEvent): void {
    if (!canManageFiles.value || !isFileDrag(event)) return
    // The composer card lives inside the panel/home drop zone: stop
    // propagation so the same drop is not uploaded a second time by the
    // parent forwarder (which also calls `uploadChatFiles`).
    event.preventDefault()
    event.stopPropagation()
    const files = getDroppedFiles(event)
    if (files.length === 0) return
    void batches.uploadChatFiles(files)
  }

  function handleComposerDragOver(event: DragEvent): void {
    if (!canManageFiles.value || !isFileDrag(event)) return
    event.preventDefault()
    event.stopPropagation()
  }

  return {
    fileInputRef: batches.fileInputRef,
    isUploading,
    invalidateUploads: batches.invalidateUploads,
    uploadChatFiles: batches.uploadChatFiles,
    triggerFileUpload,
    handleFileInput,
    handleComposerDrop,
    handleComposerDragOver,
    dispose: batches.dispose,
  }
}
