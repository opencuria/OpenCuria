/**
 * Plugin Pinia store.
 *
 * Manages the plugin catalog: built-in, organization and personal plugins.
 * Org-switch-safe: `clear()` empties the
 * state and `reload()` re-fetches from the active org (callers watch the
 * active organization id and call `reload`, same pattern the settings
 * panels use via `loadData()` on org change).
 */

import { defineStore } from 'pinia'
import { computed, ref, type Ref } from 'vue'

import type { Plugin, PluginCreateIn, PluginUpdateIn } from '@opencuria/chat-core/plugins'
import { useAuthStore } from './auth'
import { useNotificationStore } from './notifications'
import * as pluginsApi from '@/services/plugins.api'

/** Put the server's copy of plugin `id` in place of the listed one. */
function replacePlugin(plugins: Ref<Plugin[]>, id: string, updated: Plugin): void {
  const idx = plugins.value.findIndex((p) => p.id === id)
  if (idx !== -1) plugins.value[idx] = updated
}

/** The plugin catalog of the active organization; responses for another organization are dropped. */
function createPluginCatalog() {
  const plugins = ref<Plugin[]>([])
  const loading = ref(false)
  const error = ref<string | null>(null)
  const togglingIds = ref<string[]>([])
  /** Last org id the catalog was loaded for (org-switch safety). */
  const loadedOrgId = ref<string | null>(null)
  /** Monotonic request generation; stale org fetches are discarded. */
  let catalogRequestId = 0

  /** Plugins that can be enabled in the user's workspaces. */
  const availablePlugins = computed(() => plugins.value.filter((p) => p.available))

  function clear(): void {
    catalogRequestId += 1
    plugins.value = []
    error.value = null
    togglingIds.value = []
    loadedOrgId.value = null
  }

  /** Ensure catalog matches the active org; refetch on org switch. */
  async function reload(): Promise<void> {
    const authStore = useAuthStore()
    const orgId = authStore.activeOrganizationId
    if (!orgId) {
      clear()
      return
    }
    if (loadedOrgId.value !== orgId) {
      clear()
    }
    await fetchPlugins()
  }

  async function fetchPlugins(): Promise<void> {
    const authStore = useAuthStore()
    const orgId = authStore.activeOrganizationId
    const requestId = (catalogRequestId += 1)
    const current = () => requestId === catalogRequestId && authStore.activeOrganizationId === orgId
    loading.value = true
    error.value = null
    try {
      const list = await pluginsApi.listPlugins()
      // Discard stale responses after an org switch / clear.
      if (!current()) return
      plugins.value = list
      loadedOrgId.value = orgId
    } catch (e: unknown) {
      if (!current()) return
      error.value = e instanceof Error ? e.message : 'Failed to load plugins'
    } finally {
      if (current()) loading.value = false
    }
  }

  return {
    plugins,
    loading,
    error,
    togglingIds,
    loadedOrgId,
    availablePlugins,
    clear,
    reload,
    fetchPlugins,
  }
}

type PluginCatalog = ReturnType<typeof createPluginCatalog>

/** Create, update and delete plugins; each reports its outcome as a toast. */
function createPluginEdits(catalog: PluginCatalog) {
  const { plugins } = catalog
  /** Message of the last failed create/update, for the editor to show. */
  const lastError = ref<string | null>(null)

  async function createPlugin(data: PluginCreateIn): Promise<Plugin | null> {
    const notifications = useNotificationStore()
    lastError.value = null
    try {
      const created = await pluginsApi.createPlugin(data)
      plugins.value = [...plugins.value, created].sort((a, b) => a.name.localeCompare(b.name))
      notifications.success('Plugin created', `"${created.name}" is ready.`)
      return created
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to create plugin'
      lastError.value = msg
      notifications.error('Creation failed', msg)
      return null
    }
  }

  async function updatePlugin(
    id: string,
    data: PluginUpdateIn,
    options: { silent?: boolean } = {},
  ): Promise<Plugin | null> {
    const notifications = useNotificationStore()
    lastError.value = null
    try {
      const updated = await pluginsApi.updatePlugin(id, data)
      replacePlugin(plugins, id, updated)
      if (!options.silent) notifications.success('Plugin updated', `"${updated.name}" was saved.`)
      return updated
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to update plugin'
      lastError.value = msg
      if (!options.silent) notifications.error('Update failed', msg)
      return null
    }
  }

  async function deletePlugin(id: string): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      await pluginsApi.deletePlugin(id)
      plugins.value = plugins.value.filter((p) => p.id !== id)
      notifications.success('Plugin deleted', 'The plugin was removed.')
      return true
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to delete plugin'
      notifications.error('Deletion failed', msg)
      return false
    }
  }

  return { lastError, createPlugin, updatePlugin, deletePlugin }
}

export const usePluginStore = defineStore('plugins', () => {
  const catalog = createPluginCatalog()
  const { plugins, togglingIds } = catalog

  async function toggleActivation(id: string, active: boolean): Promise<boolean> {
    const notifications = useNotificationStore()
    if (!togglingIds.value.includes(id)) togglingIds.value = [...togglingIds.value, id]
    try {
      const updated = await pluginsApi.togglePluginActivation(id, active)
      replacePlugin(plugins, id, updated)
      notifications.success(
        active ? 'Plugin enabled' : 'Plugin disabled',
        `"${updated.name}" is now ${active ? 'enabled' : 'disabled'} for this organization.`,
      )
      return true
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to update plugin activation'
      notifications.error('Update failed', msg)
      return false
    } finally {
      togglingIds.value = togglingIds.value.filter((entry) => entry !== id)
    }
  }

  return { ...catalog, ...createPluginEdits(catalog), toggleActivation }
})
