<script setup lang="ts">
/**
 * A plugin's logo on a light tile, served from our own API (never a third
 * party); plugins without one, or whose icon fails to load, show their initial.
 */
import { computed, ref, watch } from 'vue'
import { pluginInitial, type Plugin } from '@opencuria/chat-core/plugins'
import { getConfig } from '@/services/config'
import { cn } from '@/lib/utils'

const props = withDefaults(
  defineProps<{
    plugin: Pick<Plugin, 'name' | 'icon_url'>
    size?: 'sm' | 'md' | 'lg'
  }>(),
  { size: 'md' },
)

const failed = ref(false)
watch(
  () => props.plugin.icon_url,
  () => {
    failed.value = false
  },
)
const src = computed(() =>
  props.plugin.icon_url && !failed.value ? `${getConfig().apiBaseUrl}${props.plugin.icon_url}` : '',
)
const tile = computed(
  () =>
    ({
      sm: 'size-7 rounded-md text-xs',
      md: 'size-9 rounded-md text-sm',
      lg: 'size-11 rounded-xl text-base',
    })[props.size],
)
</script>

<template>
  <span
    :class="
      cn(
        'flex shrink-0 items-center justify-center overflow-hidden font-semibold',
        tile,
        src ? 'bg-white p-1.5 ring-1 ring-border' : 'bg-muted text-muted-foreground',
      )
    "
    data-testid="plugin-icon"
  >
    <img
      v-if="src"
      :src="src"
      alt=""
      class="size-full object-contain"
      loading="lazy"
      referrerpolicy="no-referrer"
      @error="failed = true"
    />
    <span v-else aria-hidden="true">{{ pluginInitial(plugin.name) }}</span>
  </span>
</template>
