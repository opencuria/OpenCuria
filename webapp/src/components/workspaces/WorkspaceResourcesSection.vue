<script setup lang="ts">
/** CPU, memory, storage and desktop size of a workspace, within the runner's limits. */
import { computed, ref } from 'vue'
import { Input } from '@/components/ui/input'
import { elementRef } from '@/components/elementRef'
import {
  DESKTOP_SIZE_LIMITS,
  areQemuResourcesValid,
  isDesktopSizeValid,
  type QemuResourceLimits,
} from '@opencuria/chat-core/workspaceCreation'

const props = defineProps<{
  limits: QemuResourceLimits
  disabled: boolean
}>()

const vcpus = defineModel<number>('vcpus', { required: true })
const memoryMb = defineModel<number>('memoryMb', { required: true })
const diskSizeGb = defineModel<number>('diskSizeGb', { required: true })
const desktopWidth = defineModel<number>('desktopWidth', { required: true })
const desktopHeight = defineModel<number>('desktopHeight', { required: true })

/** Memory is stored in MiB and edited in GiB. */
const memoryGb = computed({
  get: () => Math.round((memoryMb.value / 1024) * 100) / 100,
  set: (value: number) => {
    memoryMb.value = Math.round(value * 1024)
  },
})
const qemuValid = computed(() =>
  areQemuResourcesValid(
    { vcpus: vcpus.value, memoryMb: memoryMb.value, diskSizeGb: diskSizeGb.value },
    props.limits,
  ),
)
const desktopValid = computed(() => isDesktopSizeValid(desktopWidth.value, desktopHeight.value))
const limitsHint = computed(() => {
  const limits = props.limits
  return `Allowed: ${String(limits.minVcpus)}–${String(limits.maxVcpus)} vCPUs, ${String(limits.minMemoryMb / 1024)}–${String(
    limits.maxMemoryMb / 1024,
  )} GiB memory, ${String(limits.minDiskSizeGb)}–${String(limits.maxDiskSizeGb)} GiB storage.`
})

const diskInput = ref<HTMLInputElement | null>(null)
const setDiskInput = elementRef(diskInput, HTMLInputElement)

defineExpose({ diskInput: () => diskInput.value })
</script>

