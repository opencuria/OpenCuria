<script setup lang="ts">
/** One product key: seats used, edit and delete, and the workspaces holding its seats. */
import { ChevronDown, Key, Pencil, Trash2 } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import SettingsRow from './SettingsRow.vue'
import { windowsActivationLabel } from '@opencuria/chat-core/windowsLicense'
import type { WindowsProductKey } from '@opencuria/client/types/windowsLicensing'

defineProps<{ productKey: WindowsProductKey }>()
const emit = defineEmits<{ edit: [key: WindowsProductKey]; delete: [key: WindowsProductKey] }>()

function keyTitle(item: WindowsProductKey): string {
  return item.label || 'Product key'
}
</script>

<template>
  <SettingsRow :data-testid="`windows-key-${productKey.id}`">
    <template #icon><Key :size="16" /></template>
    <div class="min-w-0 space-y-0.5">
      <div class="truncate text-sm font-medium">{{ keyTitle(productKey) }}</div>
      <div class="font-mono text-xs text-muted-foreground">…{{ productKey.key_suffix }}</div>
    </div>
    <template #badges>
      <Badge
        variant="outline"
        :title="`${productKey.used_seats} of ${productKey.seats} seats used`"
      >
        {{ productKey.used_seats }}/{{ productKey.seats }}
      </Badge>
    </template>
    <template #actions>
      <Button
        size="icon-sm"
        variant="ghost"
        :aria-label="`Edit ${keyTitle(productKey)}`"
        :data-testid="`windows-key-edit-${productKey.id}`"
        @click="emit('edit', productKey)"
      >
        <Pencil />
      </Button>
      <Tooltip :disabled="productKey.used_seats === 0">
        <TooltipTrigger as-child>
          <span class="inline-flex">
            <Button
              size="icon-sm"
              variant="ghost"
              :aria-label="`Delete ${keyTitle(productKey)}`"
              :disabled="productKey.used_seats > 0"
              :data-testid="`windows-key-delete-${productKey.id}`"
              @click="emit('delete', productKey)"
            >
              <Trash2 />
            </Button>
          </span>
        </TooltipTrigger>
        <TooltipContent>
          In use by {{ productKey.used_seats }} workspace{{
            productKey.used_seats === 1 ? '' : 's'
          }}
        </TooltipContent>
      </Tooltip>
    </template>
    <template v-if="productKey.assignments.length" #detail>
      <Collapsible>
        <CollapsibleTrigger
          class="group inline-flex items-center gap-1 rounded-sm text-xs text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          :data-testid="`windows-key-assignments-${productKey.id}`"
        >
          {{ productKey.assignments.length }} assigned
          <ChevronDown
            class="size-3.5 transition-transform group-data-[state=open]:rotate-180"
            aria-hidden="true"
          />
        </CollapsibleTrigger>
        <CollapsibleContent>
          <ul class="mt-2 space-y-1 text-xs">
            <li
              v-for="(assignment, index) in productKey.assignments"
              :key="index"
              class="flex items-center justify-between gap-3"
            >
              <span class="min-w-0 truncate">{{ assignment.owner_label }}</span>
              <span class="shrink-0 text-muted-foreground">
                {{ windowsActivationLabel(assignment.activation_status).label }}
              </span>
            </li>
          </ul>
        </CollapsibleContent>
      </Collapsible>
    </template>
  </SettingsRow>
</template>
