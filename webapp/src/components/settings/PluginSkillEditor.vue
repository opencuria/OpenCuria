<!--
  PluginSkillEditor — one skill of a plugin draft: name, the description
  agents decide by, and the Markdown instructions. Pasting a SKILL.md fills
  name and description from its frontmatter.
-->
<script setup lang="ts">
import FormErrorList from './FormErrorList.vue'
import PluginEntryHeader from './PluginEntryHeader.vue'
import { computed } from 'vue'
import { BookText } from '@lucide/vue'
import { Collapsible, CollapsibleContent } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import type { PluginSkillForm } from '@opencuria/chat-core/pluginForms'
import { applySkillMarkdown } from '@opencuria/chat-core/pluginFormImports'

const props = defineProps<{
  index: number
  errors: string[]
  disabled?: boolean
}>()
const skill = defineModel<PluginSkillForm>({ required: true })
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ remove: [] }>()

const title = computed(() => skill.value.name.trim() || 'New skill')
const field = (name: string) => `skill-${name}-${skill.value.uid}`

function update(patch: Partial<PluginSkillForm>): void {
  skill.value = { ...skill.value, ...patch }
}

function setBody(text: string): void {
  skill.value = applySkillMarkdown(skill.value, text)
}
</script>

<template>
  <Collapsible
    v-model:open="open"
    class="rounded-lg border border-border bg-card"
    :class="errors.length && !open ? 'border-destructive/40' : undefined"
    :data-testid="`plugin-skill-${index}`"
  >
    <PluginEntryHeader
      :icon="BookText"
      :title="title"
      :summary="skill.description"
      :open="open"
      :errors="errors"
      :remove-test-id="`plugin-remove-skill-${index}`"
      :disabled="props.disabled"
      @remove="emit('remove')"
    />
    <CollapsibleContent>
      <div class="space-y-4 border-t border-border px-4 py-4">
        <div class="space-y-2">
          <Label :for="field('name')">Name</Label>
          <Input
            :id="field('name')"
            :model-value="skill.name"
            :disabled="disabled"
            @update:model-value="update({ name: String($event) })"
          />
        </div>
        <div class="space-y-2">
          <Label :for="field('description')">When to use it</Label>
          <Textarea
            :id="field('description')"
            :model-value="skill.description"
            :rows="2"
            :disabled="disabled"
            @update:model-value="update({ description: String($event) })"
          />
          <p class="text-xs text-muted-foreground">
            Agents only see this description and load the instructions when a task matches it.
          </p>
        </div>
        <div class="space-y-2">
          <Label :for="field('body')">Instructions</Label>
          <Textarea
            :id="field('body')"
            :model-value="skill.body"
            :rows="8"
            class="font-mono text-xs leading-relaxed"
            :disabled="disabled"
            @update:model-value="setBody(String($event))"
          />
          <p class="text-xs text-muted-foreground">
            Markdown. Paste a SKILL.md to fill in name and description.
          </p>
        </div>
        <FormErrorList :errors="errors" />
      </div>
    </CollapsibleContent>
  </Collapsible>
</template>
