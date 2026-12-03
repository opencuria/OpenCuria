<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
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
import { useImageStore } from '@/stores/images'
import WorkspacePluginCredentialSelection from './WorkspacePluginCredentialSelection.vue'
import {
  useWorkspaceDraftHandoff,
  workspaceReturnPath,
  type CredentialLink,
} from '@/composables/useWorkspaceDraftHandoff'
import type { ImageInstance } from '@opencuria/client/types/images'

const props = defineProps<{
  imageInstance: ImageInstance
  /** Create from the captured image so the backend always picks its latest version. */
  capturedImageId: string
  disabled?: boolean
}>()
const route = useRoute()
const router = useRouter()
const imageStore = useImageStore()
const open = ref(false)
const name = ref('')
const selectedCredentialIds = ref<string[]>([])
const selectedPluginIds = ref<string[]>([])
const pluginSelectionValid = ref(false)
const submitting = ref(false)

const isValid = computed(() => name.value.trim().length > 0 && pluginSelectionValid.value)

// The resumed draft opens the general create dialog with this image selected.
const draft = useWorkspaceDraftHandoff({
  open,
  resetFields: () => {
    name.value = ''
    selectedCredentialIds.value = []
    selectedPluginIds.value = []
  },
})
const { draftError, close: handleClose } = draft

async function handleSubmit(): Promise<void> {
  if (props.disabled || !isValid.value) return
  submitting.value = true
  const data = {
    name: name.value.trim(),
    credential_ids: selectedCredentialIds.value,
    plugin_ids: selectedPluginIds.value,
  }
  const workspaceId = await imageStore.createWorkspaceFromCapturedImage(props.capturedImageId, data)
  submitting.value = false
  if (workspaceId) {
    handleClose()
    await router.push(`/workspaces/${workspaceId}`)
  }
}

function navigateToCredentials(link: CredentialLink): Promise<void> {
  return draft.handoff(
    {
      mode: 'create',
      name: name.value,
      credentialIds: [...selectedCredentialIds.value],
      pluginIds: [...selectedPluginIds.value],
      imageValue: `captured:${props.imageInstance.id}`,
    },
    workspaceReturnPath(route.path),
    link,
  )
}
</script>

<template>
  <Dialog :open="open" @update:open="(value) => (value ? (open = true) : handleClose())">
    <DialogTrigger as-child><slot /></DialogTrigger>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Clone Workspace from Image</DialogTitle>
        <DialogDescription>
          Creates a new workspace from this image. Choose plugins and credentials explicitly; image
          contents do not retain credential associations.
        </DialogDescription>
      </DialogHeader>
      <DialogBody>
        <form id="clone-from-image-form" class="flex flex-col gap-4" @submit.prevent="handleSubmit">
          <div class="rounded-md border border-border bg-muted/50 p-3 text-sm">
            <div class="mb-1 font-medium text-foreground">
              {{ props.imageInstance.name }}
              <span v-if="props.imageInstance.version" class="text-muted-foreground"
                >· v{{ props.imageInstance.version }} (latest)</span
              >
            </div>
            <div class="text-xs text-muted-foreground">
              Only credentials and plugins selected below will be attached.
            </div>
          </div>
          <div>
            <label class="mb-1.5 block text-sm font-medium text-foreground"
              >New workspace name</label
            >
            <Input v-model="name" placeholder="e.g. feature-x" />
          </div>
          <WorkspacePluginCredentialSelection
            v-model:plugin-ids="selectedPluginIds"
            v-model:credential-ids="selectedCredentialIds"
            :active="open"
            @validity-change="pluginSelectionValid = $event"
            @add-credential="(serviceId) => navigateToCredentials(serviceId ? { serviceId } : {})"
            @reconnect-credential="(reconnectId) => navigateToCredentials({ reconnectId })"
          />
          <p v-if="draftError" class="text-xs text-destructive" role="alert">{{ draftError }}</p>
          <p v-if="!isValid" class="text-xs text-destructive">
            Choose all required credentials and resolve unavailable selections before cloning.
          </p>
        </form>
      </DialogBody>
      <DialogFooter>
        <Button variant="outline" type="button" :disabled="submitting" @click="handleClose"
          >Cancel</Button
        >
        <Button
          type="submit"
          form="clone-from-image-form"
          :disabled="!isValid || submitting || props.disabled"
        >
          {{ submitting ? 'Cloning…' : 'Clone Workspace' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
