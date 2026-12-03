<script setup lang="ts">
import { onMounted, computed, nextTick, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import WorkspacePluginCredentialSelection from './WorkspacePluginCredentialSelection.vue'
import { useAuthStore } from '@/stores/auth'
import {
  useWorkspaceDraftHandoff,
  workspaceReturnPath,
  type CredentialLink,
} from '@/composables/useWorkspaceDraftHandoff'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useRunnerStore } from '@/stores/runners'
import { useImageStore } from '@/stores/images'
import {
  areQemuResourcesValid,
  compatibleRunners,
  defaultWorkspaceImageOption,
  definitionImageInstanceForRunner,
  fitQemuResources,
  qemuResourceLimits,
  type QemuResourceLimits,
} from '@opencuria/chat-core/workspaceCreation'
import { Plus } from '@lucide/vue'
import { OPEN_SETTINGS_EVENT, type SettingsTabId } from '@/lib/settingsTabs'
import { useWorkspaceImageReadiness } from '@/composables/useWorkspaceImageReadiness'
import CreateWorkspaceAdvanced from './CreateWorkspaceAdvanced.vue'
import WorkspaceImageSelect from './WorkspaceImageSelect.vue'
import WorkspaceImageUnavailable from './WorkspaceImageUnavailable.vue'
import WorkspaceRepoInput from './WorkspaceRepoInput.vue'
import { withRepository } from './repositoryList'
import { imageSelectEntries, type SelectableImageOption } from './workspaceImageEntries'

const workspaceStore = useWorkspaceStore()
const runnerStore = useRunnerStore()
const imageStore = useImageStore()
const route = useRoute()
const authStore = useAuthStore()

const props = withDefaults(
  defineProps<{ resumeDraftId?: string | undefined; hideTrigger?: boolean }>(),
  {
    resumeDraftId: undefined,
    hideTrigger: false,
  },
)
const emit = defineEmits<{
  created: [workspaceId: string | null]
  draftError: [message: string]
  handoff: []
}>()

const open = defineModel<boolean>('open', { default: false })
const activeTab = ref<'basic' | 'advanced'>('basic')
const name = ref('')
const selectedCredentialIds = ref<string[]>([])
const selectedPluginIds = ref<string[]>([])
const pluginSelectionValid = ref(false)
const runnerId = ref('')
const qemuVcpus = ref(2)
const qemuMemoryMb = ref(4096)
const qemuDiskSizeGb = ref(50)
const repoInput = ref('')
const repos = ref<string[]>([])
const submitting = ref(false)

// Image-based creation
const selectedImageValue = ref('')

const restorationPending = ref(false)
const draft = useWorkspaceDraftHandoff({
  open,
  resumeDraftId: () => props.resumeDraftId,
  restore: (fields) => {
    if (fields.mode !== 'create') return false
    restorationPending.value = true
    name.value = fields.name
    selectedCredentialIds.value = [...fields.credentialIds]
    selectedPluginIds.value = [...fields.pluginIds]
    repos.value = [...(fields.repos ?? [])]
    runnerId.value = fields.runnerId ?? ''
    qemuVcpus.value = fields.qemuVcpus ?? 2
    qemuMemoryMb.value = fields.qemuMemoryMb ?? 4096
    qemuDiskSizeGb.value = fields.qemuDiskSizeGb ?? 50
    selectedImageValue.value = fields.imageValue ?? ''
    return true
  },
  resetFields: () => {
    activeTab.value = 'basic'
    name.value = ''
    selectedCredentialIds.value = []
    selectedPluginIds.value = []
    runnerId.value = ''
    qemuVcpus.value = 2
    qemuMemoryMb.value = 4096
    qemuDiskSizeGb.value = 50
    repoInput.value = ''
    repos.value = []
    selectedImageValue.value = ''
  },
  onSaveError: (message) => {
    emit('draftError', message)
  },
  onHandoff: () => {
    emit('handoff')
  },
})
const { restoringDraftId, draftError, close: handleClose } = draft

const imageReadiness = useWorkspaceImageReadiness()
const groupedImageOptions = imageReadiness.imageOptions
/**
 * Nothing to start from: explain instead of showing a form that cannot be
 * submitted. A restored draft keeps its form so the user's input stays visible.
 */