<template>
  <section class="space-y-2" aria-labelledby="edit-workspace-resources">
    <h3 id="edit-workspace-resources" class="text-sm font-medium">Resources</h3>
    <div class="divide-y divide-border rounded-xl border border-border">
      <div class="grid grid-cols-[4.5rem_1fr_6.5rem] items-center gap-3 px-3.5 py-2.5">
        <label for="edit-workspace-vcpus" class="text-sm">CPU</label>
        <input
          v-model.number="vcpus"
          :disabled="disabled"
          type="range"
          class="w-full accent-primary"
          :min="limits.minVcpus"
          :max="limits.maxVcpus"
          step="1"
          aria-label="CPU"
        />
        <div class="relative">
          <Input
            id="edit-workspace-vcpus"
            v-model.number="vcpus"
            :disabled="disabled"
            type="number"
            class="h-8 pr-12 no-spinner text-right tabular-nums"
            :min="limits.minVcpus"
            :max="limits.maxVcpus"
            step="1"
            :aria-invalid="!qemuValid || undefined"
          />
          <span
            class="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-xs text-muted-foreground"
            >vCPU</span
          >
        </div>
      </div>
      <div class="grid grid-cols-[4.5rem_1fr_6.5rem] items-center gap-3 px-3.5 py-2.5">
        <label for="edit-workspace-memory" class="text-sm">Memory</label>
        <input
          v-model.number="memoryMb"
          :disabled="disabled"
          type="range"
          class="w-full accent-primary"
          :min="limits.minMemoryMb"
          :max="limits.maxMemoryMb"
          step="256"
          aria-label="Memory"
        />
        <div class="relative">
          <Input
            id="edit-workspace-memory"
            v-model.number="memoryGb"
            :disabled="disabled"
            type="number"
            class="h-8 pr-11 no-spinner text-right tabular-nums"
            :min="limits.minMemoryMb / 1024"
            :max="limits.maxMemoryMb / 1024"
            step="0.25"
            :aria-invalid="!qemuValid || undefined"
          />
          <span
            class="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-xs text-muted-foreground"
            >GiB</span
          >
        </div>
      </div>
      <div class="grid grid-cols-[4.5rem_1fr_6.5rem] items-center gap-3 px-3.5 py-2.5">
        <label for="edit-workspace-disk" class="text-sm">Storage</label>
        <input
          v-model.number="diskSizeGb"
          :disabled="disabled"
          type="range"
          class="w-full accent-primary"
          :min="limits.minDiskSizeGb"
          :max="limits.maxDiskSizeGb"
          step="1"
          aria-label="Storage"
        />
        <div class="relative">
          <Input
            id="edit-workspace-disk"
            :ref="setDiskInput"
            v-model.number="diskSizeGb"
            :disabled="disabled"
            type="number"
            class="h-8 pr-11 no-spinner text-right tabular-nums"
            :min="limits.minDiskSizeGb"
            :max="limits.maxDiskSizeGb"
            step="1"
            :aria-invalid="!qemuValid || undefined"
          />
          <span
            class="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-xs text-muted-foreground"
            >GiB</span
          >
        </div>
      </div>
      <div class="grid grid-cols-[4.5rem_minmax(0,1fr)] items-center gap-3 px-3.5 py-2.5">
        <span id="edit-workspace-desktop" class="text-sm">Desktop</span>
        <div
          class="flex items-center justify-end gap-2"
          role="group"
          aria-labelledby="edit-workspace-desktop"
        >
          <Input
            v-model.number="desktopWidth"
            :disabled="disabled"
            type="number"
            class="no-spinner h-8 min-w-0 flex-1 text-right tabular-nums sm:w-24 sm:flex-none"
            :min="DESKTOP_SIZE_LIMITS.minWidth"
            :max="DESKTOP_SIZE_LIMITS.maxWidth"
            step="2"
            aria-label="Desktop width"
            :aria-invalid="!desktopValid || undefined"
          />
          <span class="text-xs text-muted-foreground" aria-hidden="true">×</span>
          <Input
            v-model.number="desktopHeight"
            :disabled="disabled"
            type="number"
            class="no-spinner h-8 min-w-0 flex-1 text-right tabular-nums sm:w-24 sm:flex-none"
            :min="DESKTOP_SIZE_LIMITS.minHeight"
            :max="DESKTOP_SIZE_LIMITS.maxHeight"
            step="2"
            aria-label="Desktop height"
            :aria-invalid="!desktopValid || undefined"
          />
          <span class="text-xs text-muted-foreground">px</span>
        </div>
      </div>
    </div>
    <p v-if="!qemuValid" class="text-xs text-destructive" role="alert">
      {{ limitsHint }}
    </p>
    <p v-if="!desktopValid" class="text-xs text-destructive" role="alert">
      Desktop size: even values, {{ DESKTOP_SIZE_LIMITS.minWidth }}–{{
        DESKTOP_SIZE_LIMITS.maxWidth
      }}
      × {{ DESKTOP_SIZE_LIMITS.minHeight }}–{{ DESKTOP_SIZE_LIMITS.maxHeight }}.
    </p>
    <p class="text-xs text-muted-foreground">
      Changing CPU, memory or storage restarts a running workspace. The desktop size applies the
      next time the desktop starts.
    </p>
  </section>
</template>

<style scoped>
/* The unit sits where the browser's stepper would; sliders and arrow keys step instead. */
.no-spinner {
  appearance: textfield;
}
.no-spinner::-webkit-inner-spin-button,
.no-spinner::-webkit-outer-spin-button {
  appearance: none;
  margin: 0;
}
</style>
