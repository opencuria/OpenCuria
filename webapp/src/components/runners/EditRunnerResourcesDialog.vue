<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { computed, ref, watch } from 'vue'
import type { Runner } from '@opencuria/client/types/runners'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { useRunnerStore } from '@/stores/runners'
import { getRunnerMetricsLatest } from '@/services/runners.api'
import RunnerLimitRange from './RunnerLimitRange.vue'
import RunnerTotalLimit from './RunnerTotalLimit.vue'
import { isLimitRangeValid, useLimitRange, type LimitRange } from './useLimitRange'

const props = defineProps<{
  runner: Runner
}>()

const runnerStore = useRunnerStore()
const open = ref(false)
const submitting = ref(false)
const formError = ref<string | null>(null)
const loadingMetrics = ref(false)

const RAM_STEP = 256
const DISK_STEP = 5

function vcpuLimits(runner: Runner): LimitRange {
  return {
    min: runner.qemu_min_vcpus,
    standard: runner.qemu_default_vcpus,
    max: runner.qemu_max_vcpus,
  }
}

function memoryLimits(runner: Runner): LimitRange {
  return {
    min: runner.qemu_min_memory_mb,
    standard: runner.qemu_default_memory_mb,
    max: runner.qemu_max_memory_mb,
  }
}

function diskLimits(runner: Runner): LimitRange {
  return {
    min: runner.qemu_min_disk_size_gb,
    standard: runner.qemu_default_disk_size_gb,
    max: runner.qemu_max_disk_size_gb,
  }
}

const vcpus = useLimitRange(null, vcpuLimits(props.runner))
const memoryMb = useLimitRange(RAM_STEP, memoryLimits(props.runner))
const diskSizeGb = useLimitRange(DISK_STEP, diskLimits(props.runner))
const maxActiveVcpus = ref(8)
const maxActiveMemoryMb = ref(4096)
const maxActiveDiskSizeGb = ref(50)
const unlimitedActiveVcpus = ref(false)
const unlimitedActiveMemoryMb = ref(false)
const unlimitedActiveDiskSizeGb = ref(false)
const hostVcpus = ref<number | null>(null)
const hostMemoryMb = ref<number | null>(null)
const hostDiskSizeGb = ref<number | null>(null)

function toMiB(bytes: number | null | undefined): number | null {
  if (!bytes || bytes <= 0) return null
  return Math.floor(bytes / (1024 * 1024))
}

function toGiB(bytes: number | null | undefined): number | null {
  if (!bytes || bytes <= 0) return null
  return Math.floor(bytes / (1024 * 1024 * 1024))
}

async function loadHostMetrics(): Promise<void> {
  loadingMetrics.value = true
  try {
    const metrics = await getRunnerMetricsLatest(props.runner.id)
    hostMemoryMb.value = toMiB(metrics?.ram_total_bytes)
    hostDiskSizeGb.value = toGiB(metrics?.disk_total_bytes)
    // CPU core count is not reported by current metrics; we keep a practical marker.
    hostVcpus.value = props.runner.qemu_max_vcpus
  } catch {
    hostVcpus.value = props.runner.qemu_max_vcpus
    hostMemoryMb.value = null
    hostDiskSizeGb.value = null
  } finally {
    loadingMetrics.value = false
  }
}

function resetForm(runner: Runner = props.runner): void {
  Object.assign(vcpus, vcpuLimits(runner))
  Object.assign(memoryMb, memoryLimits(runner))
  Object.assign(diskSizeGb, diskLimits(runner))
  resetTotals(runner)
  formError.value = null
}

/** Totals left open by the runner start at its per-workspace default. */
function resetTotals(runner: Runner): void {
  unlimitedActiveVcpus.value = runner.qemu_max_active_vcpus == null
  unlimitedActiveMemoryMb.value = runner.qemu_max_active_memory_mb == null
  unlimitedActiveDiskSizeGb.value = runner.qemu_max_active_disk_size_gb == null
  maxActiveVcpus.value = runner.qemu_max_active_vcpus ?? Math.max(runner.qemu_default_vcpus, 1)
  maxActiveMemoryMb.value =
    runner.qemu_max_active_memory_mb ?? Math.max(runner.qemu_default_memory_mb, RAM_STEP)
  maxActiveDiskSizeGb.value =
    runner.qemu_max_active_disk_size_gb ?? Math.max(runner.qemu_default_disk_size_gb, DISK_STEP)
}

watch(
  () => props.runner,
  (runner) => {
    if (!open.value) resetForm(runner)
  },
  { immediate: true, deep: true },
)

const activeVcpusSliderMax = computed(() =>
  Math.max(vcpus.max * 4, hostVcpus.value ? hostVcpus.value * 2 : 1, maxActiveVcpus.value),
)
const activeMemorySliderMax = computed(() =>
  Math.max(
    memoryMb.max * 4,
    hostMemoryMb.value ? hostMemoryMb.value * 2 : RAM_STEP,
    maxActiveMemoryMb.value,
  ),
)
const activeDiskSliderMax = computed(() =>
  Math.max(
    diskSizeGb.max * 4,
    hostDiskSizeGb.value ? hostDiskSizeGb.value * 2 : DISK_STEP,
    maxActiveDiskSizeGb.value,
  ),
)

const isValid = computed(
  () => isLimitRangeValid(vcpus) && isLimitRangeValid(memoryMb) && isLimitRangeValid(diskSizeGb),
)

