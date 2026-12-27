<!--
  CoreCapabilitiesSection — admin switches for core capabilities (Computer Use,
  Apps). They are on in every workspace; an organization may switch one off,
  e.g. for compliance. Members never see this (it lives in the admin tab).
-->
<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { computed, onMounted, ref, watch } from 'vue'
import { Switch } from '@/components/ui/switch'
import SettingsSection from './SettingsSection.vue'
import SettingsLoadState from './SettingsLoadState.vue'
import { listCorePlugins, setCorePlugin } from '@/services/plugins.api'
import { useAuthStore } from '@/stores/auth'
import type { CorePlugin } from '@opencuria/chat-core/plugins'

const authStore = useAuthStore()
const organizationId = computed(() => authStore.activeOrganizationId)
const capabilities = ref<CorePlugin[]>([])
const loading = ref(true)
const error = ref<string | null>(null)
const saving = ref<string[]>([])
const saveError = ref('')

async function load(): Promise<void> {
  const requested = organizationId.value
  loading.value = true
  error.value = null
  try {
    const listed = await listCorePlugins()
    if (requested !== organizationId.value) return
    capabilities.value = listed
  } catch (cause: unknown) {
    if (requested !== organizationId.value) return
    error.value = errorMessage(cause, 'Failed to load capabilities')
  } finally {
    if (requested === organizationId.value) loading.value = false
  }
}

async function toggle(capability: CorePlugin, enabled: boolean): Promise<void> {
  saving.value = [...saving.value, capability.id]
  saveError.value = ''
  try {
    const updated = await setCorePlugin(capability.id, enabled)
    capabilities.value = capabilities.value.map((item) => (item.id === updated.id ? updated : item))
  } catch {
    saveError.value = `Failed to update ${capability.name}`
  } finally {
    saving.value = saving.value.filter((id) => id !== capability.id)
  }
}

onMounted(() => {
  void load()
})
watch(organizationId, () => {
  void load()
})
</script>

<template>
  <SettingsSection
    title="Core capabilities"
    description="On in every workspace without setup. Switch one off to keep agents in this organization from using it."
    data-testid="core-capabilities"
  >
    <SettingsLoadState :loading="loading" :error="error">
      <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
        <div
          v-for="capability in capabilities"
          :key="capability.id"
          class="flex items-center justify-between gap-4 px-4 py-4"
        >
          <label :for="`core-${capability.id}`" class="min-w-0 flex-1 cursor-pointer space-y-1">
            <div class="text-sm font-medium text-foreground">{{ capability.name }}</div>
            <p class="text-sm text-muted-foreground">{{ capability.description }}</p>
          </label>
          <Switch
            :id="`core-${capability.id}`"
            :model-value="capability.enabled"
            :disabled="saving.includes(capability.id)"
            :aria-label="`${capability.enabled ? 'Switch off' : 'Switch on'} ${capability.name}`"
            :data-testid="`core-toggle-${capability.id}`"
            @update:model-value="(value) => toggle(capability, Boolean(value))"
          />
        </div>
      </div>
      <p v-if="saveError" class="text-xs text-destructive" role="alert">{{ saveError }}</p>
    </SettingsLoadState>
  </SettingsSection>
</template>
