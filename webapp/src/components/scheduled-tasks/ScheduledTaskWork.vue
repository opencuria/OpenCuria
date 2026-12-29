<script setup lang="ts">
/** Work section of the scheduled-task editor: name, workspace and instructions. */
import { computed } from 'vue'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import HarnessChatInput from '@/components/chat/HarnessChatInput.vue'
import type { ScheduledTaskForm } from '@/composables/scheduledTasks/useScheduledTaskForm'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'
import type { Workspace } from '@opencuria/client/types/workspaces'

type WorkField =
  | 'name'
  | 'workspace_id'
  | 'prompt'
  | 'mode'
  | 'harness_id'
  | 'model'
  | 'reasoning_effort'
  | 'skill_ids'

const props = defineProps<{
  form: ScheduledTaskForm
  errors: Record<string, string>
  /** Workspaces a task can run in. */
  workspaces: Workspace[]
  skills: SelectableSkill[]
  busy: boolean
  resetKey: number
}>()

const emit = defineEmits<{
  update: [key: WorkField, value: ScheduledTaskForm[WorkField]]
  uploading: [value: boolean]
}>()

const chosenWorkspace = computed(
  () => props.workspaces.find((workspace) => workspace.id === props.form.workspace_id) ?? null,
)
const workspaceCanManageFiles = computed(
  () =>
    chosenWorkspace.value?.status === 'running' &&
    chosenWorkspace.value.runner_online &&
    !chosenWorkspace.value.active_operation,
)
</script>

<template>
  <div class="grid gap-3 sm:grid-cols-2">
    <label class="block space-y-1.5"
      ><span class="block text-xs font-medium">Task name</span
      ><Input
        :model-value="form.name"
        maxlength="255"
        placeholder="e.g. Weekly dependency review"
        class="rounded-lg"
        data-testid="task-name"
        @update:model-value="emit('update', 'name', String($event))"
      /><span v-if="errors['name']" class="text-xs text-destructive">{{
        errors['name']
      }}</span></label
    >
    <label class="block space-y-1.5"
      ><span class="block text-xs font-medium">Workspace</span>
      <Select
        :model-value="form.workspace_id || null"
        :disabled="busy"
        @update:model-value="emit('update', 'workspace_id', String($event))"
      >
        <SelectTrigger class="h-9 w-full rounded-lg" data-testid="task-workspace"
          ><SelectValue placeholder="Select a workspace…">{{ chosenWorkspace?.name }}</SelectValue>
        </SelectTrigger>
        <SelectContent
          ><SelectItem
            v-for="workspace in workspaces"
            :key="workspace.id"
            :value="workspace.id"
            :data-testid="`workspace-option-${workspace.id}`"
            ><span class="flex w-full items-center justify-between gap-5"
              ><span>{{ workspace.name }}</span
              ><span class="text-xs text-muted-foreground">{{
                String(workspace.status).replace(/_/g, ' ')
              }}</span></span
            ></SelectItem
          ></SelectContent
        >
      </Select>
      <span v-if="errors['workspace_id']" class="text-xs text-destructive">{{
        errors['workspace_id']
      }}</span>
      <span v-else-if="chosenWorkspace?.status === 'stopped'" class="text-xs text-muted-foreground"
        >Stopped workspace resumes automatically at run time.</span
      >
    </label>
  </div>

  <section class="space-y-2" aria-labelledby="instructions-heading">
    <h3 id="instructions-heading" class="text-xs font-semibold">Instructions</h3>
    <HarnessChatInput
      :task="{
        prompt: form.prompt,
        skillIds: form.skill_ids,
        filesAvailable: workspaceCanManageFiles,
        promptError: errors['prompt'],
        resetKey,
      }"
      :selection="{
        mode: form.mode,
        harnessId: form.harness_id,
        model: form.model,
        effort: form.reasoning_effort,
      }"
      :session="{ workspaceId: form.workspace_id }"
      :skill-options="skills"
      :run="{ disabled: busy, locked: busy }"
      @update:prompt="emit('update', 'prompt', $event)"
      @update:mode="emit('update', 'mode', $event)"
      @update:harness-id="emit('update', 'harness_id', $event)"
      @update:model="emit('update', 'model', $event)"
      @update:effort="emit('update', 'reasoning_effort', $event)"
      @update:skill-ids="emit('update', 'skill_ids', $event)"
      @uploading="emit('uploading', $event)"
    />
    <p
      v-if="!workspaceCanManageFiles && chosenWorkspace"
      class="px-4 text-xs text-muted-foreground"
      data-testid="files-disabled-hint"
    >
      File search and upload need a running workspace and online runner. Existing file mentions
      remain available.
    </p>
  </section>
</template>
