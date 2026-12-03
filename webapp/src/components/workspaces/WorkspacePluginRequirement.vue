<script setup lang="ts">
/** One credential a selected plugin needs: fixed, chosen from the service, or to add. */
import { KeyRound, Plus } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { credentialSourceLabel } from '@opencuria/chat-core/plugins'
import type { RequirementView } from './workspacePluginRequirementView'

defineProps<{
  view: RequirementView
  disabled: boolean
  /** Select value that attaches no credential for an optional requirement. */
  none: string
}>()

const emit = defineEmits<{
  choose: [value: unknown]
  reconnect: [credentialId: string]
  add: [serviceId: string]
}>()
</script>

<template>
  <li
    class="flex min-h-7 flex-wrap items-center gap-2 text-xs"
    :data-testid="`workspace-plugin-requirement-${view.requirement.key}`"
  >
    <KeyRound
      :size="13"
      class="shrink-0"
      :class="view.missing ? 'text-destructive' : 'text-muted-foreground'"
      aria-hidden="true"
    />
    <span class="min-w-[8rem] flex-1 truncate text-foreground">
      {{ view.requirement.service_name
      }}<span v-if="!view.requirement.required" class="text-muted-foreground"> · optional</span>
    </span>
    <span v-if="view.requirement.credential_id" class="text-muted-foreground">{{
      credentialSourceLabel(view.requirement)
    }}</span>
    <div v-else class="ml-auto flex items-center gap-1.5">
      <Select
        v-if="view.choices.length"
        :model-value="view.attachedId"
        :disabled="disabled"
        @update:model-value="emit('choose', $event)"
      >
        <SelectTrigger
          size="sm"
          class="h-7! w-44 bg-background text-xs"
          :aria-invalid="view.missing || undefined"
          :aria-label="`Credential for ${view.requirement.service_name}`"
          ><SelectValue placeholder="Choose credential"
        /></SelectTrigger>
        <SelectContent>
          <SelectItem v-if="!view.requirement.required" :value="none">None</SelectItem>
          <SelectItem
            v-for="credential in view.choices"
            :key="credential.id"
            :value="credential.id"
            >{{ credential.name }}</SelectItem
          >
        </SelectContent>
      </Select>
      <template v-for="{ credential, manageable } in view.disconnected" :key="credential.id">
        <Button
          v-if="manageable"
          size="xs"
          variant="outline"
          type="button"
          :disabled="disabled"
          @click="emit('reconnect', credential.id)"
          >Reconnect {{ credential.name }}</Button
        >
        <span v-else class="text-muted-foreground"
          >{{ credential.name }} needs its owner to reconnect</span
        >
      </template>
      <Button
        :size="view.choices.length ? 'icon-xs' : 'xs'"
        :variant="view.missing && !view.choices.length ? 'default' : 'ghost'"
        type="button"
        :disabled="disabled"
        :aria-label="`Add ${view.requirement.service_name} credential`"
        :title="`Add ${view.requirement.service_name} credential`"
        @click="emit('add', view.requirement.service_id)"
        ><Plus />{{ view.choices.length ? '' : 'Add credential' }}</Button
      >
    </div>
  </li>
</template>
