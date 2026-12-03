<script setup lang="ts">
/** Paste MCP servers as an mcpServers JSON, a server URL or a command line. */
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'

defineProps<{ error: string | null }>()

const text = defineModel<string>({ required: true })
const emit = defineEmits<{ apply: []; cancel: [] }>()
</script>

<template>
  <div
    class="space-y-2 rounded-lg border border-dashed border-border bg-muted/30 p-3"
    data-testid="plugin-import-panel"
  >
    <Label for="plugin-import">Paste a configuration</Label>
    <Textarea
      id="plugin-import"
      v-model="text"
      :rows="5"
      class="font-mono text-xs"
      spellcheck="false"
      data-testid="plugin-import-text"
    />
    <p class="text-xs text-muted-foreground">
      The <code>mcpServers</code> JSON from Claude, Cursor or VS Code, a server URL, or a command
      line.
    </p>
    <p v-if="error" class="text-xs text-destructive" role="alert">
      {{ error }}
    </p>
    <div class="flex justify-end gap-2">
      <Button size="sm" variant="ghost" type="button" @click="emit('cancel')">Cancel</Button>
      <Button
        size="sm"
        type="button"
        data-testid="plugin-import-apply"
        :disabled="!text.trim()"
        @click="emit('apply')"
        >Add servers</Button
      >
    </div>
  </div>
</template>
