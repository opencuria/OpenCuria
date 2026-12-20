<script setup lang="ts">
import { computed, onMounted, onUnmounted, provide, ref } from 'vue'
import { AlertTriangle, Code, Download, Eye } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'
import { lazyComponent } from '@/components/common/lazyComponent'
import HarnessMarkdown from '@/components/chat/HarnessMarkdown.vue'
import { useEditorStore } from '@/stores/editor'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useGitStore } from '@/stores/git'
import type { MonacoChangeRange } from '@/lib/monacoChanges'
import { getWorkspaceFileExtension } from '@opencuria/chat-core/workspaceFileRefs'
import { formatAttachmentSize } from '@opencuria/chat-core/harnessAttachments'
import { canTransferFile, fileTransferLimitMessage } from '@opencuria/chat-core/workspaceFiles'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'

const MonacoEditor = lazyComponent(() => import('./MonacoEditor.vue'))
const store = useEditorStore()
const files = useFileExplorerStore()
const git = useGitStore()
const tab = computed(() => store.activeTab)
const isMarkdown = computed(
  () =>
    tab.value?.kind === 'file' &&
    tab.value.mediaType === 'text' &&
    ['md', 'markdown'].includes(getWorkspaceFileExtension(tab.value.path)),
)
const showMarkdownPreview = computed(() => isMarkdown.value && tab.value?.markdownPreview)
const baseDirectory = computed(() => {
  const path = tab.value?.path ?? ''
  const absolute = path.startsWith('/') ? path : `/workspace/${path}`
  return absolute.slice(0, absolute.lastIndexOf('/')) || '/'
})
provide(
  harnessWorkspaceIdKey,
  computed(() => tab.value?.workspaceId ?? ''),
)
const pendingReload = ref<string | null>(null)
const pendingTab = computed(() =>
  store.tabs.find((item) => item.id === (pendingReload.value ?? store.pendingCloseId)),
)
const dialogOpen = computed(() => Boolean(pendingTab.value))

function cancelDialog(): void {
  pendingReload.value = null
  store.pendingCloseId = null
}

async function discardPending(): Promise<void> {
  const id = pendingTab.value?.id
  if (!id) return
  if (pendingReload.value) await store.reloadTab(id, true)
  else store.closeTab(id, true)
  cancelDialog()
}

async function savePending(): Promise<void> {
  const id = pendingTab.value?.id
  if (!id || !(await store.saveTab(id))) return
  store.closeTab(id)
  cancelDialog()
  void git.refresh({ silent: true, force: true })
}

async function save(): Promise<void> {
  if (tab.value && (await store.saveTab(tab.value.id)))
    void git.refresh({ silent: true, force: true })
}

function reload(): void {
  if (!tab.value) return
  if (tab.value.dirty) pendingReload.value = tab.value.id
  else void store.reloadTab(tab.value.id)
}

function download(): void {
  if (!tab.value) return
  void files.downloadFile(
    tab.value.workspaceId,
    tab.value.repoPath ? `${tab.value.repoPath}/${tab.value.path}` : tab.value.path,
  )
}

defineExpose({ save, reload, download })

async function applyChange(action: 'stage' | 'revert', range: MonacoChangeRange): Promise<void> {
  if (!tab.value) return
  if (await store.applyChange(tab.value.id, action, range))
    void git.refresh({ silent: true, force: true })
}

