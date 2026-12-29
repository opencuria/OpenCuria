<script setup lang="ts">
/**
 * Name, description, category and (for admins creating a plugin) who may
 * use the plugin.
 */
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import type { PluginFormModel } from '@opencuria/chat-core/pluginForms'
import {
  PLUGIN_CATEGORIES,
  pluginCategoryLabel,
  type PluginCategory,
} from '@opencuria/chat-core/plugins'

defineProps<{
  scope: PluginFormModel['scope']
  /** Only admins creating a plugin choose its scope. */
  canShare: boolean
  disabled: boolean
}>()

const name = defineModel<string>('name', { required: true })
const description = defineModel<string>('description', { required: true })
const category = defineModel<PluginCategory>('category', { default: '' })

function setCategory(value: unknown): void {
  category.value = PLUGIN_CATEGORIES.find((entry) => entry === value) ?? ''
}
const emit = defineEmits<{ scope: [value: unknown] }>()
</script>

<template>
  <section class="space-y-4" aria-label="About">
    <div class="space-y-2">
      <Label for="plugin-name">Name</Label>
      <Input id="plugin-name" v-model="name" data-testid="plugin-name" :disabled="disabled" />
    </div>
    <div class="space-y-2">
      <Label for="plugin-description">Description</Label>
      <Textarea
        id="plugin-description"
        v-model="description"
        :rows="2"
        data-testid="plugin-description"
        :disabled="disabled"
      />
    </div>
    <div class="space-y-2">
      <Label>Category</Label>
      <Select
        :model-value="category || 'other'"
        :disabled="disabled"
        @update:model-value="setCategory"
      >
        <SelectTrigger class="w-full sm:w-80" data-testid="plugin-category"
          ><SelectValue
        /></SelectTrigger>
        <SelectContent>
          <SelectItem v-for="entry in PLUGIN_CATEGORIES" :key="entry" :value="entry">{{
            pluginCategoryLabel(entry)
          }}</SelectItem>
        </SelectContent>
      </Select>
    </div>
    <div v-if="canShare" class="space-y-2">
      <Label>Who can use it</Label>
      <Tabs :model-value="scope" @update:model-value="emit('scope', $event)">
        <TabsList class="grid w-full grid-cols-2 sm:w-80">
          <TabsTrigger value="personal" data-testid="plugin-scope-personal">Only me</TabsTrigger>
          <TabsTrigger value="organization" data-testid="plugin-scope-organization"
            >Organization</TabsTrigger
          >
        </TabsList>
      </Tabs>
    </div>
  </section>
</template>
