<script setup lang="ts">
/** Engine and Build/Plan picker of the chat composer. */
import { computed } from 'vue'
import { Check, ChevronDown, Hammer, ListTodo } from '@lucide/vue'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import { harnessEngineLabel, type HarnessEngine } from '@opencuria/chat-core/harnessModels'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

const props = defineProps<{
  engines: HarnessEngine[]
  harnessId: HarnessId
  mode: HarnessSessionMode
  engineLocked?: boolean
  disabled?: boolean
  engineUnavailable: (id: HarnessId) => boolean
}>()

const emit = defineEmits<{
  select: [harnessId: HarnessId, mode: HarnessSessionMode]
  'open-settings': []
}>()

const modeIcon = computed(() => (props.mode === 'plan' ? ListTodo : Hammer))
const label = computed(
  () =>
    `${harnessEngineLabel(props.harnessId, props.engines)} ${props.mode === 'plan' ? 'Plan' : 'Build'}`,
)

function engineModes(engine: HarnessEngine): HarnessSessionMode[] {
  return engine.modes.filter(
    (mode): mode is HarnessSessionMode => mode === 'build' || mode === 'plan',
  )
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        class="h-8 min-w-0 max-w-full shrink gap-1.5 rounded-full px-2.5 text-xs font-medium"
        data-testid="composer-mode-trigger"
        :disabled="disabled"
      >
        <component :is="modeIcon" :size="14" class="shrink-0" />
        <span class="min-w-0 truncate">{{ label }}</span>
        <ChevronDown :size="12" class="shrink-0 opacity-70" />
      </Button>
    </DropdownMenuTrigger>
    <DropdownMenuContent side="top" align="start" class="min-w-48">
      <template v-for="(engine, index) in engines" :key="engine.id">
        <DropdownMenuSeparator v-if="index" />
        <DropdownMenuLabel class="px-2 pb-1 pt-2">{{ engine.name }} Build/Plan</DropdownMenuLabel>
        <DropdownMenuItem
          v-for="engineMode in engineModes(engine)"
          :key="engineMode"
          class="text-xs"
          :data-testid="`composer-mode-${engine.id}-${engineMode}`"
          :disabled="
            (engineLocked && harnessId !== engine.id) ||
            (harnessId !== engine.id && engineUnavailable(engine.id))
          "
          :title="
            engineUnavailable(engine.id)
              ? `Connect ${engine.name} in Provider settings first.`
              : undefined
          "
          @click="emit('select', engine.id, engineMode)"
        >
          <component :is="engineMode === 'plan' ? ListTodo : Hammer" :size="14" />
          {{ engine.name }} {{ engineMode === 'plan' ? 'Plan' : 'Build' }}
          <Check v-if="harnessId === engine.id && mode === engineMode" class="ml-auto size-3.5" />
        </DropdownMenuItem>
        <button
          v-if="engineUnavailable(engine.id)"
          type="button"
          class="w-full px-3 py-2 text-left text-xs text-muted-foreground hover:text-foreground"
          :data-testid="`${engine.id}-provider-settings`"
          @click.stop="emit('open-settings')"
        >
          Connect {{ engine.name }} in Provider settings
        </button>
      </template>
    </DropdownMenuContent>
  </DropdownMenu>
</template>
