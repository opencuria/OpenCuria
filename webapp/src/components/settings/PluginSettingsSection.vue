<!--
  PluginSettingsSection — the settings of a plugin draft: typed, non-secret
  values each workspace gives when it enables the plugin, used by its MCP
  servers as {{setting.KEY}}.
-->
<script setup lang="ts">
import { withEntryOpen } from '@/lib/expandedEntries'
import { Plus } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import PluginSectionHeader from './PluginSectionHeader.vue'
import PluginSettingEditor from './PluginSettingEditor.vue'
import { emptySettingForm, type PluginSettingForm } from '@opencuria/chat-core/pluginForms'
import { entryErrors, settingLabel } from '@opencuria/chat-core/pluginFormValidation'

defineProps<{ errors: string[]; disabled?: boolean }>()
const settings = defineModel<PluginSettingForm[]>({ required: true })
const expanded = defineModel<string[]>('expanded', { required: true })

function setOpen(uid: string, value: boolean): void {
  expanded.value = withEntryOpen(expanded.value, uid, value)
}

function add(): void {
  const setting = emptySettingForm()
  settings.value = [...settings.value, setting]
  setOpen(setting.uid, true)
}

function replace(index: number, value: PluginSettingForm): void {
  settings.value = settings.value.map((item, at) => (at === index ? value : item))
}
</script>

<template>
  <section class="space-y-3" aria-label="Settings">
    <PluginSectionHeader
      title="Settings"
      description="Values each workspace gives, used as {{setting.KEY}}. Never secrets."
    >
      <Button
        size="sm"
        variant="outline"
        type="button"
        data-testid="plugin-add-setting"
        :disabled="disabled"
        @click="add"
        ><Plus /> Setting</Button
      >
    </PluginSectionHeader>
    <PluginSettingEditor
      v-for="(setting, index) in settings"
      :key="setting.uid"
      :model-value="setting"
      :open="expanded.includes(setting.uid)"
      :index="index"
      :errors="entryErrors(errors, settingLabel(index))"
      :disabled="disabled"
      @update:model-value="replace(index, $event)"
      @update:open="setOpen(setting.uid, $event)"
      @remove="settings = settings.filter((_, at) => at !== index)"
    />
  </section>
</template>
