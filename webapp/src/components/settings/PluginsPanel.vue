<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ExternalLink, Pencil, Plus, Puzzle, Trash2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import DetailHeader from '@/components/common/DetailHeader.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import SettingsSection from './SettingsSection.vue'
import PluginCatalogRow from './PluginCatalogRow.vue'
import PluginContentsDetail from './PluginContentsDetail.vue'
import PluginEditorDialog from './PluginEditorDialog.vue'
import PluginIcon from './PluginIcon.vue'
import PluginIntegrationTile from './PluginIntegrationTile.vue'
import { usePluginStore } from '@/stores/plugins'
import { useAuthStore } from '@/stores/auth'
import {
  PLUGIN_ORIGINS,
  canTogglePlugin,
  pluginAvailability,
  pluginContents,
  pluginOriginLabel,
  pluginCategoryLabel,
  pluginsByCategory,
  pluginsOfOrigin,
  registrySourceLabel,
  type Plugin,
  type PluginOrigin,
} from '@opencuria/chat-core/plugins'

const props = defineProps<{ initialPluginId?: string | undefined; contextVersion?: number }>()
const emit = defineEmits<{ 'detail-change': [open: boolean] }>()
const pluginStore = usePluginStore()
const authStore = useAuthStore()
const router = useRouter()
const route = useRoute()
const isAdmin = computed(() => authStore.isAdmin)
const selectedId = ref<string | null>(
  props.initialPluginId ??
    (typeof route.query['plugin'] === 'string' ? route.query['plugin'] : null),
)
const selectedPlugin = computed(
  () => pluginStore.plugins.find((plugin) => plugin.id === selectedId.value) ?? null,
)
const detailUnavailable = computed(
  () =>
    selectedId.value !== null &&
    !pluginStore.loading &&
    pluginStore.loadedOrgId === authStore.activeOrganizationId &&
    !selectedPlugin.value,
)
const detailOpen = computed(() => Boolean(selectedPlugin.value) && !pluginStore.error)
watch(
  detailOpen,
  (open) => {
    emit('detail-change', open)
  },
  { immediate: true },
)
onUnmounted(() => {
  emit('detail-change', false)
})
const editorOpen = ref(false)
const editingPlugin = ref<Plugin | null>(null)
const deletingPlugin = ref<Plugin | null>(null)
const deleting = ref(false)

const SECTION_TITLES: Record<PluginOrigin, string> = {
  catalog: 'Integrations',
  core: 'Integrations',
  personal: 'Your plugins',
  organization: 'Organization',
}
const sections = computed(() =>
  PLUGIN_ORIGINS.map((origin) => ({
    origin,
    title: SECTION_TITLES[origin],
    plugins: pluginsOfOrigin(pluginStore.plugins, origin),
  })).filter((section) => section.origin === 'personal' || section.plugins.length),
)

watch(
  () => authStore.activeOrganizationId,
  () => {
    // Keep the requested detail while its new-organization catalog is loading.
    void pluginStore.reload()
  },
  { immediate: true },
)
watch(
  () => route.query['plugin'],
  (id) => {
    if (typeof id === 'string') selectedId.value = id
    else if (selectedId.value && !props.initialPluginId) selectedId.value = null
  },
)
watch(
  () => [props.initialPluginId, props.contextVersion] as const,
  ([id]) => {
    if (id) {
      selectedId.value = id
      if (route.query['plugin'] !== id)
        void router
          .replace({ path: route.path, query: { ...route.query, plugin: id } })
          .catch(() => undefined)
    }
  },
)
function openPlugin(plugin: Plugin): void {
  selectedId.value = plugin.id
  void router
    .replace({ path: route.path, query: { ...route.query, plugin: plugin.id } })
    .catch(() => undefined)
}
function backToList(): void {
  selectedId.value = null
  const query = { ...route.query }
  delete query['plugin']
  void router.replace({ path: route.path, query }).catch(() => undefined)
}
function addCredential(serviceId: string): void {
  void router.push({ path: '/', query: { settings: 'credentials', add_credential: serviceId } })
}
function openEdit(plugin: Plugin): void {
  editingPlugin.value = plugin
  editorOpen.value = true
}
function createPlugin(): void {
  editingPlugin.value = null
  editorOpen.value = true
}
function onSaved(plugin: Plugin): void {
  if (!editingPlugin.value) openPlugin(plugin)
}
async function handleToggle(plugin: Plugin, active: boolean): Promise<void> {
  await pluginStore.toggleActivation(plugin.id, active)
}
async function handleDelete(): Promise<void> {
  if (!deletingPlugin.value) return
  deleting.value = true
  const ok = await pluginStore.deletePlugin(deletingPlugin.value.id)
  deleting.value = false
  if (ok) {
    backToList()
    deletingPlugin.value = null
  }
}
/** "Not released" or "Unpublished" for admins; nothing when usable. */
function availabilityNote(plugin: Plugin): string {
  if (!isAdmin.value || plugin.origin === 'personal') return ''
  const status = pluginAvailability(plugin)
  return status === 'Available' ? '' : status
}
</script>

