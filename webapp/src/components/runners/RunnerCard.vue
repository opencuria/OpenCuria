<script setup lang="ts">
import { ref, onMounted, computed } from 'vue'
import type { Runner, RunnerSystemMetrics } from '@opencuria/client/types/runners'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Server, Wifi, WifiOff, Clock, Cpu, MemoryStick, HardDrive } from '@lucide/vue'
import { formatRelativeTime } from '@/lib/utils'
import { getRunnerMetricsLatest, getRunnerMetricsHistory } from '@/services/runners.api'
import { usePolling } from '@/composables/usePolling'
import { useAuthStore } from '@/stores/auth'
import { canManageRunner, isInstanceRunner } from '@opencuria/chat-core/runnerAccess'
import { runnerVersionLabel } from '@opencuria/chat-core/runnerUpdate'
import EditRunnerResourcesDialog from './EditRunnerResourcesDialog.vue'
import RunnerUpdateNotice from './RunnerUpdateNotice.vue'
import SparklineChart from '@/components/charts/SparklineChart.vue'
import SettingsRow from '@/components/settings/SettingsRow.vue'

const props = defineProps<{
  runner: Runner
}>()

const emit = defineEmits<{ select: [] }>()
const metrics = ref<RunnerSystemMetrics | null>(null)
const metricsHistory = ref<number[]>([])
const authStore = useAuthStore()

function formatBytes(bytes: number): string {
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(1) + ' GB'
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(0) + ' MB'
  return (bytes / 1024).toFixed(0) + ' KB'
}

const ramPercent = computed(() => {
  if (!metrics.value) return 0
  return Math.round((metrics.value.ram_used_bytes / metrics.value.ram_total_bytes) * 100)
})

const diskPercent = computed(() => {
  if (!metrics.value) return 0
  return Math.round((metrics.value.disk_used_bytes / metrics.value.disk_total_bytes) * 100)
})

const isOnline = computed(() => props.runner.status === 'online')
/** Others see the status and usage only: no settings and no storage detail. */
const manages = computed(() => canManageRunner(props.runner, authStore))
const version = computed(() => runnerVersionLabel(props.runner))

function barColor(pct: number): string {
  if (pct >= 90) return 'bg-destructive'
  if (pct >= 70) return 'bg-warning'
  return 'bg-success'
}

async function fetchMetrics() {
  try {
    const [latest, history] = await Promise.all([
      getRunnerMetricsLatest(props.runner.id),
      getRunnerMetricsHistory(props.runner.id),
    ])
    metrics.value = latest
    metricsHistory.value = history.map((m) => m.cpu_usage_percent)
  } catch {
    // No metrics yet — keep null
  }
}

const { start: startPolling } = usePolling(fetchMetrics, 60_000)

onMounted(() => {
  if (props.runner.status === 'online') startPolling()
})
</script>

<template>
  <SettingsRow :icon-class="isOnline ? 'bg-success/10 text-success' : undefined">
    <template #icon>
      <Server :size="16" />
    </template>
    <div class="min-w-0 space-y-1">
      <h3 class="text-sm font-medium text-foreground">
        <Button
          v-if="manages"
          variant="link"
          class="h-auto p-0 text-left"
          @click="emit('select')"
          >{{ runner.name || runner.id.slice(0, 8) }}</Button
        >
        <template v-else>{{ runner.name || runner.id.slice(0, 8) }}</template>
      </h3>
      <p class="text-xs text-muted-foreground">
        <span class="font-mono">{{ runner.id.slice(0, 8) }}…</span>
        <span v-if="version" data-testid="runner-version"> · {{ version }}</span>
      </p>
      <p class="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Clock :size="12" />
        <span v-if="isOnline">Connected {{ formatRelativeTime(runner.connected_at) }}</span>
        <span v-else-if="runner.disconnected_at">
          Last seen {{ formatRelativeTime(runner.disconnected_at) }}
        </span>
        <span v-else>Never connected</span>
      </p>
    </div>
    <template #badges>
      <Badge v-if="isInstanceRunner(runner)" variant="outline" title="Serves all organizations">
        Instance
      </Badge>
      <Badge variant="secondary">
        <component :is="isOnline ? Wifi : WifiOff" :size="12" />
        {{ runner.status }}
      </Badge>
    </template>
    <template #actions>
      <EditRunnerResourcesDialog v-if="manages" :runner="runner" />
    </template>
    <template v-if="metrics || runner.update" #detail>
      <RunnerUpdateNotice :runner="runner" :class="{ 'mb-3': metrics }" />
      <div v-if="metrics" class="grid grid-cols-3 gap-3">
        <div class="space-y-1">
          <div class="flex items-center justify-between gap-1 text-xs">
            <span class="inline-flex items-center gap-1 text-muted-foreground">
              <Cpu :size="12" />
              CPU
            </span>
            <span class="font-mono text-foreground"
              >{{ metrics.cpu_usage_percent.toFixed(1) }}%</span
            >
          </div>
          <div class="h-1.5 w-full overflow-hidden rounded-full bg-muted">
            <div
              :class="['h-full rounded-full transition-all', barColor(metrics.cpu_usage_percent)]"
              :style="{ width: metrics.cpu_usage_percent + '%' }"
            />
          </div>
        </div>
        <div class="space-y-1">
          <div class="flex items-center justify-between gap-1 text-xs">
            <span class="inline-flex items-center gap-1 text-muted-foreground">
              <MemoryStick :size="12" />
              RAM
            </span>
            <span class="font-mono text-foreground">{{ ramPercent }}%</span>
          </div>
          <div class="h-1.5 w-full overflow-hidden rounded-full bg-muted">
            <div
              :class="['h-full rounded-full transition-all', barColor(ramPercent)]"
              :style="{ width: ramPercent + '%' }"
            />
          </div>
          <p class="text-xs text-muted-foreground">
            {{ formatBytes(metrics.ram_used_bytes) }} / {{ formatBytes(metrics.ram_total_bytes) }}
          </p>
        </div>
        <div class="space-y-1">
          <div class="flex items-center justify-between gap-1 text-xs">
            <span class="inline-flex items-center gap-1 text-muted-foreground">
              <HardDrive :size="12" />
              Disk
            </span>
            <span class="font-mono text-foreground">{{ diskPercent }}%</span>
          </div>
          <div class="h-1.5 w-full overflow-hidden rounded-full bg-muted">
            <div
              :class="['h-full rounded-full transition-all', barColor(diskPercent)]"
              :style="{ width: diskPercent + '%' }"
            />
          </div>
          <p class="text-xs text-muted-foreground">
            {{ formatBytes(metrics.disk_used_bytes) }} / {{ formatBytes(metrics.disk_total_bytes) }}
          </p>
        </div>
      </div>
      <div
        v-if="metricsHistory.length > 1"
        class="mt-3 hidden border-t border-border pt-3 lg:block"
      >
        <div class="mb-1 flex items-end justify-between">
          <p class="text-xs font-medium text-muted-foreground">24h CPU</p>
          <span class="font-mono text-xs text-muted-foreground">
            Max: {{ Math.max(...metricsHistory).toFixed(0) }}%
          </span>
        </div>
        <div class="h-8 w-full text-primary/60">
          <SparklineChart :data="metricsHistory" :min="0" :max="100" :stroke-width="1.5" />
        </div>
      </div>
    </template>
  </SettingsRow>
</template>
