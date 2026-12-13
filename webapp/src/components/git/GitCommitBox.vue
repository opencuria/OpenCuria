<script setup lang="ts">
/**
 * Commit box of the Changes section: message field with a small-model
 * "generate message" action, a Commit / Commit & Push split button and the
 * remote actions.
 */
import { computed, ref } from 'vue'
import { useGitStore } from '@/stores/git'
import { Textarea } from '@/components/ui/textarea'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Check, ChevronDown, Loader2, Sparkles } from '@lucide/vue'
import GitRemoteActions from './GitRemoteActions.vue'

const store = useGitStore()

const message = ref('')

const modKey = navigator.userAgent.includes('Mac') ? '⌘' : 'Ctrl'
const placeholder = computed(() => {
  const branch = store.currentRepo?.currentBranch
  const target = branch ? `'${branch}'` : 'detached HEAD'
  return `Message (${modKey}+Enter to commit on ${target})`
})

const canCommit = computed(
  () =>
    message.value.trim().length > 0 &&
    store.stagedChanges.length > 0 &&
    store.busyOperation === null,
)

async function doCommit(andPush: boolean): Promise<void> {
  if (!canCommit.value) return
  const ok = await store.commit(message.value, andPush)
  if (ok) message.value = ''
}

/** Draft from staged changes, or from all changes when nothing is staged. */
const canGenerate = computed(
  () =>
    !store.generatingCommitMessage &&
    (store.stagedChanges.length > 0 || store.unstagedChanges.length > 0),
)

async function generateMessage(): Promise<void> {
  if (!canGenerate.value) return
  const generated = await store.generateCommitMessage()
  if (generated) message.value = generated
}

function onMessageKeydown(event: KeyboardEvent): void {
  if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
    event.preventDefault()
    void doCommit(false)
  }
}
</script>

<template>
  <div class="shrink-0 space-y-1.5 border-b border-border p-2">
    <div class="relative">
      <Textarea
        v-model="message"
        :placeholder="placeholder"
        rows="2"
        class="max-h-24 min-h-14 resize-none pr-7 text-xs"
        data-testid="git-commit-message"
        @keydown="onMessageKeydown"
      />
      <Button
        variant="ghost"
        size="icon-sm"
        class="absolute right-1 top-1 h-5 w-5 text-muted-foreground"
        :disabled="!canGenerate"
        :title="
          store.generatingCommitMessage ? 'Generating commit message…' : 'Generate Commit Message'
        "
        data-testid="git-generate-message"
        @click="void generateMessage()"
      >
        <Loader2 v-if="store.generatingCommitMessage" :size="12" class="animate-spin" />
        <Sparkles v-else :size="12" />
      </Button>
    </div>
    <div class="flex items-center gap-1">
      <div class="flex min-w-0 flex-1">
        <Button
          size="sm"
          class="h-7 min-w-0 flex-1 gap-1.5 rounded-r-none text-xs"
          :disabled="!canCommit"
          data-testid="git-commit"
          @click="void doCommit(false)"
        >
          <Check :size="13" />
          <span class="truncate">Commit</span>
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger as-child>
            <Button
              size="sm"
              class="h-7 w-6 shrink-0 rounded-l-none border-l border-primary-foreground/20 px-0"
              :disabled="!canCommit"
              title="More commit actions"
              data-testid="git-commit-more"
            >
              <ChevronDown :size="12" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem @click="void doCommit(false)"> Commit </DropdownMenuItem>
            <DropdownMenuItem data-testid="git-commit-push" @click="void doCommit(true)">
              Commit &amp; Push
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <GitRemoteActions />
    </div>
  </div>
</template>
