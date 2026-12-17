<!--
  EditWorkspaceDialog — workspace settings as a small navigation stack: the
  main page holds the name, sharing and resources and links to "Plugins &
  Credentials" (plugins and credentials), which slides in as a sub page. Both
  pages stay mounted so the selection keeps validating and summarizing while
  hidden. Members who manage a shared workspace see the name and resources
  only: sharing, plugins and credentials stay with its owner.
-->
<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronLeft, Pencil, RotateCw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { elementRef } from '@/components/elementRef'
import WorkspaceAccessRow from './WorkspaceAccessRow.vue'
import WorkspacePluginCredentialSelection from './WorkspacePluginCredentialSelection.vue'
import WorkspacePluginSettingsForm from './WorkspacePluginSettingsForm.vue'
import WorkspaceResourcesSection from './WorkspaceResourcesSection.vue'
import WorkspaceSharingField from './WorkspaceSharingField.vue'
import { useCredentialStore } from '@/stores/credentials'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useRunnerStore } from '@/stores/runners'
import type { Workspace, WorkspaceUpdateInput } from '@opencuria/client/types/workspaces'
import {
  DEFAULT_DESKTOP_HEIGHT,
  DEFAULT_DESKTOP_WIDTH,
  UNLISTED_RUNNER_QEMU_LIMITS,
  areQemuResourcesValid,
  isDesktopSizeValid,
  isWorkspaceSettingsChanged,
  qemuResourceLimits,
  workspaceSettingsForm,
  workspaceUpdatePayload,
} from '@opencuria/chat-core/workspaceCreation'
import type { WorkspaceSelectionSummary } from '@opencuria/chat-core/workspaceConfiguration'
import { isOwnWorkspace, type WorkspaceSharing } from '@opencuria/chat-core/workspaceAccess'
import {
  useWorkspaceDraftHandoff,
  type CredentialLink,
} from '@/composables/useWorkspaceDraftHandoff'