<template>
  <div class="min-w-0 space-y-6">
    <div v-if="detailOpen && selectedPlugin" class="min-w-0 space-y-6" data-testid="plugin-detail">
      <DetailHeader
        :title="selectedPlugin.name"
        back-label="Plugins"
        :description="selectedPlugin.description"
        @back="backToList"
      >
        <template #icon><PluginIcon :plugin="selectedPlugin" size="xl" /></template>
        <template #meta>
          <span>{{ pluginOriginLabel(selectedPlugin.origin) }}</span>
          <span v-if="pluginContents(selectedPlugin)" aria-hidden="true">·</span>
          <span v-if="pluginContents(selectedPlugin)">{{ pluginContents(selectedPlugin) }}</span>
          <template v-if="selectedPlugin.website_url || selectedPlugin.repository_url">
            <span aria-hidden="true">·</span>
            <a
              :href="selectedPlugin.website_url || selectedPlugin.repository_url"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-1 hover:text-foreground"
              data-testid="plugin-website"
              >{{ selectedPlugin.website_url ? 'Website' : 'Source' }}
              <ExternalLink :size="11" aria-hidden="true"
            /></a>
          </template>
        </template>
        <template #actions>
          <label
            v-if="isAdmin && selectedPlugin.origin !== 'personal'"
            class="flex items-center gap-2 rounded-full border border-border px-3 py-1 text-xs"
          >
            <span>{{ selectedPlugin.org_enabled ? 'Available to members' : 'Not released' }}</span>
            <Switch
              :model-value="selectedPlugin.org_enabled"
              :disabled="
                !canTogglePlugin(selectedPlugin) ||
                pluginStore.togglingIds.includes(selectedPlugin.id)
              "
              :aria-label="
                selectedPlugin.org_enabled
                  ? `Withdraw ${selectedPlugin.name}`
                  : `Release ${selectedPlugin.name}`
              "
              :data-testid="`plugin-toggle-${selectedPlugin.id}`"
              @update:model-value="
                (value) => selectedPlugin && handleToggle(selectedPlugin, Boolean(value))
              "
            />
          </label>
          <template v-if="selectedPlugin.editable">
            <Button
              variant="outline"
              size="sm"
              data-testid="plugin-edit-detail"
              @click="selectedPlugin && openEdit(selectedPlugin)"
              ><Pencil /> Edit</Button
            >
            <Button
              variant="ghost"
              size="sm"
              class="text-muted-foreground hover:text-destructive"
              data-testid="plugin-delete-detail"
              @click="deletingPlugin = selectedPlugin"
              ><Trash2 /> Delete</Button
            >
          </template>
        </template>
      </DetailHeader>

      <p
        v-if="selectedPlugin.origin !== 'catalog' && registrySourceLabel(selectedPlugin)"
        class="text-xs text-muted-foreground"
        data-testid="plugin-registry-source"
      >
        {{ registrySourceLabel(selectedPlugin) }} · not reviewed by OpenCuria
      </p>
      <PluginContentsDetail
        :key="selectedPlugin.id"
        :plugin="selectedPlugin"
        @add-credential="addCredential"
      />
    </div>

    <SettingsSection
      v-else
      description="Integrations and plugins give your agents skills and tools (MCP servers). Enable them per workspace."
    >
      <template #actions>
        <Button size="sm" data-testid="plugin-create" @click="createPlugin"
          ><Plus /> New plugin</Button
        >
      </template>

      <div
        v-if="pluginStore.loading && !pluginStore.plugins.length"
        class="flex justify-center py-12"
      >
        <LoadingSpinner :size="24" />
      </div>
      <div
        v-else-if="pluginStore.error"
        class="rounded-md border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive"
        data-testid="plugins-error"
      >
        {{ pluginStore.error }}
      </div>
      <div
        v-else-if="detailUnavailable"
        class="space-y-3 rounded-md border border-destructive/30 bg-destructive/5 p-4"
        data-testid="plugin-detail-unavailable"
      >
        <p class="text-sm text-destructive">
          This plugin is unavailable in the current organization or no longer exists.
        </p>
        <Button variant="outline" size="sm" data-testid="plugin-back" @click="backToList"
          ><ArrowLeft /> Back to plugins</Button
        >
      </div>
      <div v-else class="space-y-6" data-testid="plugin-catalog">
        <section
          v-for="section in sections"
          :key="section.origin"
          class="space-y-2"
          :data-testid="`plugin-section-${section.origin}`"
        >
          <h4 class="text-xs font-medium text-muted-foreground">{{ section.title }}</h4>
          <div
            v-if="section.origin === 'catalog'"
            class="space-y-3"
            data-testid="plugin-integrations"
          >
            <div
              v-for="group in pluginsByCategory(section.plugins)"
              :key="group.category"
              class="space-y-1.5"
              :data-testid="`plugin-category-${group.category}`"
            >
              <p class="text-[11px] uppercase tracking-wide text-muted-foreground/80">
                {{ pluginCategoryLabel(group.category) }}
              </p>
              <div class="grid gap-2 sm:grid-cols-2">
                <PluginIntegrationTile
                  v-for="plugin in group.plugins"
                  :key="plugin.id"
                  :plugin="plugin"
                  :note="availabilityNote(plugin)"
                  @open="openPlugin"
                />
              </div>
            </div>
          </div>
          <div
            v-else-if="section.plugins.length"
            class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
          >
            <PluginCatalogRow
              v-for="plugin in section.plugins"
              :key="plugin.id"
              :plugin="plugin"
              :note="availabilityNote(plugin)"
              @open="openPlugin"
            />
          </div>
          <EmptyState
            v-else
            class="overflow-hidden rounded-lg border border-dashed border-border"
            :icon="Puzzle"
            title="No plugins of your own yet"
            description="Create one, or ask an agent to build a plugin for you."
          >
            <template #action>
              <Button
                size="sm"
                variant="outline"
                data-testid="plugin-create-empty"
                @click="createPlugin"
                ><Plus /> New plugin</Button
              >
            </template>
          </EmptyState>
        </section>
      </div>
    </SettingsSection>

    <PluginEditorDialog v-model:open="editorOpen" :plugin="editingPlugin" @saved="onSaved" />
    <Dialog :open="!!deletingPlugin" @update:open="(value) => !value && (deletingPlugin = null)">
      <DialogContent
        ><DialogHeader
          ><DialogTitle>Delete plugin</DialogTitle
          ><DialogDescription
            >Delete {{ deletingPlugin?.name }}? Workspaces lose its skills and MCP servers. This
            cannot be undone.</DialogDescription
          ></DialogHeader
        ><DialogFooter
          ><Button variant="outline" :disabled="deleting" @click="deletingPlugin = null"
            >Cancel</Button
          ><Button
            variant="destructive"
            data-testid="plugin-delete-confirm"
            :disabled="deleting"
            @click="handleDelete"
            >{{ deleting ? 'Deleting…' : 'Delete' }}</Button
          ></DialogFooter
        ></DialogContent
      >
    </Dialog>
  </div>
</template>
