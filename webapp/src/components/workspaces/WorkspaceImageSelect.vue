<script setup lang="ts">
/** The required image a new workspace starts from. */
import {
  Select,
  SelectContent,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import type { ImageSelectEntry } from './workspaceImageEntries'

defineProps<{
  entries: ImageSelectEntry[]
  /** The check finished and no image can be selected. */
  missing: boolean
}>()

const value = defineModel<string>({ required: true })
</script>

<template>
  <div>
    <label class="text-sm font-medium text-foreground mb-1.5 block">
      Select image
      <span class="text-muted-foreground font-normal">(required)</span>
    </label>
    <Select v-model="value">
      <SelectTrigger data-testid="create-image-select">
        <SelectValue placeholder="Select image" />
      </SelectTrigger>
      <SelectContent>
        <template v-for="entry in entries" :key="entry.value">
          <SelectLabel v-if="entry.type === 'group'">{{ entry.label }}</SelectLabel>
          <SelectItem v-else :value="entry.value">
            {{ entry.label }}
            <span v-if="entry.osBadge" class="text-xs text-muted-foreground">{{
              entry.osBadge
            }}</span>
          </SelectItem>
        </template>
      </SelectContent>
    </Select>
    <p v-if="missing" class="text-xs text-destructive mt-1">
      No active organization or captured images are available.
    </p>
  </div>
</template>
