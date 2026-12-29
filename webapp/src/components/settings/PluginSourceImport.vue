<script setup lang="ts">
/**
 * Import into the plugin editor from GitHub: skill folders (a repository,
 * folder or skills.sh name, or a ZIP archive) or a whole Claude Code plugin.
 * Imported content is third-party and not reviewed by OpenCuria; the user
 * checks it before saving.
 */
import { errorMessage } from '@opencuria/client/failures'
import { ref } from 'vue'
import { FileArchive } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { importPlugin, importSkills, importSkillsZip } from '@/services/plugins.api'
import { fileToBase64 } from '@/lib/chatUpload'
import type { PluginImport, SkillImport } from '@opencuria/chat-core/plugins'

const props = defineProps<{ kind: 'skills' | 'plugin' }>()
const emit = defineEmits<{
  skills: [result: SkillImport]
  plugin: [result: PluginImport]
  cancel: []
}>()

const source = ref('')
const busy = ref(false)
const error = ref('')
const zipInput = ref<HTMLInputElement | null>(null)

function message(cause: unknown): string {
  return errorMessage(cause, 'The import failed.')
}

async function run(task: () => Promise<void>): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await task()
  } catch (cause: unknown) {
    error.value = message(cause)
  } finally {
    busy.value = false
  }
}

function submit(): void {
  const text = source.value.trim()
  if (!text) return
  void run(async () => {
    if (props.kind === 'plugin') emit('plugin', await importPlugin(text))
    else emit('skills', await importSkills(text))
  })
}

function pickZip(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  void run(async () => {
    emit('skills', await importSkillsZip(await fileToBase64(file)))
  })
}
</script>

<template>
  <div
    class="space-y-2 rounded-lg border border-dashed border-border bg-muted/30 p-3"
    :data-testid="`plugin-import-${kind}-panel`"
  >
    <form class="flex gap-2" @submit.prevent="submit">
      <Input
        v-model="source"
        :placeholder="
          kind === 'plugin'
            ? 'GitHub link to a Claude Code plugin, or owner/repo/plugin'
            : 'GitHub link, owner/repo or owner/repo/skill'
        "
        :aria-label="kind === 'plugin' ? 'Claude Code plugin source' : 'Skill source'"
        :disabled="busy"
        :data-testid="`plugin-import-${kind}-source`"
      />
      <Button
        type="submit"
        size="sm"
        class="h-9 shrink-0"
        :disabled="busy || !source.trim()"
        :data-testid="`plugin-import-${kind}-submit`"
      >
        <LoadingSpinner v-if="busy" :size="12" />
        <span v-else>Import</span>
      </Button>
    </form>
    <p class="text-xs text-muted-foreground">
      <template v-if="kind === 'plugin'">
        Skills, commands, MCP servers, settings and <code>bin/</code> are taken over; hooks and
        subagents are not.
      </template>
      <template v-else>Public repositories; the commit is pinned.</template>
      Third-party content: check it before you save.
    </p>
    <p v-if="error" class="text-xs text-destructive" role="alert">{{ error }}</p>
    <div class="flex justify-end gap-2">
      <template v-if="kind === 'skills'">
        <input
          ref="zipInput"
          type="file"
          accept=".zip,application/zip"
          class="hidden"
          data-testid="plugin-import-skills-zip-input"
          @change="pickZip"
        />
        <Button
          size="sm"
          variant="ghost"
          type="button"
          :disabled="busy"
          data-testid="plugin-import-skills-zip"
          @click="zipInput?.click()"
          ><FileArchive /> ZIP</Button
        >
      </template>
      <Button size="sm" variant="ghost" type="button" :disabled="busy" @click="emit('cancel')"
        >Cancel</Button
      >
    </div>
  </div>
</template>
