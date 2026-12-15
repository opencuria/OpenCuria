<script setup lang="ts">
/** Marks a workspace another member shares with the user, naming its owner. */
import { computed } from 'vue'
import { Users } from '@lucide/vue'
import { sharedByLabel, type WorkspaceAccess } from '@opencuria/chat-core/workspaceAccess'

const props = withDefaults(
  defineProps<{ workspace: { access?: WorkspaceAccess; owner_label?: string }; size?: number }>(),
  { size: 12 },
)

const label = computed(() => sharedByLabel(props.workspace))
</script>

<template>
  <span
    v-if="label"
    class="inline-flex shrink-0 items-center text-muted-foreground"
    :title="label"
    data-testid="workspace-shared-mark"
    ><Users :size="size" aria-hidden="true" /><span class="sr-only">{{ label }}</span></span
  >
</template>
