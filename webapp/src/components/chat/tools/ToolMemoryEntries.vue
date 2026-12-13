<script setup lang="ts">
/** A titled list of memory entries: path, optional line range and note. */
import type { MemoryEntry } from './toolOutput'

defineProps<{
  title: string
  entries: MemoryEntry[]
}>()

function lineRange(entry: MemoryEntry): string {
  const { lineStart, lineEnd } = entry
  if (lineStart === undefined || lineEnd === undefined) {
    const line = lineStart ?? lineEnd
    return line === undefined ? '' : `L${String(line)}`
  }
  return lineStart === lineEnd
    ? `L${String(lineStart)}`
    : `L${String(lineStart)}–L${String(lineEnd)}`
}
</script>

<template>
  <div class="space-y-1">
    <p class="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
      {{ title }}
    </p>
    <ul class="space-y-1">
      <li
        v-for="(entry, index) in entries"
        :key="`${entry.path}-${index}`"
        class="min-w-0 text-[11px]"
      >
        <code class="break-all font-mono text-foreground/90">{{ entry.path }}</code>
        <span v-if="lineRange(entry)" class="ml-1 font-mono text-muted-foreground">
          {{ lineRange(entry) }}
        </span>
        <p v-if="entry.note" class="break-words text-muted-foreground">{{ entry.note }}</p>
      </li>
    </ul>
  </div>
</template>
