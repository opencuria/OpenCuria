<script setup lang="ts">
/** Start a workspace from the latest version, or delete the captured image. */
import { Copy, Trash2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import CreateWorkspaceFromImageInstanceDialog from '@/components/workspaces/CreateWorkspaceFromImageInstanceDialog.vue'
import type { CapturedImage, ImageInstance } from '@opencuria/client/types/images'

defineProps<{
  image: CapturedImage
  /** The latest ready version; null when none is ready. */
  latest: ImageInstance | null
}>()

const emit = defineEmits<{ delete: [] }>()
</script>

<template>
  <CreateWorkspaceFromImageInstanceDialog
    v-if="latest"
    :image-instance="latest"
    :captured-image-id="image.id"
    :disabled="!image.runner_online"
  >
    <Button variant="outline" size="sm" :disabled="!image.runner_online">
      <Copy />
      New workspace
    </Button>
  </CreateWorkspaceFromImageInstanceDialog>
  <Button
    variant="ghost"
    size="icon-sm"
    title="Delete image"
    aria-label="Delete image or inspect pending request"
    class="text-destructive hover:text-destructive"
    @click="emit('delete')"
  >
    <Trash2 />
  </Button>
</template>
