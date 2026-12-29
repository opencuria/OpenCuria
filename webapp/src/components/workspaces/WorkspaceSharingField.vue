<script setup lang="ts">
/**
 * How far the owner shares a workspace with every member of the organization.
 * Each level includes the ones above it in the list.
 */
import { computed } from 'vue'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  WORKSPACE_SHARING_OPTIONS,
  sharingReachesCredentials,
  type WorkspaceSharing,
} from '@opencuria/chat-core/workspaceAccess'

defineProps<{ disabled: boolean }>()
const sharing = defineModel<WorkspaceSharing>({ required: true })

const current = computed(() =>
  WORKSPACE_SHARING_OPTIONS.find((option) => option.value === sharing.value),
)
const reachesCredentials = computed(() => sharingReachesCredentials(sharing.value))

function choose(value: unknown): void {
  const option = WORKSPACE_SHARING_OPTIONS.find((candidate) => candidate.value === value)
  if (option) sharing.value = option.value
}
</script>

<template>
  <div data-testid="edit-workspace-sharing">
    <label for="edit-workspace-sharing" class="mb-1.5 block text-sm font-medium">Sharing</label>
    <Select :model-value="sharing" :disabled="disabled" @update:model-value="choose">
      <SelectTrigger
        id="edit-workspace-sharing"
        class="w-full"
        data-testid="edit-workspace-sharing-select"
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem
          v-for="option in WORKSPACE_SHARING_OPTIONS"
          :key="option.value"
          :value="option.value"
          :data-testid="`edit-workspace-sharing-${option.value}`"
          >{{ option.label }}</SelectItem
        >
      </SelectContent>
    </Select>
    <p class="mt-1.5 text-xs text-muted-foreground" data-testid="edit-workspace-sharing-hint">
      {{ current?.description }}
      <template v-if="reachesCredentials"> They work with its credentials and plugins. </template>
    </p>
  </div>
</template>