const imageUnavailable = computed<'error' | 'empty' | null>(() => {
  if (!imageReadiness.checked.value || imageReadiness.ready.value || restoringDraftId.value)
    return null
  return imageReadiness.error.value ? 'error' : 'empty'
})
const imageSetupTab = computed<SettingsTabId>(() =>
  imageReadiness.onlineRunner.value ? 'image-definitions' : 'runners',
)

function openImageSetup(): void {
  const tab = imageSetupTab.value
  handleClose()
  window.dispatchEvent(new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { tab } }))
}

const imageEntries = computed(() => imageSelectEntries(groupedImageOptions.value))

const selectableOptionsByValue = computed(
  () =>
    new Map(
      imageEntries.value.flatMap((entry) =>
        entry.type === 'image' ? [[entry.value, entry.option] as const] : [],
      ),
    ),
)

const selectedImageOption = computed<SelectableImageOption | null>(() => {
  if (!selectedImageValue.value) return null
  return selectableOptionsByValue.value.get(selectedImageValue.value) ?? null
})

const isFromImage = computed(() => !!selectedImageOption.value)
const isCapturedClone = computed(() => selectedImageOption.value?.kind === 'captured')

const compatibleRunnerOptions = computed(() =>
  compatibleRunners(selectedImageOption.value, runnerStore.runners).map((runner) => ({
    value: runner.id,
    label: runner.name || runner.id.slice(0, 8),
  })),
)

const selectedDefinitionImageInstanceId = computed<string | null>(() =>
  definitionImageInstanceForRunner(
    selectedImageOption.value,
    runnerId.value || compatibleRunnerOptions.value[0]?.value,
  ),
)

watch(selectedImageOption, (option, previousOption) => {
  if (!restorationPending.value && previousOption && previousOption.value !== option?.value) {
    selectedCredentialIds.value = []
    selectedPluginIds.value = []
  }
})

watch(
  compatibleRunnerOptions,
  (runnerOptions) => {
    const compatibleRunnerIds = runnerOptions.map((entry) => entry.value)
    if (!compatibleRunnerIds.length) {
      if (!restorationPending.value) runnerId.value = ''
      return
    } else if (!compatibleRunnerIds.includes(runnerId.value)) {
      if (restorationPending.value) return
      runnerId.value = compatibleRunnerIds[0] ?? ''
    }
  },
  { immediate: true },
)

watch(
  [() => open.value, imageEntries],
  () => {
    if (!open.value) return
    const nextDefault = defaultWorkspaceImageOption(groupedImageOptions.value)
    if (!nextDefault) {
      if (!restoringDraftId.value) selectedImageValue.value = ''
      return
    }
    if (!selectedImageValue.value && !restoringDraftId.value) {
      selectedImageValue.value = nextDefault.value
    }
  },
  { immediate: true },
)

onMounted(async () => {
  await imageReadiness.check()
  if (props.resumeDraftId) {
    await nextTick()
    restorationPending.value = false
  }
})

const effectiveQemuRunner = computed(() => {
  if (runnerId.value) {
    return runnerStore.runners.find((runner) => runner.id === runnerId.value) ?? null
  }
  return null
})

const advancedRunnerOptions = computed(() => {
  if (isFromImage.value) {
    return compatibleRunnerOptions.value
  }

  return runnerStore.onlineRunners.map((runner) => ({
    value: runner.id,
    label: runner.name || runner.id.slice(0, 8),
  }))
})

// The selected image's minimums (e.g. Windows) raise the runner's minimums and defaults.
const qemuLimits = computed(() =>
  qemuResourceLimits(effectiveQemuRunner.value, undefined, selectedImageOption.value?.minimums),
)

