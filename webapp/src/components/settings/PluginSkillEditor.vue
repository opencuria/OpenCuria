<!--
  PluginSkillEditor — one skill of a plugin draft: name, the description
  agents decide by, the Markdown instructions and the files of its folder
  (scripts, references, assets). Pasting a SKILL.md fills name and
  description from its frontmatter.
-->
<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import FormErrorList from './FormErrorList.vue'
import PluginEntryHeader from './PluginEntryHeader.vue'
import { computed, ref } from 'vue'
import { BookText, FileCode2, Paperclip, X } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import type { PluginSkillForm } from '@opencuria/chat-core/pluginForms'
import { applySkillMarkdown } from '@opencuria/chat-core/pluginFormImports'
import { formatAttachmentSize } from '@opencuria/chat-core/harnessAttachments'
import { skillFilesLabel } from '@opencuria/chat-core/plugins'
import { uploadSkillFile } from '@/services/plugins.api'
import { fileToBase64 } from '@/lib/chatUpload'

const props = defineProps<{
  index: number
  errors: string[]
  disabled?: boolean
}>()
const skill = defineModel<PluginSkillForm>({ required: true })
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ remove: [] }>()

const title = computed(() => skill.value.name.trim() || 'New skill')
const summary = computed(() =>
  [skill.value.description, skillFilesLabel(skill.value.files ?? [])].filter(Boolean).join(' · '),
)
const files = computed(() => skill.value.files ?? [])
const meta = computed(() => skill.value.meta)
const fileInput = ref<HTMLInputElement | null>(null)
const uploading = ref(false)
const uploadError = ref('')
const field = (name: string) => `skill-${name}-${skill.value.uid}`

function update(patch: Partial<PluginSkillForm>): void {
  skill.value = { ...skill.value, ...patch }
}

function setBody(text: string): void {
  skill.value = applySkillMarkdown(skill.value, text)
}

function removeFile(path: string): void {
  update({ files: files.value.filter((file) => file.path !== path) })
}

/** Upload picked files into the folder root; a file of the same path is replaced. */
async function addFiles(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const picked = Array.from(input.files ?? [])
  input.value = ''
  if (!picked.length) return
  uploading.value = true
  uploadError.value = ''
  try {
    const next = [...files.value]
    for (const file of picked) {
      const stored = await uploadSkillFile(await fileToBase64(file))
      const entry = { path: file.name, sha256: stored.sha256, size: stored.size, executable: false }
      const at = next.findIndex((item) => item.path === file.name)
      if (at >= 0) next[at] = entry
      else next.push(entry)
    }
    update({ files: next })
  } catch (cause: unknown) {
    uploadError.value = errorMessage(cause, 'The file could not be added.')
  } finally {
    uploading.value = false
  }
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
      :summary="summary"
      :open="open"
      :errors="errors"
      :remove-test-id="`plugin-remove-skill-${index}`"
      :disabled="props.disabled"
      @remove="emit('remove')"
    />
    <CollapsibleContent>
      <div class="space-y-4 border-t border-border px-4 py-4">
        <p
          v-if="meta?.sourceUrl"
          class="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400"
          :data-testid="`plugin-skill-source-${index}`"
        >
          Imported from
          <a :href="meta.sourceUrl" target="_blank" rel="noopener noreferrer" class="underline">{{
            meta.sourceUrl
          }}</a
          >, not reviewed by OpenCuria. Its files can run in the workspace: check them before you
          save.
        </p>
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
        <div class="space-y-2">
          <div class="flex items-center justify-between gap-2">
            <Label>Files</Label>
            <input
              ref="fileInput"
              type="file"
              multiple
              class="hidden"
              :data-testid="`plugin-skill-file-input-${index}`"
              @change="addFiles"
            />
            <Button
              size="sm"
              variant="ghost"
              type="button"
              :disabled="disabled || uploading"
              :data-testid="`plugin-skill-add-file-${index}`"
              @click="fileInput?.click()"
            >
              <LoadingSpinner v-if="uploading" :size="12" /><Paperclip v-else /> Add files
            </Button>
          </div>
          <ul
            v-if="files.length"
            class="max-h-56 divide-y divide-border overflow-y-auto rounded-md border border-border"
            :data-testid="`plugin-skill-files-${index}`"
          >
            <li
              v-for="file in files"
              :key="file.path"
              class="flex items-center gap-2 px-3 py-1.5 text-xs"
            >
              <FileCode2 :size="13" class="shrink-0 text-muted-foreground" />
              <span class="min-w-0 flex-1 truncate font-mono">{{ file.path }}</span>
              <Badge v-if="file.executable" variant="outline">script</Badge>
              <span class="shrink-0 tabular-nums text-muted-foreground">{{
                formatAttachmentSize(file.size)
              }}</span>
              <Button
                size="icon"
                variant="ghost"
                type="button"
                class="size-6"
                :aria-label="`Remove ${file.path}`"
                :disabled="disabled"
                @click="removeFile(file.path)"
                ><X
              /></Button>
            </li>
          </ul>
          <p v-else class="text-xs text-muted-foreground">
            Scripts, references and assets the instructions use by relative path.
          </p>
          <p v-if="uploadError" class="text-xs text-destructive" role="alert">{{ uploadError }}</p>
          <p
            v-if="meta && (meta.license || meta.compatibility)"
            class="text-xs text-muted-foreground"
          >
            <template v-if="meta.license">License: {{ meta.license }}</template
            ><template v-if="meta.license && meta.compatibility"> · </template
            ><template v-if="meta.compatibility">{{ meta.compatibility }}</template>
          </p>
        </div>
        <FormErrorList :errors="errors" />
      </div>
    </CollapsibleContent>
  </Collapsible>
</template>
