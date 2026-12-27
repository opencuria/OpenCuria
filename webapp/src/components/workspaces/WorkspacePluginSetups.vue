<script setup lang="ts">
/**
 * WorkspacePluginSetups — the software enabled plugins install into this
 * workspace: whether each setup is waiting, running, ready or failed (with
 * the tail of its output), and "Set up again". Only the workspace owner sees
 * it. While a setup runs the list refreshes itself.
 */
import { errorMessage } from '@opencuria/client/failures'
import { computed, onMounted, ref } from 'vue'
import { ChevronRight, RotateCw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import PluginIcon from '@/components/settings/PluginIcon.vue'
import { usePolling } from '@/composables/usePolling'
import { rerunWorkspaceSetup, workspaceSetups } from '@/services/plugins.api'
import type { WorkspacePluginSetup } from '@opencuria/chat-core/plugins'

const props = defineProps<{ workspaceId: string }>()

const setups = ref<WorkspacePluginSetup[]>([])
const rerunning = ref<string | null>(null)
const error = ref('')

const busy = computed(() =>
  setups.value.some((setup) => setup.status === 'pending' || setup.status === 'running'),
)

const LABELS: Record<WorkspacePluginSetup['status'], string> = {
  pending: 'Waiting to set up',
  running: 'Setting up…',
  ready: 'Ready',
  failed: 'Setup failed',
}

function statusClass(status: WorkspacePluginSetup['status']): string {
  if (status === 'failed') return 'text-destructive'
  if (status === 'ready') return 'text-green-600 dark:text-green-500'
  return 'text-amber-600 dark:text-amber-400'
}

async function load(): Promise<void> {
  try {
    setups.value = await workspaceSetups(props.workspaceId)
    error.value = ''
  } catch {
    setups.value = []
  }
}

const { start } = usePolling(
  load,
  computed(() => (busy.value ? 3_000 : 30_000)),
)
onMounted(start)

async function rerun(pluginId: string): Promise<void> {
  rerunning.value = pluginId
  error.value = ''
  try {
    setups.value = await rerunWorkspaceSetup(props.workspaceId, pluginId)
  } catch (cause: unknown) {
    error.value = errorMessage(cause, 'The setup could not start.')
  } finally {
    rerunning.value = null
  }
}
</script>

<template>
  <section v-if="setups.length" class="flex flex-col gap-1.5" data-testid="workspace-plugin-setups">
    <span class="font-medium text-foreground">Plugin setup</span>
    <Collapsible
      v-for="setup in setups"
      :key="setup.plugin_id"
      class="rounded-md border border-border"
      :data-testid="`workspace-plugin-setup-${setup.plugin_id}`"
    >
      <div class="flex items-center gap-2 px-2 py-1.5">
        <PluginIcon
          :plugin="{ name: setup.plugin_name, icon_url: setup.icon_url ?? null }"
          size="sm"
        />
        <span class="min-w-0 flex-1">
          <span class="block truncate text-foreground">{{ setup.plugin_name }}</span>
          <span class="flex items-center gap-1" :class="statusClass(setup.status)">
            <LoadingSpinner v-if="setup.status === 'running'" :size="10" />
            {{ LABELS[setup.status] }}
          </span>
        </span>
        <CollapsibleTrigger
          v-if="setup.log"
          as-child
          :data-testid="`workspace-plugin-setup-log-${setup.plugin_id}`"
        >
          <Button
            size="icon"
            variant="ghost"
            class="size-6 [&[data-state=open]_svg]:rotate-90 [&_svg]:transition-transform"
            aria-label="Show the output"
            ><ChevronRight
          /></Button>
        </CollapsibleTrigger>
        <Button
          size="icon"
          variant="ghost"
          class="size-6"
          :disabled="setup.status === 'running' || rerunning !== null"
          :aria-label="`Set up ${setup.plugin_name} again`"
          :title="'Set up again'"
          :data-testid="`workspace-plugin-setup-rerun-${setup.plugin_id}`"
          @click="rerun(setup.plugin_id)"
          ><RotateCw
        /></Button>
      </div>
      <CollapsibleContent>
        <pre
          class="mx-2 mb-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded bg-muted/50 px-2 py-1.5 font-mono text-[11px] leading-relaxed"
          >{{ setup.log }}</pre
        >
      </CollapsibleContent>
    </Collapsible>
    <p v-if="error" class="text-destructive" role="alert">{{ error }}</p>
  </section>
</template>
