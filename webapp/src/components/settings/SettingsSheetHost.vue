<!-- Global Settings sheet host. Consume each ?settings=<tab> deep link once. -->
<script setup lang="ts">
import { onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import SettingsSheet from './SettingsSheet.vue'
import { getActiveWorkspaceDraftId } from '@/lib/workspaceDraft'
import {
  OPEN_SETTINGS_EVENT,
  SETTINGS_QUERY_PARAM,
  resolveSettingsTab,
} from '../../lib/settingsTabs'

const route = useRoute()
const router = useRouter()

/** The query value handled last: mount and watcher of one navigation open the sheet
 *  only once. Reset as soon as the query is gone, so that a later navigation with
 *  the same value is handled again. */
let lastHandled: string | null = null
/** True while the query is being removed (replace): the watcher ignores that change. */
let stripping = false

function stringQuery(name: string): string | undefined {
  const value = route.query[name]
  return typeof value === 'string' ? value : undefined
}

/** The tab the query asks for; an OAuth callback returns to the credentials tab. */
function requestedTab(): string | null {
  const settings = stringQuery(SETTINGS_QUERY_PARAM)
  if (settings) return settings
  return route.query['oauth_result'] ? 'credentials' : null
}

/** Query keys a handled request leaves behind; credential links are consumed too. */
function handledKeys(tab: string): Set<string> {
  const keys = [SETTINGS_QUERY_PARAM, 'return_to']
  if (tab === 'credentials') keys.push('add_credential', 'reconnect_credential', 'workspace_draft')
  return new Set(keys)
}

function openFromQuery(): boolean {
  const raw = requestedTab()
  if (!raw || stripping || raw === lastHandled) return false
  lastHandled = raw
  const tab = resolveSettingsTab(raw)
  window.dispatchEvent(
    new CustomEvent(OPEN_SETTINGS_EVENT, {
      detail: {
        tab,
        pluginId: stringQuery('plugin'),
        serviceId: stringQuery('add_credential'),
        credentialId: stringQuery('reconnect_credential'),
        workspaceDraftId: stringQuery('workspace_draft') ?? getActiveWorkspaceDraftId(),
      },
    }),
  )
  const removed = handledKeys(tab)
  const nextQuery = Object.fromEntries(
    Object.entries(route.query).filter(([key]) => !removed.has(key)),
  )
  stripping = true
  void router
    .replace({ path: route.path, query: nextQuery })
    .catch(() => undefined)
    .finally(() => {
      stripping = false
    })
  return true
}

watch(
  () => [route.query[SETTINGS_QUERY_PARAM], route.query['oauth_result']],
  ([settings, oauthResult]) => {
    if ((typeof settings === 'string' && settings) || oauthResult) {
      openFromQuery()
    } else {
      // The query is gone: a later navigation with the same value counts again.
      lastHandled = null
    }
  },
)

onMounted(() => {
  // Handle a deep link already present when the layout mounts.
  openFromQuery()
})
</script>

<template>
  <SettingsSheet />
</template>
