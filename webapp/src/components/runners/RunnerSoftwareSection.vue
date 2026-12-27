<!--
  RunnerSoftwareSection — the version of a runner the user manages, its update
  and whether it takes new versions by itself.
-->
<script setup lang="ts">
import { ref } from 'vue'
import type { Runner } from '@opencuria/client/types/runners'
import { runnerVersionLabel } from '@opencuria/chat-core/runnerUpdate'
import { useRunnerStore } from '@/stores/runners'
import { Switch } from '@/components/ui/switch'
import RunnerUpdateNotice from './RunnerUpdateNotice.vue'

const props = defineProps<{ runner: Runner }>()
const runnerStore = useRunnerStore()
const saving = ref(false)

async function setAutoUpdate(enabled: boolean): Promise<void> {
  saving.value = true
  await runnerStore.setRunnerAutoUpdate(props.runner.id, enabled)
  saving.value = false
}
</script>

<template>
  <section
    v-if="runner.update"
    class="space-y-3 rounded-lg border border-border bg-card px-4 py-3"
    aria-label="Runner software"
    data-testid="runner-software"
  >
    <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
      <p class="text-sm font-medium text-foreground">
        {{ runnerVersionLabel(runner) || 'Version unknown' }}
      </p>
      <div class="flex items-center gap-2">
        <label
          :for="`auto-update-${runner.id}`"
          class="cursor-pointer text-xs text-muted-foreground"
        >
          Update automatically
        </label>
        <Switch
          :id="`auto-update-${runner.id}`"
          :model-value="runner.update.auto_update"
          :disabled="saving"
          title="Follow every update of OpenCuria"
          data-testid="runner-auto-update"
          @update:model-value="(value) => setAutoUpdate(Boolean(value))"
        />
      </div>
    </div>
    <RunnerUpdateNotice :runner="runner" />
  </section>
</template>
