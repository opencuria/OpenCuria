<!--
  PluginSkillsSection — the skills of a plugin draft: folders with their
  instructions and files, added by hand or imported from GitHub, skills.sh
  or a ZIP archive (not reviewed by OpenCuria).
-->
<script setup lang="ts">
import { withEntryOpen } from '@/lib/expandedEntries'
import { ref } from 'vue'
import { Download, Plus } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import PluginSectionHeader from './PluginSectionHeader.vue'
import PluginSkillEditor from './PluginSkillEditor.vue'
import PluginSourceImport from './PluginSourceImport.vue'
import { emptySkillForm, type PluginFormModel } from '@opencuria/chat-core/pluginForms'
import { mergeSkillDrafts } from '@opencuria/chat-core/pluginFormImports'
import { entryErrors, skillLabel } from '@opencuria/chat-core/pluginFormValidation'
import type { SkillImport } from '@opencuria/chat-core/plugins'

defineProps<{ errors: string[]; disabled?: boolean }>()
const skills = defineModel<PluginFormModel['skills']>({ required: true })
const expanded = defineModel<string[]>('expanded', { required: true })
const emit = defineEmits<{ notices: [notices: string[]] }>()

const importOpen = ref(false)

function setOpen(uid: string, value: boolean): void {
  expanded.value = withEntryOpen(expanded.value, uid, value)
}

function add(): void {
  const skill = emptySkillForm()
  skills.value = [...skills.value, skill]
  setOpen(skill.uid, true)
}

function imported(result: SkillImport): void {
  const before = new Set(skills.value.map((skill) => skill.uid))
  const next = mergeSkillDrafts(skills.value, result.skills)
  skills.value = next
  expanded.value = [
    ...expanded.value,
    ...next.filter((skill) => !before.has(skill.uid)).map((skill) => skill.uid),
  ]
  emit('notices', result.notices)
  importOpen.value = false
}

function replace(index: number, value: PluginFormModel['skills'][number]): void {
  skills.value = skills.value.map((item, at) => (at === index ? value : item))
}
</script>

<template>
  <section class="space-y-3" aria-label="Skills">
    <PluginSectionHeader
      title="Skills"
      description="Instructions agents load when a task matches, with their files."
    >
      <Button
        size="sm"
        variant="ghost"
        type="button"
        data-testid="plugin-import-skills"
        :disabled="disabled"
        @click="importOpen = !importOpen"
        ><Download /> Import</Button
      >
      <Button
        size="sm"
        variant="outline"
        type="button"
        data-testid="plugin-add-skill"
        :disabled="disabled"
        @click="add"
        ><Plus /> Skill</Button
      >
    </PluginSectionHeader>
    <PluginSourceImport
      v-if="importOpen"
      kind="skills"
      @skills="imported"
      @cancel="importOpen = false"
    />
    <PluginSkillEditor
      v-for="(skill, index) in skills"
      :key="skill.uid"
      :model-value="skill"
      :open="expanded.includes(skill.uid)"
      :index="index"
      :errors="entryErrors(errors, skillLabel(index))"
      :disabled="disabled"
      @update:model-value="replace(index, $event)"
      @update:open="setOpen(skill.uid, $event)"
      @remove="skills = skills.filter((_, at) => at !== index)"
    />
  </section>
</template>
