<script setup lang="ts">
/**
 * SidePanelPreview — the web app of a persistent process, live next to the chat.
 *
 * The iframe shows the preview on its own origin; the single-use entry URL
 * logs it in, its cookie then keeps it logged in. The preview's bridge script
 * reports the page it shows, takes part in voice recordings and outlines the
 * elements the agent shows (`preview_show`). The path in the toolbar can be
 * edited to open another page. "Open in new tab" opens the web app's entry
 * route, which logs the new tab into the same page. Pages of other workspace
 * ports open in the preview's port views (origins of their own); the panel
 * follows the iframe there. "Logins" lists the test logins of the app on the
 * page's port and fills one through the bridge.
 */
import { errorMessage } from '@opencuria/client/failures'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { AppWindow, ExternalLink, RefreshCw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import ProgressHint from '@/components/common/ProgressHint.vue'
import { useInterruptionNotice } from '@/composables/useInterruptionNotice'
import { useNotificationStore } from '@/stores/notifications'
import { previewEntryPath, previewViewLabel, usePreviewsStore } from '@/stores/previews'
import { useProcessesStore } from '@/stores/processes'
import { isConnected, onEvent, onReconnect } from '@/services/socket'
import { registerPointingPreview } from '@/services/voicePointing'
import { previewTestLogins } from '@/services/logins.api'
import { isRecord } from '@opencuria/chat-core/records'
import {
  previewFilledFields,
  previewFillMessage,
  previewFillNotice,
} from '@opencuria/chat-core/testLogins'
import type { TestLogin, TestLoginFile } from '@opencuria/client/logins'
import LoginMenu from './LoginMenu.vue'
import PreviewPath from './PreviewPath.vue'

const props = defineProps<{
  workspaceId: string
}>()

const previews = usePreviewsStore()
const processesStore = useProcessesStore()
const notifications = useNotificationStore()

const iframe = ref<HTMLIFrameElement | null>(null)
/** The path the preview shows: the one it loads, then what its bridge reports. */
const page = ref('/')
/** The port view the iframe shows (its origin and label); null: the preview's pages. */
const view = ref<{ origin: string; label: string } | null>(null)
const ready = ref(false)
/** The workspace port of the page (the preview stands for localhost:<port>). */
const port = ref(0)
const logins = ref<TestLoginFile[]>([])
const loginsLoading = ref(false)
const loginsError = ref('')

const apps = computed(() =>
  processesStore
    .processesFor(props.workspaceId)
    .filter((process) => process.kind === 'persistent' && process.name),
)
const current = computed(() => {
  const chosen = previews.selected[props.workspaceId]
  if (chosen && apps.value.some((process) => process.name === chosen)) return chosen
  return (apps.value.find((process) => process.preview_url) ?? apps.value[0])?.name ?? ''
})
const frame = computed(() =>
  current.value ? previews.frameFor(props.workspaceId, current.value) : null,
)
const origin = computed(() => (frame.value ? new URL(frame.value.preview.url).origin : ''))
/** Where the iframe's bridge is: the preview or the port view it went to. */
const viewOrigin = computed(() => view.value?.origin ?? origin.value)
/** The port of a port view as the panel shows it before the path; else empty. */
const viewPort = computed(() => (view.value ? `:${view.value.label.split('-').pop() ?? ''}` : ''))
const loading = computed(() =>
  current.value ? previews.isLoading(props.workspaceId, current.value) : false,
)
const error = computed(() =>
  current.value ? previews.errorFor(props.workspaceId, current.value) : '',
)

watch(
  current,
  (process) => {
    ready.value = false
    page.value = previews.frameFor(props.workspaceId, process)?.page ?? '/'
    view.value = null
    port.value = 0
    if (process && !previews.frameFor(props.workspaceId, process))
      void previews.load(props.workspaceId, process)
  },
  { immediate: true },
)

function choose(value: unknown): void {
  if (typeof value === 'string' && value) previews.select(props.workspaceId, value)
}

function post(message: Record<string, unknown>): void {
  try {
    iframe.value?.contentWindow?.postMessage(message, viewOrigin.value)
  } catch {
    /* The preview is navigating; it reports its next page. */
  }
}

/** Hand the agent's pending element to the bridge once the page is ready. */
function flushShow(): void {
  if (!ready.value || !current.value) return
  const request = previews.takeShow(props.workspaceId, current.value)
  if (request) post({ type: 'opencuria:preview-show', ...request })
}

watch(() => previews.pendingShow[props.workspaceId], flushShow)

/** The label of a message's origin when it is the preview or one of its port views. */
function labelOf(messageOrigin: string): string | null {
  return frame.value ? previewViewLabel(frame.value.preview, messageOrigin) : null
}

/** The page a bridge reports: the panel follows it (and the view it is on). */
function showPage(url: string, messageOrigin: string, label: string, pagePort: unknown): void {
  page.value = url
  port.value = typeof pagePort === 'number' && pagePort > 0 ? pagePort : 0
  view.value = messageOrigin === origin.value ? null : { origin: messageOrigin, label }
  ready.value = true
  interruption.setAway(false)
  flushShow()
}

function onMessage(event: MessageEvent): void {
  const data: unknown = event.data
  const preview = iframe.value?.contentWindow
  if (!preview || event.source !== preview) return
  const label = labelOf(event.origin)
  if (!label || !isRecord(data)) return
  if (data['type'] === 'opencuria:preview-page' && typeof data['url'] === 'string') {
    showPage(data['url'], event.origin, label, data['port'])
  } else if (data['type'] === 'opencuria:preview-shown' && data['found'] === false) {
    notifications.info('Not on this page', 'The element the agent shows was not found.')
  } else {
    reportFill(previewFilledFields(data))
  }
}

/** Tell the user what the bridge filled (null: not the bridge's fill answer). */
function reportFill(filled: string[] | null): void {
  if (filled === null) return
  const notice = previewFillNotice(filled)
  if (notice.ok) notifications.success(notice.title, notice.detail)
  else notifications.info(notice.title, notice.detail)
}

/** The local origin the page stands for, or null before its bridge reported. */
const localOrigin = computed(() => (port.value ? `http://localhost:${String(port.value)}` : null))

async function loadLogins(): Promise<void> {
  const label = view.value?.label ?? frame.value?.preview.key
  logins.value = []
  loginsError.value = ''
  if (!label || !port.value) return
  loginsLoading.value = true
  try {
    logins.value = (await previewTestLogins(label, port.value)).files
  } catch (e: unknown) {
    loginsError.value = errorMessage(e, 'Could not load the logins.')
  } finally {
    loginsLoading.value = false
  }
}

function fillLogin(login: TestLogin): void {
  post(previewFillMessage(login))
}

function reload(): void {
  ready.value = false
  previews.reload(props.workspaceId, current.value, page.value, viewOrigin.value)
}

/** Open `path` where the preview is now (it may be on a port view). */
function openPath(path: string): void {
  page.value = path
  reload()
}

function openInTab(): void {
  const label = view.value?.label ?? frame.value?.preview.key
  if (label) window.open(previewEntryPath(label, page.value), '_blank', 'noopener')
}

/** The server is away, or the page did not show yet that it is still there. */
const interruption = useInterruptionNotice()
watch(
  isConnected,
  (connected) => {
    // A page on screen is asked first, see `recover`.
    if (!connected || !frame.value) interruption.setAway(!connected)
  },
  { immediate: true },
)

/** A page answers a ping at once; without an answer it did not load. */
const PING_TIMEOUT_MS = 3_000
let pingTimer: ReturnType<typeof setTimeout> | undefined

/**
 * The server or the runner is back. A page on screen stays as it is; what
 * failed to load without them loads now.
 */
function recover(): void {
  if (error.value) {
    interruption.setAway(false)
    void previews.load(props.workspaceId, current.value)
    return
  }
  if (!frame.value) return
  const asked = frame.value.revision
  ready.value = false
  post({ type: 'opencuria:preview-ping' })
  clearTimeout(pingTimer)
  pingTimer = setTimeout(() => {
    interruption.setAway(false)
    if (ready.value || frame.value?.revision !== asked) return
    // A port view was logged in when its page came; the entry logs in again.
    if (view.value) reload()
    else void previews.load(props.workspaceId, current.value, page.value)
  }, PING_TIMEOUT_MS)
}

const cleanups: (() => void)[] = []
onMounted(() => {
  window.addEventListener('message', onMessage)
  cleanups.push(
    onReconnect(recover),
    onEvent('runner:online', (data) => {
      if (data.workspace_id === props.workspaceId) recover()
    }),
    registerPointingPreview(props.workspaceId, () =>
      iframe.value && frame.value
        ? {
            iframe: iframe.value,
            origin: viewOrigin.value,
            accepts: (messageOrigin: string) => labelOf(messageOrigin) !== null,
            context: { name: current.value, url: frame.value.preview.url },
          }
        : null,
    ),
  )
})
onBeforeUnmount(() => {
  window.removeEventListener('message', onMessage)
  clearTimeout(pingTimer)
  for (const cleanup of cleanups) cleanup()
})
</script>

<template>
  <div class="flex h-full min-h-0 flex-col" data-testid="side-panel-preview">
    <div class="flex shrink-0 items-center gap-1 border-b border-border px-3 py-1.5">
      <Select v-if="apps.length > 1" :model-value="current" @update:model-value="choose">
        <SelectTrigger class="h-6 w-auto max-w-40 text-xs" data-testid="side-panel-preview-app"
          ><SelectValue
        /></SelectTrigger>
        <SelectContent>
          <SelectItem v-for="app in apps" :key="app.id" :value="app.name">{{
            app.name
          }}</SelectItem>
        </SelectContent>
      </Select>
      <span v-else class="max-w-40 shrink-0 truncate text-xs font-medium text-foreground">{{
        current
      }}</span>
      <span
        v-if="viewPort"
        class="font-mono text-xs text-muted-foreground"
        data-testid="side-panel-preview-port"
        >{{ viewPort }}</span
      >
      <PreviewPath :path="frame ? page : ''" :disabled="!frame" @open="openPath" />
      <LoginMenu
        :origin="localOrigin"
        :test-logins="logins"
        :loading="loginsLoading"
        :error="loginsError"
        :disabled="!frame"
        @open="loadLogins"
        @fill-test="fillLogin"
      />
      <Button
        variant="ghost"
        size="icon-sm"
        class="h-6 w-6"
        title="Reload preview"
        :disabled="!frame"
        data-testid="side-panel-preview-reload"
        @click="reload"
      >
        <RefreshCw :size="12" />
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        class="h-6 w-6"
        title="Open in new tab"
        :disabled="!frame"
        data-testid="side-panel-preview-open"
        @click="openInTab"
      >
        <ExternalLink :size="12" />
      </Button>
    </div>

    <div class="relative min-h-0 flex-1 bg-background">
      <div
        v-if="!current"
        class="absolute inset-0 flex flex-col items-center justify-center gap-3 px-6 text-center"
      >
        <AppWindow :size="32" class="text-muted-foreground" />
        <p class="text-sm text-muted-foreground">
          No web app yet. Ask the agent to start one for you.
        </p>
      </div>
      <div
        v-else-if="error"
        class="absolute inset-0 flex flex-col items-center justify-center gap-3 px-4"
      >
        <p class="text-center text-sm text-destructive">{{ error }}</p>
        <Button size="sm" @click="previews.load(props.workspaceId, current)">Retry</Button>
      </div>
      <div v-else-if="loading && !frame" class="absolute inset-0 flex items-center justify-center">
        <LoadingSpinner :size="24" />
      </div>
      <iframe
        v-if="frame && !error"
        :key="frame.revision"
        ref="iframe"
        :src="frame.src"
        :title="`Preview of ${current}`"
        class="absolute inset-0 h-full w-full border-0 bg-white"
        sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-modals allow-downloads"
        allow="clipboard-read; clipboard-write"
        referrerpolicy="no-referrer"
        data-testid="side-panel-preview-frame"
      />
    </div>
    <ProgressHint :text="frame && !error && interruption.shown.value ? 'Reconnecting…' : ''" />
  </div>
</template>
