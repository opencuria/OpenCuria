<script setup lang="ts">
/**
 * One ref badge of a graph row: a local branch with its same-name remotes, a
 * remote-only ref, or the detached HEAD. Local branches open checkout,
 * rename, delete and merge actions; remotes open checkout and copy.
 */
import { computed } from 'vue'
import type { CSSProperties } from 'vue'
import { Check, Copy, GitBranch, GitMerge, Pencil, Trash2 } from '@lucide/vue'
import type { GitRefGroup } from '@opencuria/chat-core/gitRefGroups'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { copyToClipboard } from '@/stores/clipboard'
import { gitBranchColor } from '@/lib/gitGraph'
import { useGitStore } from '@/stores/git'

const props = defineProps<{
  group: GitRefGroup
  /** Lane colour of the row. */
  colour: number
  busy: boolean
  detached: boolean
}>()

const emit = defineEmits<{
  rename: [name: string]
  delete: [name: string]
  merge: [direction: 'into-current' | 'current-into', name: string]
}>()

const store = useGitStore()

/** Lane colour via the local branch; remote-only refs stay muted. */
const badgeStyle = computed<CSSProperties>(() => {
  const local = props.group.local
  if (!local) return { borderColor: 'var(--border)', color: 'var(--muted-foreground)' }
  const color = gitBranchColor(props.colour)
  if (local.current) {
    return {
      backgroundColor: color,
      borderColor: color,
      color: 'var(--git-branch-active-foreground)',
    }
  }
  return {
    borderColor: color,
    color,
    backgroundColor: `color-mix(in oklch, ${color} 12%, transparent)`,
  }
})

/** Tooltip listing the full ref names behind the badge. */
const title = computed(() =>
  [
    ...(props.group.local ? [props.group.local.name] : []),
    ...props.group.remotes.map((remote) => remote.full),
  ].join(' · '),
)

/** Stable test id: the local name wins, else the full remote ref. */
const testId = computed(() =>
  props.group.local
    ? `git-branch-tag-${props.group.local.name}`
    : `git-ref-tag-${props.group.remotes[0]?.full ?? props.group.key}`,
)

/** Label of a remote-only badge (full ref name, e.g. origin/main). */
const remoteOnlyLabel = computed(() => props.group.remotes[0]?.full ?? props.group.key)

function copyRefName(name: string): void {
  void copyToClipboard(name, 'branch name')
}
</script>

<template>
  <span
    v-if="group.isHead && group.local"
    class="inline-flex h-[18px] shrink-0 items-center gap-0.5 overflow-hidden rounded-[5px] border px-1 text-[11px] leading-[16px]"
    :style="badgeStyle"
    :data-testid="`git-ref-tag-${group.local.name}`"
  >
    <GitBranch :size="10" class="shrink-0" />
    <span class="truncate">{{ group.local.name }}</span>
  </span>
  <DropdownMenu v-else>
    <DropdownMenuTrigger as-child>
      <button
        type="button"
        class="inline-flex h-[18px] shrink-0 cursor-pointer items-center gap-0.5 overflow-hidden rounded-[5px] border px-1 text-[11px] leading-[16px]"
        :class="{ 'font-medium': group.local?.current }"
        :style="badgeStyle"
        :title="title"
        :data-testid="testId"
        @click.stop
      >
        <GitBranch :size="10" class="shrink-0" />
        <span v-if="group.local" class="truncate">{{ group.local.name }}</span>
        <span v-else class="truncate">{{ remoteOnlyLabel }}</span>
        <span
          v-for="chip in group.local ? group.remotes : []"
          :key="chip.full"
          class="inline-flex h-full shrink-0 items-center border-l border-[rgba(128,128,128,0.45)] px-1 text-[11px] font-medium"
          :data-remote="chip.remote"
          :data-testid="`git-remote-chip-${chip.full}`"
          :title="chip.full"
          >{{ chip.remote }}</span
        >
      </button>
    </DropdownMenuTrigger>
    <DropdownMenuContent align="start">
      <template v-if="group.local">
        <DropdownMenuItem
          :disabled="group.local.current"
          :data-testid="`git-tag-checkout-${group.local.name}`"
          @click="void store.checkoutBranch(group.local.name)"
        >
          <Check :size="13" />
          Checkout
        </DropdownMenuItem>
        <DropdownMenuItem
          :data-testid="`git-tag-rename-${group.local.name}`"
          @click="emit('rename', group.local.name)"
        >
          <Pencil :size="13" />
          Rename Branch
        </DropdownMenuItem>
        <DropdownMenuItem
          :disabled="group.local.current || busy"
          :data-testid="`git-tag-delete-${group.local.name}`"
          @click="emit('delete', group.local.name)"
        >
          <Trash2 :size="13" />
          Delete Branch
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          :disabled="group.local.current || detached"
          :data-testid="`git-tag-merge-into-current-${group.local.name}`"
          @click="emit('merge', 'into-current', group.local.name)"
        >
          <GitMerge :size="13" />
          Merge into Current Branch
        </DropdownMenuItem>
        <DropdownMenuItem
          :disabled="group.local.current || detached"
          :data-testid="`git-tag-merge-current-into-${group.local.name}`"
          @click="emit('merge', 'current-into', group.local.name)"
        >
          <GitMerge :size="13" />
          Merge Current into '{{ group.local.name }}'
        </DropdownMenuItem>
      </template>
      <template v-for="chip in group.remotes" :key="chip.full">
        <DropdownMenuSeparator v-if="group.local" />
        <DropdownMenuItem
          :disabled="busy"
          :data-testid="`git-remote-checkout-${chip.full}`"
          @click="void store.checkoutRemoteBranch(chip.full)"
        >
          <Check :size="13" />
          Checkout{{ group.local ? ` tracking '${chip.full}'` : '' }}
        </DropdownMenuItem>
        <DropdownMenuItem
          :data-testid="`git-remote-copy-${chip.full}`"
          @click="copyRefName(chip.full)"
        >
          <Copy :size="13" />
          Copy name
        </DropdownMenuItem>
      </template>
    </DropdownMenuContent>
  </DropdownMenu>
</template>
