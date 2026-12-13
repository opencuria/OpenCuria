<script setup lang="ts">
/** Advanced settings of a new workspace: runner and QEMU resources. */
import type { QemuResourceLimits } from '@opencuria/chat-core/workspaceCreation'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import QemuResourceSlider from './QemuResourceSlider.vue'

defineProps<{
  /** Captured image clones keep runner and resources from the image. */
  captured: boolean
  runnerOptions: { value: string; label: string }[]
  /** An image is selected, so only runners that have it qualify. */
  fromImage: boolean
  limits: QemuResourceLimits
}>()

const runnerId = defineModel<string>('runnerId', { required: true })
const vcpus = defineModel<number>('vcpus', { required: true })
const memoryMb = defineModel<number>('memoryMb', { required: true })
const diskSizeGb = defineModel<number>('diskSizeGb', { required: true })
</script>

<template>
  <div
    v-if="captured"
    class="rounded-md border border-border bg-muted/50 p-3 text-sm text-muted-foreground"
  >
    Captured image clones keep runner and resources from the image. Advanced options are disabled.
  </div>

  <div v-else class="space-y-4">
    <div class="rounded-md border border-border bg-muted/50 p-3">
      <label class="text-sm font-medium text-foreground mb-1.5 block">Runner</label>
      <Select v-model="runnerId" :disabled="runnerOptions.length <= 1">
        <SelectTrigger>
          <SelectValue placeholder="Select runner" />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="opt in runnerOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </SelectItem>
        </SelectContent>
      </Select>
      <p class="text-xs text-muted-foreground mt-1">
        {{
          fromImage
            ? 'Only online runners with the selected image are available.'
            : 'Only online runners are available.'
        }}
      </p>
    </div>

    <div class="space-y-3 rounded-md border border-border bg-muted/50 p-3">
      <p class="text-sm font-medium text-foreground">QEMU resources</p>
      <QemuResourceSlider
        v-model="vcpus"
        label="vCPU"
        :min="limits.minVcpus"
        :max="limits.maxVcpus"
        :step="1"
      />
      <QemuResourceSlider
        v-model="memoryMb"
        label="RAM (MiB)"
        :min="limits.minMemoryMb"
        :max="limits.maxMemoryMb"
        :step="256"
      />
      <QemuResourceSlider
        v-model="diskSizeGb"
        label="Storage (GiB)"
        :min="limits.minDiskSizeGb"
        :max="limits.maxDiskSizeGb"
        :step="1"
      />
    </div>
  </div>
</template>