/** The limits of the previous run of the fitting watcher below. */
let lastLimits: QemuResourceLimits | null = null
watch(
  [() => open.value, qemuLimits, selectedImageValue],
  ([, limits]) => {
    const previousLimits = lastLimits ?? limits
    lastLimits = limits
    if (!open.value || isCapturedClone.value) return

    // A value still at the previous defaults was never customized, so it
    // follows the effective runner's defaults instead of a stale fallback.
    if (restorationPending.value) return
    const fitted = fitQemuResources(
      {
        vcpus: qemuVcpus.value,
        memoryMb: qemuMemoryMb.value,
        diskSizeGb: qemuDiskSizeGb.value,
      },
      previousLimits,
      limits,
    )
    qemuVcpus.value = fitted.vcpus
    qemuMemoryMb.value = fitted.memoryMb
    qemuDiskSizeGb.value = fitted.diskSizeGb
  },
  { immediate: true },
)

/** Add the repository URL still in the field, as pressing Add would. */
function addRepo(): void {
  const next = withRepository(repos.value, repoInput.value)
  if (!next) return
  repos.value = next
  repoInput.value = ''
}

/** Clone a captured image; the new workspace id, or null when refused. */
function createFromCaptured(capturedImageId: string): Promise<string | null> {
  return imageStore.createWorkspaceFromCapturedImage(capturedImageId, {
    name: name.value.trim(),
    credential_ids: selectedCredentialIds.value,
    plugin_ids: selectedPluginIds.value,
  })
}

/** Create from a definition's image on the chosen runner; false when refused. */
async function createFromDefinition(imageId: string): Promise<{ id: string | null } | false> {
  const beforeIds = new Set(workspaceStore.workspaces.map((entry) => entry.id))
  const success = await workspaceStore.createWorkspace({
    name: name.value.trim(),
    repos: repos.value,
    credential_ids: selectedCredentialIds.value,
    plugin_ids: selectedPluginIds.value,
    runner_id: runnerId.value || null,
    image_id: imageId,
    qemu_vcpus: qemuVcpus.value,
    qemu_memory_mb: qemuMemoryMb.value,
    qemu_disk_size_gb: qemuDiskSizeGb.value,
  })
  if (!success) return false
  const created = workspaceStore.workspaces.find((entry) => !beforeIds.has(entry.id))
  return { id: created?.id ?? null }
}

/** Create or clone; `{ id }` of the new workspace, or false when nothing was created. */
async function createWorkspace(
  option: SelectableImageOption,
): Promise<{ id: string | null } | false> {
  if (option.kind === 'captured') {
    const workspaceId = await createFromCaptured(option.capturedImageId)
    return workspaceId ? { id: workspaceId } : false
  }
  addRepo()
  const imageId = selectedDefinitionImageInstanceId.value
  return imageId ? createFromDefinition(imageId) : false
}

async function handleSubmit(): Promise<void> {
  const selectedOption = selectedImageOption.value
  if (!name.value.trim() || !pluginSelectionValid.value || !selectedOption) return
  submitting.value = true
  const created = await createWorkspace(selectedOption)
  submitting.value = false
  if (!created) return
  handleClose()
  emit('created', created.id)
}

watch(open, (isOpen) => {
  // The dialog stays mounted between uses; runners and images may have changed.
  if (isOpen) void imageReadiness.check()
})

function navigateToCredentials(link: CredentialLink): Promise<void> {
  addRepo()
  return draft.handoff(
    {
      mode: 'create',
      name: name.value,
      credentialIds: [...selectedCredentialIds.value],
      pluginIds: [...selectedPluginIds.value],
      repos: [...repos.value],
      runnerId: runnerId.value,
      qemuVcpus: qemuVcpus.value,
      qemuMemoryMb: qemuMemoryMb.value,
      qemuDiskSizeGb: qemuDiskSizeGb.value,
      imageValue: selectedImageValue.value,
    },
    workspaceReturnPath(route.path),
    link,
  )
}

const resourceSelectionValid = computed(
  () =>
    isCapturedClone.value ||
    areQemuResourcesValid(
      { vcpus: qemuVcpus.value, memoryMb: qemuMemoryMb.value, diskSizeGb: qemuDiskSizeGb.value },
      qemuLimits.value,
    ),
)
const isValid = computed(
  () =>
    name.value.trim().length > 0 &&
    !!selectedImageOption.value &&
    pluginSelectionValid.value &&
    resourceSelectionValid.value &&
    (selectedImageOption.value.kind === 'captured' || !!selectedDefinitionImageInstanceId.value),
)
</script>

