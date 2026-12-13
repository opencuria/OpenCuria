<script setup lang="ts">
/** One further credential of a plugin: its service, a fixed credential or one per workspace. */
import { Trash2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import type { PluginRequirementForm } from '@opencuria/chat-core/pluginForms'
import type { CredentialService } from '@opencuria/chat-core/plugins'
import type { CredentialOption } from './PluginVariableRow.vue'

defineProps<{
  index: number
  services: CredentialService[]
  /** Credentials of the chosen service the plugin may always use. */
  credentials: CredentialOption[]
  errors: string[]
  disabled: boolean
}>()

const requirement = defineModel<PluginRequirementForm>({ required: true })
const emit = defineEmits<{
  /** A service was chosen; the dialog updates every entry that refers to it. */
  service: [serviceId: string]
  /** '' lets each workspace add its own credential. */
  credential: [credentialId: string]
  remove: []
}>()

const EACH_WORKSPACE = '__each_workspace__'

function selected(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function chooseCredential(value: unknown): void {
  const credentialId = selected(value)
  emit('credential', credentialId === EACH_WORKSPACE ? '' : credentialId)
}

function update(patch: Partial<PluginRequirementForm>): void {
  requirement.value = { ...requirement.value, ...patch }
}
</script>

<template>
  <div
    class="space-y-2 rounded-lg border border-border bg-card p-3"
    :data-testid="`plugin-requirement-${index}`"
  >
    <div class="grid gap-2 sm:grid-cols-2">
      <Select
        :model-value="requirement.serviceId"
        @update:model-value="emit('service', selected($event))"
      >
        <SelectTrigger class="w-full" :data-testid="`plugin-requirement-service-${index}`"
          ><SelectValue placeholder="Credential service"
        /></SelectTrigger>
        <SelectContent>
          <SelectItem v-for="service in services" :key="service.id" :value="service.id"
            >{{ service.name
            }}{{ service.credential_type === 'mcp_oauth' ? ' · OAuth' : '' }}</SelectItem
          >
        </SelectContent>
      </Select>
      <Select
        :model-value="requirement.credentialId || EACH_WORKSPACE"
        :disabled="disabled || !requirement.serviceId"
        @update:model-value="chooseCredential"
      >
        <SelectTrigger
          class="w-full"
          :aria-label="`Credential for ${requirement.reqKey || 'this service'}`"
          :data-testid="`plugin-requirement-credential-${index}`"
          ><SelectValue
        /></SelectTrigger>
        <SelectContent>
          <SelectItem :value="EACH_WORKSPACE">Each workspace adds its own</SelectItem>
          <SelectItem v-for="credential in credentials" :key="credential.id" :value="credential.id"
            >Always use “{{ credential.name }}”</SelectItem
          >
        </SelectContent>
      </Select>
    </div>
    <div class="grid gap-2 sm:grid-cols-[1fr_auto] sm:items-center">
      <Input
        :model-value="requirement.reqKey"
        class="font-mono text-xs"
        aria-label="Key"
        placeholder="key"
        :disabled="disabled"
        @update:model-value="update({ reqKey: String($event) })"
      />
      <div class="flex items-center gap-2">
        <Switch
          :model-value="requirement.required"
          :aria-label="`Required: ${requirement.reqKey || 'credential'}`"
          :disabled="disabled || requirement.credentialType === 'mcp_oauth'"
          @update:model-value="update({ required: $event })"
        />
        <span class="text-xs text-muted-foreground">Required</span>
        <Button
          size="icon-sm"
          variant="ghost"
          type="button"
          class="text-muted-foreground hover:text-destructive"
          :aria-label="`Remove ${requirement.reqKey || 'credential'}`"
          @click="emit('remove')"
          ><Trash2
        /></Button>
      </div>
    </div>
    <ul v-if="errors.length" class="text-xs text-destructive">
      <li v-for="error in errors" :key="error">{{ error }}</li>
    </ul>
  </div>
</template>