const props = withDefaults(
  defineProps<{
    workspace: Workspace
    size?: 'default' | 'sm'
    disabled?: boolean
    resumeDraftId?: string | undefined
    hideTrigger?: boolean
    /** Open with the storage size focused, e.g. from a full-disk hint. */
    focusDisk?: boolean
  }>(),
  { size: 'default', resumeDraftId: undefined, hideTrigger: false, focusDisk: false },
)
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ draftError: [message: string] }>()
const credentialStore = useCredentialStore()
const workspaceStore = useWorkspaceStore()
watch(
  () => workspaceStore.isWorkspaceTransitioning(props.workspace.id),
  (busy) => {
    if (busy) open.value = false
  },
)
const runnerStore = useRunnerStore()
const name = ref('')
const selectedCredentialIds = ref<string[]>([])
const selectedPluginIds = ref<string[]>([])
const pluginSelectionValid = ref(false)
const qemuVcpus = ref(2)
const qemuMemoryMb = ref(4096)
const qemuDiskSizeGb = ref(50)
const desktopWidth = ref(DEFAULT_DESKTOP_WIDTH)
const desktopHeight = ref(DEFAULT_DESKTOP_HEIGHT)
const sharing = ref<WorkspaceSharing>('private')
/** Only the owner shares the workspace and picks its plugins and credentials. */
const isOwner = computed(() => isOwnWorkspace(props.workspace))
const submitting = ref(false)
/** The visible page: settings, or the pushed "Plugins & Credentials". */
const page = ref<'main' | 'access'>('main')
const selectionSummary = ref<WorkspaceSelectionSummary | null>(null)
const accessRow = ref<HTMLElement | null>(null)
const setAccessRow = elementRef(accessRow, HTMLElement)
const backButton = ref<HTMLElement | null>(null)
const setBackButton = elementRef(backButton, HTMLElement)
const accessScroller = ref<HTMLElement | null>(null)
const resourcesSection = ref<{ diskInput: () => HTMLInputElement | null } | null>(null)
/** Push or pop the sub page and move focus to where the eye goes. */
async function showPage(next: 'main' | 'access'): Promise<void> {
  if (page.value === next) return
  page.value = next
  if (next === 'access' && accessScroller.value) accessScroller.value.scrollTop = 0
  await nextTick()
  if (next === 'access') backButton.value?.focus()
  else accessRow.value?.focus()
}
/** Escape on the sub page goes back instead of closing the dialog. */
function handleEscapeKeyDown(event: KeyboardEvent): void {
  if (page.value !== 'access') return
  event.preventDefault()
  void showPage('main')
}
/** Focus the storage size and keep it in view while plugins and credentials load in. */
function handleOpenAutoFocus(event: Event): void {
  const input = resourcesSection.value?.diskInput()
  if (!props.focusDisk || !input) return
  event.preventDefault()
  input.focus({ preventScroll: true })
  input.select()
  const reveal = () => {
    input.scrollIntoView({ block: 'center' })
  }
  reveal()
  const form = input.form
  if (!form || typeof ResizeObserver === 'undefined') return
  const observer = new ResizeObserver(reveal)
  const settle = () => {
    observer.disconnect()
  }
  observer.observe(form)
  form.addEventListener('wheel', settle, { once: true, passive: true })
  form.addEventListener('touchstart', settle, { once: true, passive: true })
  setTimeout(settle, 2000)
}
const btnSize = computed(() => (props.size === 'sm' ? ('icon-sm' as const) : ('icon' as const)))
const qemuLimits = computed(() =>
  qemuResourceLimits(
    runnerStore.runnerById(props.workspace.runner_id),
    UNLISTED_RUNNER_QEMU_LIMITS,
  ),
)
function syncForm(workspace: Workspace): void {
  const form = workspaceSettingsForm(workspace)
  name.value = form.name
  selectedCredentialIds.value = form.credentialIds
  selectedPluginIds.value = form.pluginIds
  qemuVcpus.value = form.vcpus
  qemuMemoryMb.value = form.memoryMb
  qemuDiskSizeGb.value = form.diskSizeGb
  desktopWidth.value = form.desktopWidth
  desktopHeight.value = form.desktopHeight
  sharing.value = form.sharing
}
watch(
  () => props.workspace,
  (workspace) => {
    if (!open.value) syncForm(workspace)
  },
  { immediate: true, deep: true },
)
const draft = useWorkspaceDraftHandoff({
  open,
  resumeDraftId: () => props.resumeDraftId,
  restore: (fields) => {
    if (fields.mode !== 'edit' || fields.workspaceId !== props.workspace.id) return false
    name.value = fields.name
    selectedCredentialIds.value = [...fields.credentialIds]
    selectedPluginIds.value = [...fields.pluginIds]
    qemuVcpus.value = fields.qemuVcpus ?? props.workspace.qemu_vcpus
    qemuMemoryMb.value = fields.qemuMemoryMb ?? props.workspace.qemu_memory_mb
    qemuDiskSizeGb.value = fields.qemuDiskSizeGb ?? props.workspace.qemu_disk_size_gb
    desktopWidth.value = fields.desktopWidth ?? props.workspace.desktop_width
    desktopHeight.value = fields.desktopHeight ?? props.workspace.desktop_height
    // Drafts come from adding a credential, which only the sub page offers.
    page.value = 'access'
    return true
  },
  resetFields: () => {
    page.value = 'main'
    syncForm(props.workspace)
  },
  onSaveError: (message) => {
    emit('draftError', message)
  },
})
const { restoringDraftId, draftError, close: handleClose } = draft
async function handleOpen(): Promise<void> {
  if (props.disabled) return
  open.value = true
  if (restoringDraftId.value && props.resumeDraftId === restoringDraftId.value) {
    await Promise.all([
      credentialStore.fetchCredentials(),
      runnerStore.runners.length ? Promise.resolve() : runnerStore.fetchRunners(),
    ])
    return
  }
  page.value = 'main'
  syncForm(props.workspace)
  await Promise.all([
    credentialStore.fetchCredentials(),
    runnerStore.runners.length ? Promise.resolve() : runnerStore.fetchRunners(),
  ])
}
const resourceSelectionValid = computed(
  () =>
    isDesktopSizeValid(desktopWidth.value, desktopHeight.value) &&
    areQemuResourcesValid(
      { vcpus: qemuVcpus.value, memoryMb: qemuMemoryMb.value, diskSizeGb: qemuDiskSizeGb.value },
      qemuLimits.value,
    ),
)
function buildPayload(): WorkspaceUpdateInput {
  return workspaceUpdatePayload(props.workspace, form.value)
}
async function handleSubmit(): Promise<void> {
  if (
    submitting.value ||
    !dirty.value ||
    !name.value.trim() ||
    !selectionValid.value ||
    !resourceSelectionValid.value ||
    props.disabled
  )
    return
  submitting.value = true
  try {
    const saved = await workspaceStore.updateWorkspace(props.workspace.id, buildPayload())
    if (!saved) return
    draft.discardDraft()
    await workspaceStore.fetchWorkspaceDetail(props.workspace.id)
    syncForm(props.workspace)
    open.value = false
  } finally {
    submitting.value = false
  }
}
function navigateToCredentials(link: CredentialLink): Promise<void> {
  return draft.handoff(
    {
      mode: 'edit',
      workspaceId: props.workspace.id,
      name: name.value,
      credentialIds: [...selectedCredentialIds.value],
      pluginIds: [...selectedPluginIds.value],
      qemuVcpus: qemuVcpus.value,
      qemuMemoryMb: qemuMemoryMb.value,
      qemuDiskSizeGb: qemuDiskSizeGb.value,
      desktopWidth: desktopWidth.value,
      desktopHeight: desktopHeight.value,
    },
    `/workspaces/${props.workspace.id}`,
    link,
  )
}
const form = computed(() => ({
  name: name.value,
  credentialIds: selectedCredentialIds.value,
  pluginIds: selectedPluginIds.value,
  vcpus: qemuVcpus.value,
  memoryMb: qemuMemoryMb.value,
  diskSizeGb: qemuDiskSizeGb.value,
  desktopWidth: desktopWidth.value,
  desktopHeight: desktopHeight.value,
  sharing: sharing.value,
}))
const dirty = computed(() => isWorkspaceSettingsChanged(props.workspace, form.value))
/** Members never see the owner's selection; it stays as it is. */
const selectionValid = computed(() => !isOwner.value || pluginSelectionValid.value)
const canSave = computed(
  () =>
    !submitting.value &&
    !props.disabled &&
    dirty.value &&
    !!name.value.trim() &&
    selectionValid.value &&
    resourceSelectionValid.value,
)
/** Resource changes restart a running workspace; say so before saving. */
const restartsOnSave = computed(() => {
  if (props.workspace.status !== 'running') return false
  return (
    props.workspace.qemu_vcpus !== qemuVcpus.value ||
    props.workspace.qemu_memory_mb !== qemuMemoryMb.value ||
    props.workspace.qemu_disk_size_gb !== qemuDiskSizeGb.value
  )
})

