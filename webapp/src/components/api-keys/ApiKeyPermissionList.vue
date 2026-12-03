<script setup lang="ts">
import { computed } from 'vue'
import type { ApiKeyPermission } from '@opencuria/client/types/credentials'
import { Checkbox } from '@/components/ui/checkbox'

const props = defineProps<{
  permissions: readonly ApiKeyPermission[]
  /** Show each permission's description (the create dialog). */
  detailed?: boolean
  /** Keep at least one permission: an empty list would grant full access. */
  keepOne?: boolean
}>()

const selected = defineModel<string[]>('selected', { required: true })

const permissionGroups = computed(() => {
  const groups = new Map<string, ApiKeyPermission[]>()
  for (const permission of props.permissions) {
    const group = groups.get(permission.group)
    if (group) group.push(permission)
    else groups.set(permission.group, [permission])
  }
  return [...groups]
})

function isLocked(value: string): boolean {
  return props.keepOne && selected.value.length === 1 && selected.value[0] === value
}

function setPermission(value: string, checked: boolean | 'indeterminate'): void {
  if (checked === true) {
    if (!selected.value.includes(value)) selected.value = [...selected.value, value]
    return
  }
  if (isLocked(value)) return
  selected.value = selected.value.filter((permission) => permission !== value)
}
</script>

<template>
  <div :class="detailed ? 'space-y-3' : 'space-y-2'">
    <div v-for="[group, perms] in permissionGroups" :key="group">
      <p
        class="text-xs font-medium tracking-wide text-muted-foreground uppercase"
        :class="detailed ? 'mb-1.5' : 'mb-1'"
      >
        {{ group }}
      </p>
      <div :class="detailed ? 'space-y-1' : 'space-y-0.5'">
        <label
          v-for="perm in perms"
          :key="perm.value"
          class="flex cursor-pointer rounded-md border transition-colors"
          :class="[
            detailed ? 'items-start gap-2.5 p-2' : 'items-center gap-2 px-2 py-1.5',
            selected.includes(perm.value)
              ? 'border-primary/40 bg-primary/5'
              : 'border-border bg-background hover:border-border',
          ]"
        >
          <Checkbox
            :class="detailed ? 'mt-0.5' : undefined"
            :model-value="selected.includes(perm.value)"
            :disabled="isLocked(perm.value)"
            @update:model-value="setPermission(perm.value, $event)"
          />
          <div v-if="detailed" class="min-w-0">
            <p class="font-mono text-xs font-medium text-foreground">{{ perm.value }}</p>
            <p class="mt-0.5 text-xs text-muted-foreground">{{ perm.description }}</p>
          </div>
          <span v-else class="min-w-0 font-mono text-xs text-foreground">{{ perm.value }}</span>
        </label>
      </div>
    </div>
  </div>
</template>
