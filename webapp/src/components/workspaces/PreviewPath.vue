<script setup lang="ts">
/**
 * PreviewPath — the path in a preview toolbar: it shows the page the preview
 * is on and opens the path typed there. Typed text stays while the preview
 * moves on; Enter opens it, Escape or leaving the field drops it.
 */
import { ref } from 'vue'
import { Input } from '@/components/ui/input'

const props = defineProps<{
  path: string
  disabled: boolean
}>()

const emit = defineEmits<{ open: [path: string] }>()

const typed = ref<string | null>(null)

function open(event: KeyboardEvent): void {
  const path = (typed.value ?? props.path).trim()
  emit('open', path.startsWith('/') ? path : `/${path}`)
  leave(event)
}

/** Leaving the field drops what was typed (`blur`). */
function leave(event: KeyboardEvent): void {
  if (event.target instanceof HTMLElement) event.target.blur()
}
</script>

<template>
  <Input
    :model-value="typed ?? path"
    class="h-6 flex-1 px-2 font-mono text-xs text-muted-foreground focus-visible:text-foreground md:text-xs"
    aria-label="Path"
    :title="path"
    :disabled="disabled"
    autocapitalize="off"
    autocomplete="off"
    autocorrect="off"
    enterkeyhint="go"
    spellcheck="false"
    data-testid="side-panel-preview-page"
    @update:model-value="typed = String($event)"
    @keydown.enter.prevent="open"
    @keydown.esc.prevent="leave"
    @blur="typed = null"
  />
</template>
