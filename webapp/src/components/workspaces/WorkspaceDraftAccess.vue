<script setup lang="ts">
/**
 * Plugins and credentials of a workspace being created; adding or
 * reconnecting a credential leaves the dialog through a saved draft.
 */
import type { CredentialLink } from '@/composables/useWorkspaceDraftHandoff'
import WorkspacePluginCredentialSelection from './WorkspacePluginCredentialSelection.vue'

defineProps<{
  active: boolean
  /** Why the draft could not be saved for the credential detour. */
  draftError: string | null
}>()

const pluginIds = defineModel<string[]>('pluginIds', { required: true })
const credentialIds = defineModel<string[]>('credentialIds', { required: true })
const emit = defineEmits<{
  'validity-change': [valid: boolean]
  credentials: [link: CredentialLink]
}>()
</script>

<template>
  <WorkspacePluginCredentialSelection
    v-model:plugin-ids="pluginIds"
    v-model:credential-ids="credentialIds"
    :active="active"
    @validity-change="emit('validity-change', $event)"
    @add-credential="(serviceId) => emit('credentials', serviceId ? { serviceId } : {})"
    @reconnect-credential="(reconnectId) => emit('credentials', { reconnectId })"
  />
  <p v-if="draftError" class="text-xs text-destructive" role="alert">{{ draftError }}</p>
</template>
