<script setup lang="ts">
/** Green when the desktop is connected, pulsing amber while it connects. */
import { useDesktopStore } from '@/stores/desktop'

const desktopStore = useDesktopStore()
</script>

<template>
  <span
    v-if="desktopStore.isConnected"
    class="inline-block h-1.5 w-1.5 rounded-full bg-success"
    title="Connected"
  />
  <span
    v-else-if="desktopStore.isConnecting"
    class="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-warning"
    title="Connecting…"
  />
</template>
