<script setup lang="ts">
/** Run metadata (model, usage) as a truncated button with tooltip and popover. */
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'

defineProps<{
  metadata: string
  streaming: boolean
}>()
</script>

<template>
  <Popover>
    <Tooltip>
      <TooltipTrigger as-child>
        <PopoverTrigger as-child>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            class="h-7 min-w-0 max-w-full shrink px-1 text-[11px] font-normal text-muted-foreground hover:text-foreground [@media(pointer:coarse)]:h-8"
            :data-testid="streaming ? 'harness-message-running-model' : 'harness-message-usage'"
            :aria-label="metadata"
          >
            <span class="truncate">{{ metadata }}</span>
          </Button>
        </PopoverTrigger>
      </TooltipTrigger>
      <TooltipContent side="top" class="max-w-xs break-words">{{ metadata }}</TooltipContent>
    </Tooltip>
    <PopoverContent
      side="top"
      align="start"
      class="w-auto max-w-xs break-words p-3 text-xs"
      @open-auto-focus.prevent
    >
      {{ metadata }}
    </PopoverContent>
  </Popover>
</template>
