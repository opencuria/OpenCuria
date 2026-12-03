<script setup lang="ts">
/** Why no workspace can be created yet, with the next step for admins. */
import { computed } from 'vue'
import { CloudAlert, Layers } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import EmptyState from '@/components/common/EmptyState.vue'
import type { SettingsTabId } from '@/lib/settingsTabs'

const props = defineProps<{
  reason: 'error' | 'empty'
  error: string | null
  admin: boolean
  /** Where an admin sets up the first image. */
  setupTab: SettingsTabId
}>()

const emit = defineEmits<{ retry: []; setup: [] }>()

const emptyDescription = computed(() => {
  if (!props.admin) {
    return 'Workspaces start from an image. You can create one as soon as an image is ready.'
  }
  return props.setupTab === 'runners'
    ? 'Workspaces start from an image, built on a runner. Connect a runner first.'
    : 'Workspaces start from an image. Build one on your runner first.'
})
</script>

<template>
  <EmptyState
    v-if="reason === 'error'"
    :icon="CloudAlert"
    title="Couldn’t check available images"
    :description="error ?? undefined"
    data-testid="create-workspace-image-error"
  >
    <template #action>
      <Button variant="outline" size="sm" @click="emit('retry')">Try again</Button>
    </template>
  </EmptyState>
  <EmptyState
    v-else
    :icon="Layers"
    title="No workspace image yet"
    :description="emptyDescription"
    data-testid="create-workspace-no-image"
  >
    <template v-if="admin" #action>
      <Button size="sm" data-testid="create-workspace-image-setup" @click="emit('setup')">
        {{ setupTab === 'runners' ? 'Open runners' : 'Open image definitions' }}
      </Button>
    </template>
  </EmptyState>
</template>
