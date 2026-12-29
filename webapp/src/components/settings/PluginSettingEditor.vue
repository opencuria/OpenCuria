<!--
  PluginSettingEditor — one typed, non-secret setting of a plugin draft
  (site URL, region, default project). Each workspace gives its value when
  it enables the plugin; MCP servers use it as {{setting.KEY}}.
-->
<script setup lang="ts">
import FormErrorList from './FormErrorList.vue'
import PluginEntryHeader from './PluginEntryHeader.vue'
import { computed } from 'vue'
import { SlidersHorizontal } from '@lucide/vue'
import { Collapsible, CollapsibleContent } from '@/components/ui/collapsible'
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
import type { PluginSettingForm } from '@opencuria/chat-core/pluginForms'
import type { PluginSettingType } from '@opencuria/chat-core/plugins'

const props = defineProps<{
  index: number
  errors: string[]
  disabled?: boolean
}>()
const setting = defineModel<PluginSettingForm>({ required: true })
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ remove: [] }>()

const TYPES: { value: PluginSettingType; label: string }[] = [
  { value: 'text', label: 'Text' },
  { value: 'url', label: 'URL' },
  { value: 'number', label: 'Number' },
  { value: 'boolean', label: 'Yes/no' },
  { value: 'select', label: 'Choice' },
]

const title = computed(
  () => setting.value.label.trim() || setting.value.key.trim() || 'New setting',
)
const summary = computed(() => (setting.value.key ? `{{setting.${setting.value.key}}}` : ''))
const field = (name: string) => `setting-${name}-${setting.value.uid}`

function update(patch: Partial<PluginSettingForm>): void {
  setting.value = { ...setting.value, ...patch }
}

function setType(value: unknown): void {
  const type = TYPES.find((entry) => entry.value === value)?.value ?? 'text'
  update({ type })
}
</script>

<template>
  <Collapsible
    v-model:open="open"
    class="rounded-lg border border-border bg-card"
    :class="errors.length && !open ? 'border-destructive/40' : undefined"
    :data-testid="`plugin-setting-${index}`"
  >
    <PluginEntryHeader
      :icon="SlidersHorizontal"
      :title="title"
      :summary="summary"
      :open="open"
      :errors="errors"
      :remove-test-id="`plugin-remove-setting-${index}`"
      :disabled="props.disabled"
      @remove="emit('remove')"
    />
    <CollapsibleContent>
      <div class="grid gap-4 border-t border-border px-4 py-4 sm:grid-cols-2">
        <div class="space-y-2">
          <Label :for="field('label')">Label</Label>
          <Input
            :id="field('label')"
            :model-value="setting.label"
            :disabled="disabled"
            @update:model-value="update({ label: String($event) })"
          />
        </div>
        <div class="space-y-2">
          <Label :for="field('key')">Key</Label>
          <Input
            :id="field('key')"
            :model-value="setting.key"
            class="font-mono"
            placeholder="region"
            :disabled="disabled"
            :data-testid="`plugin-setting-key-${index}`"
            @update:model-value="update({ key: String($event).trim().toLowerCase() })"
          />
        </div>
        <div class="space-y-2">
          <Label>Type</Label>
          <Select :model-value="setting.type" :disabled="disabled" @update:model-value="setType">
            <SelectTrigger class="w-full" :data-testid="`plugin-setting-type-${index}`"
              ><SelectValue
            /></SelectTrigger>
            <SelectContent>
              <SelectItem v-for="type in TYPES" :key="type.value" :value="type.value">{{
                type.label
              }}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div class="space-y-2">
          <Label :for="field('default')">Default</Label>
          <Input
            :id="field('default')"
            :model-value="setting.defaultValue"
            :disabled="disabled"
            @update:model-value="update({ defaultValue: String($event) })"
          />
        </div>
        <div v-if="setting.type === 'select'" class="space-y-2 sm:col-span-2">
          <Label :for="field('options')">Choices</Label>
          <Input
            :id="field('options')"
            :model-value="setting.options.join(', ')"
            placeholder="eu, us"
            :disabled="disabled"
            @update:model-value="
              update({
                options: String($event)
                  .split(',')
                  .map((option) => option.trim()),
              })
            "
          />
        </div>
        <div class="space-y-2 sm:col-span-2">
          <Label :for="field('description')">What to enter</Label>
          <Input
            :id="field('description')"
            :model-value="setting.description"
            :disabled="disabled"
            @update:model-value="update({ description: String($event) })"
          />
        </div>
        <label class="flex items-center gap-2 text-sm sm:col-span-2">
          <Switch
            :model-value="setting.required"
            :disabled="disabled"
            :aria-label="`Required: ${setting.key || 'setting'}`"
            @update:model-value="update({ required: $event })"
          />
          Required
        </label>
        <FormErrorList :errors="errors" class="sm:col-span-2" />
      </div>
    </CollapsibleContent>
  </Collapsible>
</template>