<template>
  <Dialog :open="open" @update:open="(v) => (v ? (open = true) : handleClose())">
    <DialogTrigger v-if="!hideTrigger" as-child>
      <slot
        ><Button @click="open = true"><Plus />Create workspace</Button></slot
      >
    </DialogTrigger>

    <DialogContent class="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>Create Workspace</DialogTitle>
        <DialogDescription>
          Provision a new workspace VM. Start a harness session to run the agent.
        </DialogDescription>
      </DialogHeader>

      <DialogBody>
        <WorkspaceImageUnavailable
          v-if="imageUnavailable"
          :reason="imageUnavailable"
          :error="imageReadiness.error.value"
          :admin="authStore.isAdmin"
          :setup-tab="imageSetupTab"
          @retry="imageReadiness.check()"
          @setup="openImageSetup"
        />
        <form
          v-else
          id="create-workspace-form"
          class="flex flex-col gap-4"
          @submit.prevent="handleSubmit"
        >
          <div class="rounded-md border border-border bg-muted/50 p-1">
            <div class="grid grid-cols-2 gap-1">
              <Button
                type="button"
                size="sm"
                :variant="activeTab === 'basic' ? 'secondary' : 'ghost'"
                @click="activeTab = 'basic'"
              >
                Basic
              </Button>
              <Button
                type="button"
                size="sm"
                :variant="activeTab === 'advanced' ? 'secondary' : 'ghost'"
                @click="activeTab = 'advanced'"
              >
                Advanced settings
              </Button>
            </div>
          </div>

          <p v-if="activeTab === 'basic'" class="text-xs text-muted-foreground -mt-1">
            In most cases you can create directly from this tab. Advanced settings are optional.
          </p>

          <!-- Workspace name -->
          <div>
            <label class="text-sm font-medium text-foreground mb-1.5 block">Name</label>
            <Input v-model="name" placeholder="My workspace" />
          </div>

          <WorkspaceImageSelect
            v-model="selectedImageValue"
            :entries="imageEntries"
            :missing="imageReadiness.checked.value && !selectedImageOption"
          />

          <WorkspacePluginCredentialSelection
            v-model:plugin-ids="selectedPluginIds"
            v-model:credential-ids="selectedCredentialIds"
            :active="open"
            @validity-change="pluginSelectionValid = $event"
            @add-credential="(serviceId) => navigateToCredentials(serviceId ? { serviceId } : {})"
            @reconnect-credential="(reconnectId) => navigateToCredentials({ reconnectId })"
          />
          <p v-if="draftError" class="text-xs text-destructive" role="alert">{{ draftError }}</p>
          <p v-if="!resourceSelectionValid" class="text-xs text-destructive" role="alert">
            The restored QEMU resource values are outside this runner's limits. Adjust them before
            saving.
          </p>

          <WorkspaceRepoInput
            v-if="!isCapturedClone"
            v-model:repos="repos"
            v-model:pending="repoInput"
          />

          <CreateWorkspaceAdvanced
            v-if="activeTab === 'advanced'"
            v-model:runner-id="runnerId"
            v-model:vcpus="qemuVcpus"
            v-model:memory-mb="qemuMemoryMb"
            v-model:disk-size-gb="qemuDiskSizeGb"
            :captured="isCapturedClone"
            :runner-options="advancedRunnerOptions"
            :from-image="isFromImage"
            :limits="qemuLimits"
          />
        </form>
      </DialogBody>

      <DialogFooter>
        <Button variant="outline" type="button" @click="handleClose">{{
          imageUnavailable ? 'Close' : 'Cancel'
        }}</Button>
        <Button
          v-if="!imageUnavailable"
          type="submit"
          form="create-workspace-form"
          :disabled="!isValid || submitting"
        >
          {{
            submitting
              ? selectedImageOption?.kind === 'captured'
                ? 'Cloning…'
                : 'Creating…'
              : selectedImageOption?.kind === 'captured'
                ? 'Clone from Image'
                : 'Create'
          }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
