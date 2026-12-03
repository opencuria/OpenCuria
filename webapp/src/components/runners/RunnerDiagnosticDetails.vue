<script setup lang="ts">
/** A collapsed "Details" toggle that reveals a diagnostic message. */
import { ChevronDown } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'

defineProps<{ text: string }>()
</script>

<template>
  <Collapsible>
    <CollapsibleTrigger as-child
      ><Button size="sm" variant="ghost"
        ><ChevronDown :size="14" /> Details</Button
      ></CollapsibleTrigger
    >
    <CollapsibleContent
      ><p class="break-words text-xs text-muted-foreground">
        {{ text }}
      </p></CollapsibleContent
    >
  </Collapsible>
</template>
