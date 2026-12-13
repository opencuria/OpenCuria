<script setup lang="ts">
/** Name, description and (for admins creating a plugin) who may use the plugin. */
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import type { PluginFormModel } from '@opencuria/chat-core/pluginForms'

defineProps<{
  scope: PluginFormModel['scope']
  /** Only admins creating a plugin choose its scope. */
  canShare: boolean
  disabled: boolean
}>()

const name = defineModel<string>('name', { required: true })
const description = defineModel<string>('description', { required: true })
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
