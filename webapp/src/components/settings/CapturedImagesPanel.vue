<!--
  CapturedImagesPanel — versioned captured images (one row per image).
  Polls (3s while capturing, otherwise 15s).
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useImageStore } from '@/stores/images'
import { usePolling } from '@/composables/usePolling'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { Collapsible, CollapsibleContent } from '@/components/ui/collapsible'
import ImageDeletionDialog from '@/components/images/ImageDeletionDialog.vue'
import ImageVersionList from '@/components/images/ImageVersionList.vue'
import SettingsSection from './SettingsSection.vue'
import SettingsRow from './SettingsRow.vue'
import CapturedImageActions from './CapturedImageActions.vue'
import CapturedImageSummary from './CapturedImageSummary.vue'
import CreateImageInstanceDialog from '@/components/workspaces/CreateImageInstanceDialog.vue'
import { Camera, Loader2 } from '@lucide/vue'
import { cn } from '@/lib/utils'
import type { CapturedImage, ImageInstance } from '@opencuria/client/types/images'
import type { DeletionTarget } from '@opencuria/client/types/runners'

const imageStore = useImageStore()

const pendingDelete = ref<{ target: DeletionTarget; name: string } | null>(null)
const editingId = ref<string | null>(null)
const editName = ref('')

const images = computed(() => imageStore.capturedImages)

function latestOf(image: CapturedImage): ImageInstance | undefined {
  return image.versions.find((version) => version.id === image.latest_id)
}

function isCapturing(image: CapturedImage): boolean {
  return image.versions.some((version) => version.status === 'capturing')
}

const hasCapturing = computed(() => images.value.some(isCapturing))

const { start } = usePolling(
  async () => {
    await imageStore.fetchCapturedImages()
  },
  computed(() => (hasCapturing.value ? 3000 : 15000)),
)

onMounted(() => {
  start()
})

function deleteImage(image: CapturedImage): void {
  pendingDelete.value = {
    target: { target_type: 'captured_image', target_id: image.id },
    name: image.name,
  }
}

function deleteVersion(image: CapturedImage, version: ImageInstance): void {
  pendingDelete.value = {
    target: { target_type: 'image', target_id: version.id },
    name: `${image.name} · v${String(version.version)}`,
  }
}

function startRename(image: CapturedImage): void {
  editingId.value = image.id
  editName.value = image.name
}

function cancelRename(): void {
  editingId.value = null
  editName.value = ''
}

async function confirmRename(image: CapturedImage): Promise<void> {
  const trimmed = editName.value.trim()
  if (!trimmed || trimmed === image.name) {
    cancelRename()
    return
  }
  await imageStore.renameCapturedImage(image.id, trimmed)
  editingId.value = null
}
</script>

<template>
  <div class="space-y-6">
    <SettingsSection
      description="Versioned images captured from your workspaces. New workspaces always use the latest version."
    >
      <template #actions>
        <CreateImageInstanceDialog />
      </template>

      <div
        v-if="!imageStore.capturedImagesLoaded && !images.length"
        class="flex justify-center py-12"
      >
        <LoadingSpinner :size="24" />
      </div>

      <div
        v-else-if="imageStore.error"
        class="rounded-md border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive"
      >
        {{ imageStore.error }}
      </div>

      <div
        v-else-if="!images.length"
        class="overflow-hidden rounded-lg border border-border bg-card"
      >
        <EmptyState
          :icon="Camera"
          title="No captured images yet"
          description="Capture a QEMU workspace to reuse its filesystem for new workspaces."
        />
      </div>

      <div
        v-else
        class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
      >
        <Collapsible v-for="image in images" :key="image.id" data-testid="captured-image-row">
          <SettingsRow
            :class="
              cn(image.status !== 'active' || !image.runner_online ? 'opacity-80' : undefined)
            "
          >
            <template #icon>
              <Loader2 v-if="isCapturing(image)" :size="16" class="animate-spin" />
              <Camera v-else :size="16" />
            </template>

            <CapturedImageSummary
              v-model:draft-name="editName"
              :image="image"
              :capturing="isCapturing(image)"
              :editing="editingId === image.id"
              @start-rename="startRename(image)"
              @confirm-rename="confirmRename(image)"
              @cancel-rename="cancelRename"
            />

            <template #actions>
              <CapturedImageActions
                :image="image"
                :latest="latestOf(image) ?? null"
                @delete="deleteImage(image)"
              />
            </template>
          </SettingsRow>
          <CollapsibleContent class="px-4 pb-3">
            <ImageVersionList
              :versions="image.versions"
              :can-delete="image.status === 'active'"
              @delete="(version) => deleteVersion(image, version)"
            />
          </CollapsibleContent>
        </Collapsible>
      </div>
    </SettingsSection>

    <ImageDeletionDialog
      :target="pendingDelete?.target ?? null"
      :name="pendingDelete?.name"
      @close="pendingDelete = null"
      @requested="imageStore.fetchCapturedImages"
    />
  </div>
</template>
