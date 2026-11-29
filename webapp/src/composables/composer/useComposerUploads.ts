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

export function useComposerUploads(options: ComposerUploadOptions) {
  const { isScheduledTask, canManageFiles, prompt } = options
  const fileExplorer = useFileExplorerStore()
  const fileInputRef = ref<HTMLInputElement | null>(null)
  const isUploading = ref(false)
  /**
   * Serializes concurrent `uploadChatFiles` calls (e.g. a drop handled by
   * both the composer card and the panel zone): later batches chain onto the
   * in-flight upload instead of sending the same files a second time.
   */
  let uploadQueue: Promise<void> = Promise.resolve()
  /** Files already uploaded or in flight, so a doubly handled drop uploads once. */
  const handledUploadFiles = new WeakSet<File>()
  let uploadGeneration = 0
  let uploadDisposed = false
  let uploadAbortController: AbortController | null = null

  function invalidateUploads(): void {
    uploadGeneration += 1
    uploadAbortController?.abort()
    uploadAbortController = null
    isUploading.value = false
    if (isScheduledTask.value && !uploadDisposed) options.onUploading(false)
  }

  async function uploadChatFiles(fileList: File[] | FileList): Promise<void> {
    const files = Array.from(fileList)
    const workspaceId = options.workspaceId()
    if (files.length === 0 || !canManageFiles.value || !workspaceId) return
    const generation = uploadGeneration
    // Chain onto an in-flight batch so the same files are never uploaded
    // twice (double `@file:` references from reentrant drop handlers).
    const run = uploadQueue.then(() => runChatUpload(files, workspaceId, generation))
    uploadQueue = run.catch(() => undefined)
    await run
  }

  async function runChatUpload(
    files: File[],
    workspaceId: string,
    generation: number,
  ): Promise<void> {
    const current = () =>
      !uploadDisposed && generation === uploadGeneration && workspaceId === options.workspaceId()
    if (!current()) return
    const pending = files.filter((file) => !handledUploadFiles.has(file))
    if (pending.length === 0) return
    isUploading.value = true
    if (isScheduledTask.value) options.onUploading(true)
    const notify = useNotificationStore()
    const abortController = new AbortController()
    uploadAbortController = abortController
    try {
      const uploads = pending.map((file) => {
        handledUploadFiles.add(file)
        if (!canTransferFile(file.size)) {
          notify.error('Upload failed', `"${file.name}" was skipped. ${fileTransferLimitMessage()}`)
          return null
        }
        return fileExplorer.uploadFile(workspaceId, {
          directory: CHAT_UPLOAD_DIR,
          filename: sanitizeUploadFilename(file.name),
          body: file,
          conflict: 'rename',
          // Scheduled tasks upload to their own workspace, not the open explorer.
          refreshExplorer: !isScheduledTask.value,
          signal: abortController.signal,
        })
      })
      const uploaded = (await Promise.all(uploads)).flatMap((result) =>
        result ? [result.path] : [],
      )
      if (uploaded.length > 0 && current()) {
        prompt.value = appendUploadMentions(prompt.value, uploaded)
        options.persistPrompt()
        void nextTick(options.resizeTextarea)
        options.focusTextarea()
        if (!isScheduledTask.value) fileExplorer.fetchDirectory(workspaceId, '/workspace')
      }
    } finally {
      // A cancelled file may be uploaded again later.
      if (abortController.signal.aborted)
        for (const file of pending) handledUploadFiles.delete(file)
      if (uploadAbortController === abortController) uploadAbortController = null
      if (generation === uploadGeneration) {
        isUploading.value = false
        if (isScheduledTask.value && !uploadDisposed) options.onUploading(false)
        if (fileInputRef.value) fileInputRef.value.value = ''
      }
    }
  }

  /** Paperclip: open the native system file dialog for upload only. */
  function triggerFileUpload(): void {
    if (!canManageFiles.value) return
    fileInputRef.value?.click()
  }

  function handleFileInput(event: Event): void {
    if (!canManageFiles.value) return
    const files = (event.target as HTMLInputElement).files
    if (!files || files.length === 0) return
    void uploadChatFiles(files)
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
    void uploadChatFiles(files)
  }

  function handleComposerDragOver(event: DragEvent): void {
    if (!canManageFiles.value || !isFileDrag(event)) return
    event.preventDefault()
    event.stopPropagation()
  }

  function dispose(): void {
    uploadDisposed = true
    invalidateUploads()
  }

  return {
    fileInputRef,
    isUploading,
    invalidateUploads,
    uploadChatFiles,
    triggerFileUpload,
    handleFileInput,
    handleComposerDrop,
    handleComposerDragOver,
    dispose,
  }
}
