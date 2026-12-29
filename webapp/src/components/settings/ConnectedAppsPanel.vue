<!--
  ConnectedAppsPanel — OpenCuria's MCP server for Claude, Claude Code and similar
  apps: its URL with a short setup, and the apps connected to the account.
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Plug } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import CopyButton from '@/components/common/CopyButton.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { errorMessage } from '@opencuria/client/failures'
import { formatRelativeTime } from '@/lib/utils'
import { listConnectedApps, revokeConnectedApp } from '@/services/connectedApps.api'
import { useNotificationStore } from '@/stores/notifications'
import type { ConnectedApp } from '@opencuria/client/types/account'
import SettingsLoadState from './SettingsLoadState.vue'
import SettingsRow from './SettingsRow.vue'
import SettingsSection from './SettingsSection.vue'

const notifications = useNotificationStore()

const mcpUrl = ref('')
const apps = ref<ConnectedApp[]>([])
const loading = ref(true)
const error = ref<string | null>(null)
const disconnecting = ref<ConnectedApp | null>(null)

const claudeCode = computed(() => `claude mcp add --transport http opencuria ${mcpUrl.value}`)
const confirmOpen = computed({
  get: () => disconnecting.value !== null,
  set: (open: boolean) => {
    if (!open) disconnecting.value = null
  },
})

async function load(): Promise<void> {
  try {
    const connected = await listConnectedApps()
    mcpUrl.value = connected.mcp_url
    apps.value = connected.apps
  } catch (e: unknown) {
    error.value = errorMessage(e, 'Failed to load connected apps')
  } finally {
    loading.value = false
  }
}

async function disconnect(): Promise<void> {
  const app = disconnecting.value
  if (!app) return
  try {
    await revokeConnectedApp(app.id)
    apps.value = apps.value.filter((item) => item.id !== app.id)
  } catch (e: unknown) {
    notifications.error('Failed to disconnect the app', errorMessage(e, app.name))
  }
}

onMounted(() => void load())
</script>

<template>
  <div class="space-y-8">
    <SettingsLoadState :loading="loading" :error="error">
      <SettingsSection
        title="MCP server"
        description="Use OpenCuria from Claude, Claude Code, Cursor and other MCP apps: they act for you in all your organizations."
      >
        <div class="flex items-center gap-2">
          <code
            class="min-w-0 flex-1 break-all rounded-md border border-border bg-background px-3 py-2 font-mono text-xs text-foreground select-all"
            data-testid="connected-apps-mcp-url"
            >{{ mcpUrl }}</code
          >
          <CopyButton :text="mcpUrl" label="MCP URL" size="sm" variant="outline">Copy</CopyButton>
        </div>
        <ul class="list-disc space-y-2 pl-5 text-sm text-muted-foreground">
          <li>
            <span class="text-foreground">Claude</span> (web, desktop, mobile): Settings →
            Connectors → Add custom connector, paste the URL and sign in. Claude reaches it from the
            internet, so it needs a public https:// address.
          </li>
          <li>
            <span class="text-foreground">Claude Code:</span>
            <span class="flex items-center gap-1 py-1">
              <code class="min-w-0 break-all rounded bg-muted px-1.5 py-0.5 font-mono text-xs">{{
                claudeCode
              }}</code>
              <CopyButton :text="claudeCode" label="command" />
            </span>
            then sign in with <code class="font-mono text-xs">/mcp</code>. With an API key (MCP
            permission) add
            <code class="font-mono text-xs">--header "Authorization: Bearer kai_…"</code>.
          </li>
        </ul>
      </SettingsSection>

      <SettingsSection title="Connected apps">
        <div
          v-if="!apps.length"
          class="overflow-hidden rounded-lg border border-border bg-card"
          data-testid="connected-apps-empty"
        >
          <EmptyState
            :icon="Plug"
            title="No apps connected"
            description="Apps you allow to sign in to OpenCuria appear here."
          />
        </div>
        <div
          v-else
          class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
          data-testid="connected-apps"
        >
          <SettingsRow v-for="app in apps" :key="app.id" :data-testid="`connected-app-${app.id}`">
            <template #icon>
              <Plug :size="16" />
            </template>
            <p class="truncate text-sm font-medium text-foreground">
              {{ app.name }}
              <span v-if="app.host" class="font-normal text-muted-foreground">
                · {{ app.host }}</span
              >
            </p>
            <p class="text-xs text-muted-foreground">
              Connected {{ formatRelativeTime(app.created_at) }} ·
              {{
                app.last_used_at
                  ? `last used ${formatRelativeTime(app.last_used_at)}`
                  : 'not used yet'
              }}
            </p>
            <template #actions>
              <Button
                variant="ghost"
                size="sm"
                :data-testid="`connected-app-disconnect-${app.id}`"
                @click="disconnecting = app"
              >
                Disconnect
              </Button>
            </template>
          </SettingsRow>
        </div>
      </SettingsSection>
    </SettingsLoadState>

    <ConfirmDialog
      v-model:open="confirmOpen"
      :title="`Disconnect ${disconnecting?.name ?? 'the app'}?`"
      description="It loses access to your account at once; connect it again to use it."
      confirm-label="Disconnect"
      test-id="connected-app-disconnect"
      @confirm="disconnect"
    />
  </div>
</template>
