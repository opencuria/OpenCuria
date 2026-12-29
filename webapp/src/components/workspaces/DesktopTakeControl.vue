<script setup lang="ts">
/**
 * Toolbar action while an agent drives the desktop or asks for help. Taking
 * control never stops the agent: its desktop and browser actions wait until
 * the user gives control back (or closes the viewer).
 */
import { useDesktopStore } from '@/stores/desktop'
import { Button } from '@/components/ui/button'
import { Hand, MousePointerClick } from '@lucide/vue'

defineProps<{ busy: boolean }>()
const emit = defineEmits<{ takeControl: []; releaseControl: [] }>()
const desktopStore = useDesktopStore()
</script>

<template>
  <Button
    v-if="desktopStore.isConnected && desktopStore.ownControl"
    variant="default"
    size="xs"
    :disabled="busy"
    title="Agents wait while you control the desktop."
    data-testid="desktop-release-control"
    @click="emit('releaseControl')"
  >
    <Hand />
    Give back control
  </Button>
  <Button
    v-else-if="
      desktopStore.isConnected && (desktopStore.computerUseActive || desktopStore.controlRequested)
    "
    variant="outline"
    size="xs"
    :disabled="busy"
    title="Agents pause their desktop and browser actions until you give control back."
    data-testid="desktop-take-control"
    @click="emit('takeControl')"
  >
    <MousePointerClick />
    Take control
  </Button>
</template>