/** Ctrl/Cmd shortcuts while the editor is open; each returns whether it applied. */
const shortcuts: Partial<Record<string, () => boolean>> = {
  s: () => {
    void save()
    return true
  },
  w: () => {
    if (!tab.value) return false
    store.closeTab(tab.value.id)
    return true
  },
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || !store.isOpen) return
  if (!(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return
  if (shortcuts[event.key.toLowerCase()]?.()) event.preventDefault()
}

onMounted(() => {
  document.addEventListener('keydown', handleKeydown)
})
onUnmounted(() => {
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <section
    v-if="tab"
    :id="`editor-panel-${tab.id}`"
    role="tabpanel"
    class="flex min-h-0 min-w-0 flex-1 flex-col bg-background"
    data-testid="workspace-editor"
  >
    <div v-if="tab.loading && !tab.loaded" class="space-y-2 p-4" data-testid="editor-loading">
      <Skeleton
        v-for="i in 12"
        :key="i"
        class="h-3.5"
        :style="{ width: `${88 - (i % 4) * 14}%` }"
      />
    </div>
    <div
      v-else-if="tab.error && !tab.dirty && !tab.loaded"
      class="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center"
      data-testid="editor-error"
    >
      <AlertTriangle :size="26" class="text-warning" />
      <p class="max-w-lg text-sm text-muted-foreground">{{ tab.error }}</p>
      <Button variant="outline" size="sm" @click="reload">Retry</Button>
    </div>
    <template v-else>
      <div
        v-if="tab.error"
        role="alert"
        class="flex shrink-0 items-center gap-2 border-b border-warning/20 bg-warning/10 px-3 py-2 text-xs text-warning"
        data-testid="editor-save-error"
      >
        <AlertTriangle :size="14" class="shrink-0" />
        <span class="flex-1">{{ tab.error }}</span>
        <Button variant="ghost" size="sm" @click="reload">Reload</Button>
      </div>
      <div
        v-if="tab.mediaType === 'image'"
        class="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-muted/20 p-4"
        data-testid="editor-image"
      >
        <img :src="tab.contentUrl" :alt="tab.path" class="max-h-full max-w-full object-contain" />
      </div>
      <iframe
        v-else-if="tab.mediaType === 'pdf'"
        :src="tab.contentUrl"
        title="PDF preview"
        class="min-h-0 w-full flex-1 border-0"
      />
      <div
        v-else-if="tab.mediaType === 'binary'"
        class="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-sm text-muted-foreground"
        data-testid="editor-binary"
      >
        <template v-if="canTransferFile(tab.size)">
          <p>Binary file · {{ formatAttachmentSize(tab.size) }}</p>
          <Button variant="outline" size="sm" @click="download">
            <Download />
            Download
          </Button>
        </template>
        <p v-else>{{ fileTransferLimitMessage() }}</p>
      </div>
      <div
        v-else-if="tab.truncated"
        class="shrink-0 border-b border-warning/20 bg-warning/10 px-3 py-2 text-xs text-warning"
        data-testid="editor-truncated"
      >
        Read-only preview · {{ formatAttachmentSize(tab.previewBytes) }} of
        {{ formatAttachmentSize(tab.size) }}
      </div>
      <MonacoEditor
        v-if="tab.mediaType === 'text' && !showMarkdownPreview"
        :key="tab.id"
        :model-key="tab.id"
        :path="tab.path"
        :model-value="tab.content"
        :original="tab.originalContent"
        :diff="tab.kind !== 'file'"
        :staged="tab.staged"
        :read-only="tab.readOnly || tab.loading"
        :git-actions-enabled="tab.kind === 'diff' && !tab.dirty"
        :busy="tab.busy || tab.saving || tab.loading"
        class="min-h-0 flex-1"
        @update:model-value="tab && store.updateContent(tab.id, $event)"
        @save="save"
        @stage="applyChange('stage', $event)"
        @discard="applyChange('revert', $event)"
      />
      <div
        v-else-if="showMarkdownPreview"
        :key="tab.id"
        class="min-h-0 flex-1 overflow-auto p-6 sm:p-8"
        data-testid="editor-markdown-preview"
      >
        <div class="mx-auto max-w-3xl">
          <HarnessMarkdown :text="tab.content" :base-directory="baseDirectory" />
        </div>
      </div>
      <div
        class="flex h-6 shrink-0 items-center gap-3 border-t border-border px-3 text-[10px] text-muted-foreground"
        data-testid="editor-status-bar"
      >
        <span v-if="tab.saving">Saving…</span>
        <span v-else-if="tab.dirty">Unsaved changes</span>
        <span v-else-if="tab.readOnly">Read-only</span>
        <span v-else>Saved</span>
        <span v-if="tab.kind === 'diff' && tab.dirty">Save to stage or revert changes</span>
        <div v-if="isMarkdown" role="group" aria-label="Markdown view" class="ml-auto flex gap-0.5">
          <Button
            variant="ghost"
            class="h-5 gap-1 rounded-sm px-1.5 text-[10px] aria-pressed:bg-muted aria-pressed:text-foreground"
            :aria-pressed="tab.markdownPreview"
            @click="store.setMarkdownPreview(tab.id, true)"
          >
            <Eye class="size-3" />
            Preview
          </Button>
          <Button
            variant="ghost"
            class="h-5 gap-1 rounded-sm px-1.5 text-[10px] aria-pressed:bg-muted aria-pressed:text-foreground"
            :aria-pressed="!tab.markdownPreview"
            @click="store.setMarkdownPreview(tab.id, false)"
          >
            <Code class="size-3" />
            Source
          </Button>
        </div>
        <span :class="{ 'ml-auto': !isMarkdown }">{{
          tab.mediaType === 'text' ? 'UTF-8' : tab.mimeType
        }}</span>
        <span v-if="tab.mediaType === 'text'">{{
          tab.content.includes('\r\n') ? 'CRLF' : 'LF'
        }}</span>
      </div>
    </template>
  </section>

  <Dialog :open="dialogOpen" @update:open="!$event && cancelDialog()">
    <DialogContent :show-close-button="false" data-testid="editor-unsaved-dialog">
      <DialogHeader>
        <DialogTitle>{{
          pendingReload ? 'Discard changes and reload?' : `Save changes to ${pendingTab?.name}?`
        }}</DialogTitle>
        <DialogDescription>Your changes will be lost if you don't save them.</DialogDescription>
      </DialogHeader>
      <DialogFooter class="flex-wrap">
        <Button variant="outline" @click="cancelDialog">Cancel</Button>
        <Button variant="outline" :disabled="pendingTab?.saving" @click="discardPending">{{
          pendingReload ? 'Discard and reload' : "Don't save"
        }}</Button>
        <Button v-if="!pendingReload" :disabled="pendingTab?.saving" @click="savePending">{{
          pendingTab?.saving ? 'Saving…' : 'Save'
        }}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
