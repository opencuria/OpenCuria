<script setup lang="ts">
/** Context menu of a graph row: commit actions, or stash actions for a stash row. */
import { Check, Copy, GitBranchPlus, GitCommitHorizontal, Trash2 } from '@lucide/vue'
import type { GitCommit } from '@opencuria/chat-core/gitTypes'
import {
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
} from '@/components/ui/context-menu'
import { copyToClipboard } from '@/stores/clipboard'
import { useGitStore } from '@/stores/git'

defineProps<{
  commit: GitCommit
  /** No commits yet: there is no base to branch from. */
  unborn: boolean
}>()

const emit = defineEmits<{
  'create-branch': [hash: string]
  'create-branch-from-stash': [selector: string]
  'drop-stash': [selector: string]
}>()

const store = useGitStore()

function copy(text: string, label: string): void {
  void copyToClipboard(text, label)
}
</script>

<template>
  <ContextMenuContent>
    <template v-if="commit.stash">
      <ContextMenuItem
        :data-testid="`git-stash-apply-${commit.hash}`"
        @click="void store.applyStash(commit.stash.selector)"
      >
        <Check :size="13" />
        Apply Stash
      </ContextMenuItem>
      <ContextMenuItem
        :data-testid="`git-stash-pop-${commit.hash}`"
        @click="void store.popStash(commit.stash.selector)"
      >
        <Check :size="13" />
        Pop Stash
      </ContextMenuItem>
      <ContextMenuItem
        :data-testid="`git-stash-branch-${commit.hash}`"
        @click="emit('create-branch-from-stash', commit.stash.selector)"
      >
        <GitBranchPlus :size="13" />
        Create Branch From Stash
      </ContextMenuItem>
      <ContextMenuSeparator />
      <ContextMenuItem
        :data-testid="`git-stash-copy-${commit.hash}`"
        @click="copy(commit.stash.selector, 'stash selector')"
      >
        <Copy :size="13" />
        Copy Stash Name
      </ContextMenuItem>
      <ContextMenuItem
        :data-testid="`git-stash-drop-${commit.hash}`"
        @click="emit('drop-stash', commit.stash.selector)"
      >
        <Trash2 :size="13" />
        Drop Stash
      </ContextMenuItem>
    </template>
    <template v-else>
      <ContextMenuItem
        :data-testid="`git-commit-checkout-${commit.hash}`"
        @click="void store.checkoutCommit(commit.hash)"
      >
        <GitCommitHorizontal :size="13" />
        Checkout Commit
      </ContextMenuItem>
      <ContextMenuItem
        :disabled="unborn"
        :data-testid="`git-commit-create-branch-${commit.hash}`"
        @click="emit('create-branch', commit.hash)"
      >
        <GitBranchPlus :size="13" />
        Create Branch Here
      </ContextMenuItem>
      <ContextMenuSeparator />
      <ContextMenuItem
        :data-testid="`git-commit-copy-${commit.hash}`"
        @click="copy(commit.hash, 'commit hash')"
      >
        <Copy :size="13" />
        Copy Commit Hash
      </ContextMenuItem>
    </template>
  </ContextMenuContent>
</template>
