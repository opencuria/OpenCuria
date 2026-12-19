<script setup lang="ts">
/**
 * An agent asks the user to take the desktop over (captcha, passkey, a code,
 * a login without a stored website login) and waits until they give control
 * back. "Take over" opens the desktop and takes control once the viewer is
 * held; the agent's desktop and browser actions wait meanwhile.
 */
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue'
import { MonitorUp } from '@lucide/vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { desktopControlRequest } from '@opencuria/chat-core/desktopControl'
import { Button } from '@/components/ui/button'
import { useDesktopStore } from '@/stores/desktop'
import { useDesktopSession } from '@/composables/useDesktopSession'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'

const props = defineProps<{ part: HarnessPart }>()

const workspaceId = inject(harnessWorkspaceIdKey, ref(''))
const desktopStore = useDesktopStore()
const session = useDesktopSession(workspaceId, { observer: true })
const takingOver = ref(false)

const request = computed(() => desktopControlRequest(props.part))
const waiting = computed(() => request.value?.waiting ?? false)
const ownWorkspace = computed(() => desktopStore.workspaceId === workspaceId.value)
const inControl = computed(() => ownWorkspace.value && desktopStore.ownControl)

watch(
  waiting,
  (isWaiting) => {
    desktopStore.setControlRequest(props.part.id, isWaiting)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  desktopStore.setControlRequest(props.part.id, false)
})

// Take control as soon as the opened desktop holds this tab's viewer.
watch(
  () => takingOver.value && ownWorkspace.value && desktopStore.viewerOwned,
  async (ready) => {
    if (!ready) return
    takingOver.value = false
    await session.takeControl()
  },
)

function takeOver(): void {
  desktopStore.open()
  takingOver.value = true
}
</script>

<template>
  <div
    v-if="request"
    class="w-full rounded-xl border border-border bg-card px-3 py-2.5"
    data-testid="harness-desktop-control-card"
  >
    <div class="flex items-start gap-2">
      <MonitorUp :size="16" class="mt-0.5 shrink-0 text-muted-foreground" />
      <div class="min-w-0 flex-1 space-y-1">
        <p class="text-sm font-medium text-foreground">
          {{ waiting ? 'The agent asks you to take over the desktop' : 'You gave control back' }}
        </p>
        <p v-if="request.reason" class="text-sm text-muted-foreground">{{ request.reason }}</p>
        <p v-if="waiting && inControl" class="text-xs text-muted-foreground">
          The agent waits until you give control back.
        </p>
      </div>
      <template v-if="waiting">
        <Button
          v-if="inControl"
          size="xs"
          :disabled="session.takeControlBusy.value"
          data-testid="harness-desktop-control-release"
          @click="session.releaseControl"
          >Give back control</Button
        >
        <Button
          v-else
          size="xs"
          variant="outline"
          :disabled="takingOver || session.takeControlBusy.value"
          data-testid="harness-desktop-control-take"
          @click="takeOver"
          >Take over</Button
        >
      </template>
    </div>
  </div>
</template>
