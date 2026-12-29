<script setup lang="ts">
/**
 * WorkspacePluginSettingsForm — the values of the settings of the plugins
 * enabled in a workspace (site URL, region, default project). The owner
 * saves them per plugin; a plugin whose required settings have no value
 * waits for them. Settings are never secrets: those are credentials.
 */
import { errorMessage } from '@opencuria/client/failures'
import { computed, ref, watch } from 'vue'
import { SlidersHorizontal } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { setWorkspaceSettings, workspaceSettings } from '@/services/plugins.api'
import type { WorkspacePluginSettings } from '@opencuria/chat-core/plugins'

const props = defineProps<{ workspaceId: string; active: boolean; disabled?: boolean }>()

const plugins = ref<WorkspacePluginSettings[]>([])
const drafts = ref<Record<string, Record<string, string>>>({})
const saving = ref<string | null>(null)
const errors = ref<Record<string, string>>({})

async function load(): Promise<void> {
  try {
    plugins.value = await workspaceSettings(props.workspaceId)
  } catch {
    plugins.value = []
  }
  drafts.value = Object.fromEntries(
    plugins.value.map((plugin) => [plugin.plugin_id, { ...plugin.values }]),
  )
}

watch(
  () => [props.active, props.workspaceId] as const,
  ([active]) => {
    if (active) void load()
  },
  { immediate: true },
)

const dirty = computed(() =>
  Object.fromEntries(
    plugins.value.map((plugin) => [
      plugin.plugin_id,
      Object.entries(drafts.value[plugin.plugin_id] ?? {}).some(
        ([key, value]) => (plugin.values[key] ?? '') !== value,
      ),
    ]),
  ),
)

function setValue(pluginId: string, key: string, value: string): void {
  drafts.value = {
    ...drafts.value,
    [pluginId]: { ...(drafts.value[pluginId] ?? {}), [key]: value },
  }
}

async function save(plugin: WorkspacePluginSettings): Promise<void> {
  saving.value = plugin.plugin_id
  errors.value = { ...errors.value, [plugin.plugin_id]: '' }
  try {
    const saved = await setWorkspaceSettings(
      props.workspaceId,
      plugin.plugin_id,
      drafts.value[plugin.plugin_id] ?? {},
    )
    plugins.value = plugins.value.map((item) => (item.plugin_id === saved.plugin_id ? saved : item))
    drafts.value = { ...drafts.value, [saved.plugin_id]: { ...saved.values } }
  } catch (cause: unknown) {
    errors.value = {
      ...errors.value,
      [plugin.plugin_id]: errorMessage(cause, 'The settings were not saved.'),
    }
  } finally {
    saving.value = null
  }
}

const field = (pluginId: string, key: string) => `plugin-setting-${pluginId}-${key}`
</script>

<template>
  <section v-if="plugins.length" class="mt-6 space-y-3" data-testid="workspace-plugin-settings">
    <h4 class="flex items-center gap-2 text-sm font-semibold">
      <SlidersHorizontal :size="15" class="text-muted-foreground" /> Plugin settings
    </h4>
    <form
      v-for="plugin in plugins"
      :key="plugin.plugin_id"
      class="space-y-3 rounded-lg border border-border bg-card px-4 py-3"
      :data-testid="`workspace-plugin-settings-${plugin.plugin_id}`"
      @submit.prevent="save(plugin)"
    >
      <p class="text-sm font-medium">{{ plugin.plugin_name }}</p>
      <div v-for="setting in plugin.settings" :key="setting.key" class="space-y-1.5">
        <Label :for="field(plugin.plugin_id, setting.key)"
          >{{ setting.label || setting.key
          }}<span v-if="setting.required" class="text-destructive"> *</span></Label
        >
        <label v-if="setting.type === 'boolean'" class="flex items-center gap-2 text-sm">
          <Switch
            :id="field(plugin.plugin_id, setting.key)"
            :model-value="drafts[plugin.plugin_id]?.[setting.key] === 'true'"
            :disabled="disabled"
            @update:model-value="setValue(plugin.plugin_id, setting.key, $event ? 'true' : 'false')"
          />
          {{ setting.description }}
        </label>
        <Select
          v-else-if="setting.type === 'select'"
          :model-value="drafts[plugin.plugin_id]?.[setting.key] ?? ''"
          :disabled="disabled"
          @update:model-value="setValue(plugin.plugin_id, setting.key, String($event))"
        >
          <SelectTrigger :id="field(plugin.plugin_id, setting.key)" class="w-full"
            ><SelectValue placeholder="Choose"
          /></SelectTrigger>
          <SelectContent>
            <SelectItem v-for="option in setting.options" :key="option" :value="option">{{
              option
            }}</SelectItem>
          </SelectContent>
        </Select>
        <Input
          v-else
          :id="field(plugin.plugin_id, setting.key)"
          :type="setting.type === 'number' ? 'number' : 'text'"
          :placeholder="setting.type === 'url' ? 'https://' : setting.default"
          :model-value="drafts[plugin.plugin_id]?.[setting.key] ?? ''"
          :disabled="disabled"
          @update:model-value="setValue(plugin.plugin_id, setting.key, String($event))"
        />
        <p
          v-if="setting.description && setting.type !== 'boolean'"
          class="text-xs text-muted-foreground"
        >
          {{ setting.description }}
        </p>
      </div>
      <p v-if="plugin.missing.length" class="text-xs text-amber-600 dark:text-amber-400">
        Agents get this plugin once {{ plugin.missing.join(', ') }}
        {{ plugin.missing.length === 1 ? 'is' : 'are' }} set.
      </p>
      <p v-if="errors[plugin.plugin_id]" class="text-xs text-destructive" role="alert">
        {{ errors[plugin.plugin_id] }}
      </p>
      <div class="flex justify-end">
        <Button
          size="sm"
          type="submit"
          :disabled="disabled || !dirty[plugin.plugin_id] || saving !== null"
          :data-testid="`workspace-plugin-settings-save-${plugin.plugin_id}`"
          >{{ saving === plugin.plugin_id ? 'Saving…' : 'Save settings' }}</Button
        >
      </div>
    </form>
  </section>
</template>
