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
    /** sm 32 px (selection rows), md 40 px (lists), lg 48 px (tiles), xl 64 px (details). */
    size?: 'sm' | 'md' | 'lg' | 'xl'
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
/** Tile edge, corner and initial size, plus the padding around a logo. */
const SIZES = {
  sm: { tile: 'size-8 rounded-md text-sm', pad: 'p-1' },
  md: { tile: 'size-10 rounded-lg text-base', pad: 'p-1.5' },
  lg: { tile: 'size-12 rounded-xl text-lg', pad: 'p-1.5' },
  xl: { tile: 'size-16 rounded-2xl text-2xl', pad: 'p-2' },
} as const
const tile = computed(() => SIZES[props.size])
</script>

<template>
  <span
    :class="
      cn(
        'flex shrink-0 items-center justify-center overflow-hidden font-semibold',
        tile.tile,
        src ? `bg-white ring-1 ring-border ${tile.pad}` : 'bg-muted text-muted-foreground',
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