function limits() {
  return {
    qemu_min_vcpus: vcpus.min,
    qemu_max_vcpus: vcpus.max,
    qemu_default_vcpus: vcpus.standard,
    qemu_min_memory_mb: memoryMb.min,
    qemu_max_memory_mb: memoryMb.max,
    qemu_default_memory_mb: memoryMb.standard,
    qemu_min_disk_size_gb: diskSizeGb.min,
    qemu_max_disk_size_gb: diskSizeGb.max,
    qemu_default_disk_size_gb: diskSizeGb.standard,
    qemu_max_active_vcpus: unlimitedActiveVcpus.value ? null : maxActiveVcpus.value,
    qemu_max_active_memory_mb: unlimitedActiveMemoryMb.value ? null : maxActiveMemoryMb.value,
    qemu_max_active_disk_size_gb: unlimitedActiveDiskSizeGb.value
      ? null
      : maxActiveDiskSizeGb.value,
  }
}

const limitsValid = computed(
  () =>
    isValid.value &&
    Object.values(limits()).every(
      (value) => value === null || (Number.isSafeInteger(value) && value > 0),
    ),
)

async function handleSubmit(): Promise<void> {
  if (submitting.value || !limitsValid.value) return
  submitting.value = true
  formError.value = null
  try {
    const ok = await runnerStore.updateRunner(props.runner.id, limits())
    if (ok) open.value = false
    else formError.value = 'Failed to update runner limits.'
  } catch (error: unknown) {
    formError.value = errorMessage(error, 'Failed to update runner limits.')
  } finally {
    submitting.value = false
  }
}

function setOpen(value: boolean): void {
  if (!submitting.value) open.value = value
}

watch(open, (value) => {
  if (value) {
    resetForm()
    void loadHostMetrics()
  }
})
</script>

<template>
  <Dialog :open="open" @update:open="setOpen">
    <DialogTrigger as-child>
      <Button variant="outline" size="sm">QEMU Limits</Button>
    </DialogTrigger>

    <DialogContent class="sm:max-w-3xl">
      <DialogHeader>
        <DialogTitle>QEMU Runner Limits</DialogTitle>
        <DialogDescription>
          Configure per-workspace defaults/min/max and optional resource totals for this runner.
        </DialogDescription>
      </DialogHeader>

      <DialogBody>
        <p v-if="formError" class="text-sm text-destructive" role="alert">{{ formError }}</p>
        <form
          id="runner-limits-form"
          class="grid grid-cols-1 gap-4 md:grid-cols-2"
          @submit.prevent="handleSubmit"
        >
          <!-- Per-workspace limits -->
          <section class="space-y-3 rounded-md border border-border bg-muted/50 p-3">
            <p class="text-sm font-medium text-foreground">Per-workspace limits</p>
            <RunnerLimitRange
              v-model:min="vcpus.min"
              v-model:standard="vcpus.standard"
              v-model:max="vcpus.max"
              title="vCPU"
              :step="1"
              :ceiling="128"
              :disabled="submitting"
            />
            <RunnerLimitRange
              v-model:min="memoryMb.min"
              v-model:standard="memoryMb.standard"
              v-model:max="memoryMb.max"
              title="RAM (MiB)"
              :step="RAM_STEP"
              :ceiling="262144"
              :disabled="submitting"
            />
            <RunnerLimitRange
              v-model:min="diskSizeGb.min"
              v-model:standard="diskSizeGb.standard"
              v-model:max="diskSizeGb.max"
              title="Storage (GiB)"
              :step="DISK_STEP"
              :ceiling="4096"
              :disabled="submitting"
            />
          </section>

          <!-- Resource totals -->
          <section class="space-y-3 rounded-md border border-border bg-muted/50 p-3">
            <div class="flex items-center justify-between">
              <p class="text-sm font-medium text-foreground">Resource totals</p>
              <p class="text-xs text-muted-foreground">optional cap, can exceed host marker</p>
            </div>
            <RunnerTotalLimit
              v-model:total="maxActiveVcpus"
              v-model:unlimited="unlimitedActiveVcpus"
              title="Total active vCPU"
              :step="1"
              :slider-max="activeVcpusSliderMax"
              :host="hostVcpus"
              :disabled="submitting"
            />
            <RunnerTotalLimit
              v-model:total="maxActiveMemoryMb"
              v-model:unlimited="unlimitedActiveMemoryMb"
              title="Total active RAM (MiB)"
              :step="RAM_STEP"
              :slider-max="activeMemorySliderMax"
              :host="hostMemoryMb"
              :disabled="submitting"
            />
            <RunnerTotalLimit
              v-model:total="maxActiveDiskSizeGb"
              v-model:unlimited="unlimitedActiveDiskSizeGb"
              title="Total allocated disk (GiB)"
              note="Stopped workspaces and retained disks also count."
              :step="DISK_STEP"
              :slider-max="activeDiskSliderMax"
              :host="hostDiskSizeGb"
              :disabled="submitting"
            />

            <p v-if="loadingMetrics" class="text-xs text-muted-foreground">Loading host limits…</p>
          </section>
        </form>
      </DialogBody>

      <DialogFooter>
        <Button variant="outline" type="button" :disabled="submitting" @click="setOpen(false)"
          >Cancel</Button
        >
        <Button type="submit" form="runner-limits-form" :disabled="submitting || !limitsValid">
          {{ submitting ? 'Saving…' : 'Save' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
