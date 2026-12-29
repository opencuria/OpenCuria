<!--
  InstancePanel — the version of this installation for its administrators: a
  newer one with the command that installs it, and whether to look for one.
-->
<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { CircleArrowUp, ExternalLink } from '@lucide/vue'
import type { InstanceUpdate } from '@opencuria/client/types/instance'
import { DEVELOPMENT_VERSION } from '@opencuria/chat-core/runnerUpdate'
import { changeInstanceUpdate, getInstanceUpdate } from '@/services/instance.api'
import { onReconnect } from '@/services/socket'
import { usePolling } from '@/composables/usePolling'
import { formatRelativeTime } from '@/lib/utils'
import { Switch } from '@/components/ui/switch'
import CopyButton from '@/components/common/CopyButton.vue'
import SettingsLoadState from './SettingsLoadState.vue'
import SettingsSection from './SettingsSection.vue'

const update = ref<InstanceUpdate | null>(null)
const error = ref<string | null>(null)
const saving = ref(false)
const saveError = ref('')

const isDevelopment = computed(() => update.value?.version === DEVELOPMENT_VERSION)
const finishingRuns = computed(() => update.value?.finishing_runs ?? 0)

/** Counts saved settings: an answer from before or during one is out of date. */
let changes = 0

async function load(): Promise<void> {
  const seen = changes
  try {
    const loaded = await getInstanceUpdate()
    if (seen === changes) update.value = loaded
    error.value = null
  } catch (cause: unknown) {
    error.value = errorMessage(cause, 'Please try again.')
  }
}

async function setCheckEnabled(enabled: boolean): Promise<void> {
  saving.value = true
  saveError.value = ''
  changes += 1
  try {
    update.value = await changeInstanceUpdate({ check_enabled: enabled })
  } catch (cause: unknown) {
    saveError.value = errorMessage(cause, 'Setting not saved.')
  } finally {
    changes += 1
    saving.value = false
  }
}

// The number falls while somebody watches an update; otherwise nothing changes here.
const { start, stop } = usePolling(load, 10000)
watch(
  () => finishingRuns.value > 0,
  (finishing) => {
    if (finishing) start()
    else stop()
  },
)

let offReconnect: (() => void) | undefined
onMounted(() => {
  void load()
  // The server was away: perhaps for an update.
  offReconnect = onReconnect(() => void load())
})
onUnmounted(() => offReconnect?.())
</script>

<template>
  <SettingsSection title="Version" data-testid="instance-version">
    <SettingsLoadState :loading="!update && !error" :error="update ? null : error">
      <div
        v-if="update"
        class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
      >
        <div class="space-y-3 px-4 py-4">
          <div class="space-y-1">
            <p class="text-sm font-medium text-foreground">
              {{ isDevelopment ? 'Development version' : `OpenCuria ${update.version}` }}
            </p>
            <p
              v-if="!update.available && !isDevelopment && update.check_enabled"
              class="text-sm text-muted-foreground"
            >
              No newer version found<template v-if="update.checked_at">
                · checked {{ formatRelativeTime(update.checked_at) }}</template
              >
            </p>
            <p
              v-if="finishingRuns > 0"
              class="text-sm text-muted-foreground"
              data-testid="instance-finishing-runs"
            >
              {{ finishingRuns }}
              {{ finishingRuns === 1 ? 'run is still finishing' : 'runs are still finishing' }} on
              the previous version.
            </p>
          </div>
          <div v-if="update.available" class="space-y-2" data-testid="instance-update">
            <p class="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-foreground">
              <span class="inline-flex items-center gap-1.5">
                <CircleArrowUp :size="14" class="text-primary" aria-hidden="true" />
                Version {{ update.available }} is available
              </span>
              <a
                v-if="update.changes_url"
                :href="update.changes_url"
                target="_blank"
                rel="noopener noreferrer"
                class="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                >What's new <ExternalLink :size="11" aria-hidden="true"
              /></a>
            </p>
            <template v-if="update.command">
              <p class="text-sm text-muted-foreground">Run on the server to update:</p>
              <div class="flex items-center gap-2">
                <code
                  class="min-w-0 flex-1 rounded-md border border-border bg-muted/40 px-2.5 py-1.5 font-mono text-xs break-all select-all"
                  >{{ update.command }}</code
                >
                <CopyButton :text="update.command" label="update command" variant="outline" />
              </div>
            </template>
          </div>
        </div>
        <div v-if="!isDevelopment" class="flex items-center justify-between gap-4 px-4 py-4">
          <label for="instance-update-check" class="min-w-0 flex-1 cursor-pointer space-y-1">
            <div class="text-sm font-medium text-foreground">Check for new versions</div>
            <p class="text-sm text-muted-foreground">
              Asks GitHub once a day. GitHub sees the address of this server.
            </p>
          </label>
          <Switch
            id="instance-update-check"
            :model-value="update.check_enabled"
            :disabled="saving"
            data-testid="instance-update-check"
            @update:model-value="(value) => setCheckEnabled(Boolean(value))"
          />
        </div>
      </div>
      <p v-if="saveError" class="text-xs text-destructive" role="alert">{{ saveError }}</p>
    </SettingsLoadState>
  </SettingsSection>
</template>