defineExpose({ show: handleOpen })
</script>

<template>
  <Dialog :open="open" @update:open="(value) => (value ? handleOpen() : handleClose())">
    <DialogTrigger v-if="!hideTrigger" as-child>
      <Button
        variant="ghost"
        :size="btnSize"
        title="Edit workspace"
        :disabled="props.disabled"
        @click.stop="handleOpen"
      >
        <Pencil :size="14" />
      </Button>
    </DialogTrigger>

    <DialogContent
      class="h-[min(41rem,calc(100dvh-2rem))] gap-0 p-0 sm:max-w-xl"
      data-testid="edit-workspace-dialog"
      @open-auto-focus="handleOpenAutoFocus"
      @escape-key-down="handleEscapeKeyDown"
    >
      <div class="flex shrink-0 items-start gap-1.5 px-6 pt-6 pb-4 pr-14">
        <Transition
          enter-active-class="transition-[opacity,translate] duration-200"
          enter-from-class="opacity-0 translate-x-2"
          leave-active-class="transition-opacity duration-100"
          leave-to-class="opacity-0"
        >
          <Button
            v-if="page === 'access'"
            :ref="setBackButton"
            variant="ghost"
            size="icon-sm"
            type="button"
            class="-mt-1.5 -ml-2.5"
            aria-label="Back to workspace settings"
            data-testid="edit-workspace-back"
            @click="showPage('main')"
          >
            <ChevronLeft />
          </Button>
        </Transition>
        <Transition
          mode="out-in"
          enter-active-class="transition-[opacity,translate] duration-200"
          :enter-from-class="
            page === 'access' ? 'opacity-0 translate-x-3' : 'opacity-0 -translate-x-3'
          "
          leave-active-class="transition-opacity duration-100"
          leave-to-class="opacity-0"
        >
          <DialogHeader :key="page" class="min-w-0">
            <DialogTitle>{{
              page === 'access' ? 'Plugins & Credentials' : 'Edit workspace'
            }}</DialogTitle>
            <DialogDescription>{{
              page === 'access'
                ? 'Plugins add skills and tools. Credentials give agents access to services.'
                : 'Changes apply when you save.'
            }}</DialogDescription>
          </DialogHeader>
        </Transition>
      </div>

      <div class="grid min-h-0 flex-1 grid-cols-1 grid-rows-1 overflow-hidden">
        <div
          class="col-start-1 row-start-1 min-h-0 overflow-y-auto px-6 pt-1 pb-6 transition-[translate,opacity] duration-300 ease-[cubic-bezier(0.32,0.72,0,1)] motion-reduce:transition-none"
          :class="page === 'main' ? 'translate-x-0 opacity-100' : '-translate-x-1/4 opacity-0'"
          :inert="page !== 'main' || undefined"
          :aria-hidden="page !== 'main' || undefined"
          data-testid="edit-workspace-main"
        >
          <form id="edit-workspace-form" class="flex flex-col gap-6" @submit.prevent="handleSubmit">
            <div>
              <label for="edit-workspace-name" class="mb-1.5 block text-sm font-medium">Name</label>
              <Input
                id="edit-workspace-name"
                v-model="name"
                :disabled="submitting || props.disabled"
                :aria-invalid="!name.trim() || undefined"
                placeholder="Workspace name"
              />
            </div>

            <WorkspaceSharingField
              v-if="isOwner"
              v-model="sharing"
              :disabled="submitting || props.disabled"
            />

            <WorkspaceAccessRow
              v-if="isOwner"
              :ref="setAccessRow"
              :summary="selectionSummary"
              :disabled="props.disabled"
              @open="showPage('access')"
            />

            <WorkspaceResourcesSection
              ref="resourcesSection"
              v-model:vcpus="qemuVcpus"
              v-model:memory-mb="qemuMemoryMb"
              v-model:disk-size-gb="qemuDiskSizeGb"
              v-model:desktop-width="desktopWidth"
              v-model:desktop-height="desktopHeight"
              :limits="qemuLimits"
              :disabled="submitting || props.disabled"
            />
          </form>
        </div>

        <div
          ref="accessScroller"
          class="col-start-1 row-start-1 min-h-0 overflow-y-auto bg-popover px-6 pt-1 pb-6 transition-[translate] duration-300 ease-[cubic-bezier(0.32,0.72,0,1)] motion-reduce:transition-none"
          :class="page === 'access' ? 'translate-x-0' : 'translate-x-full'"
          :inert="page !== 'access' || undefined"
          :aria-hidden="page !== 'access' || undefined"
          data-testid="edit-workspace-access-page"
        >
          <WorkspacePluginCredentialSelection
            v-if="isOwner"
            v-model:plugin-ids="selectedPluginIds"
            v-model:credential-ids="selectedCredentialIds"
            :disabled="submitting || props.disabled"
            :active="open"
            @validity-change="pluginSelectionValid = $event"
            @summary-change="selectionSummary = $event"
            @add-credential="(serviceId) => navigateToCredentials(serviceId ? { serviceId } : {})"
            @reconnect-credential="(reconnectId) => navigateToCredentials({ reconnectId })"
          />
          <WorkspacePluginSettingsForm
            v-if="isOwner"
            :workspace-id="workspace.id"
            :active="open && page === 'access'"
            :disabled="submitting || props.disabled"
          />
          <p v-if="draftError" class="mt-4 text-xs text-destructive" role="alert">
            {{ draftError }}
          </p>
        </div>
      </div>

      <DialogFooter class="shrink-0 items-center border-t border-border px-6 py-4">
        <p
          v-if="restartsOnSave"
          class="mr-auto flex items-center gap-1.5 text-xs text-warning"
          data-testid="edit-workspace-restart-hint"
        >
          <RotateCw :size="13" aria-hidden="true" />Saving restarts the workspace.
        </p>
        <Button variant="outline" type="button" :disabled="submitting" @click="handleClose"
          >Cancel</Button
        >
        <Button
          type="submit"
          form="edit-workspace-form"
          data-testid="edit-workspace-save"
          :disabled="!canSave"
        >
          {{ submitting ? 'Saving…' : 'Save changes' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
