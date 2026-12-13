<script setup lang="ts">
/**
 * GitDeleteBranchDialog — confirm deleting a local branch.
 *
 * Uses `git branch -d` on the backend (safe delete: only fully merged
 * branches can be removed). The dialog only closes after success; a local
 * `submitting` flag prevents double submits.
 */
import { computed } from 'vue'
import { useGitConfirm } from '@/composables/useGitConfirm'
import { useGitStore } from '@/stores/git'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'

const props = defineProps<{
  open: boolean
  /** Local branch to delete. */
  branch: string
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

const store = useGitStore()
const isCurrent = computed(() => store.currentRepo?.currentBranch === props.branch)
const {
  submitting,
  canConfirm,
  requestClose,
  confirm: handleConfirm,
} = useGitConfirm({
  open: () => props.open,
  ready: () => props.branch.trim().length > 0 && !isCurrent.value,
  run: () => store.deleteBranch(props.branch),
  close: () => {
    emit('update:open', false)
  },
})
</script>

<template>
  <Dialog :open="open" @update:open="(v) => !v && requestClose()">
    <DialogContent data-testid="git-delete-branch-dialog">
      <DialogHeader>
        <DialogTitle>Delete branch</DialogTitle>
        <DialogDescription>
          Delete local branch
          <span class="font-medium text-foreground">{{ branch }}</span
          >? Only fully merged branches can be safely deleted (<span class="font-mono"
            >git branch -d</span
          >
          on the backend). Unmerged work cannot be deleted from here.
        </DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button
          variant="outline"
          :disabled="submitting"
          data-testid="git-delete-branch-cancel"
          @click="requestClose"
        >
          Cancel
        </Button>
        <Button
          variant="destructive"
          :disabled="!canConfirm"
          data-testid="git-delete-branch-confirm"
          @click="void handleConfirm()"
        >
          {{ submitting ? 'Deleting…' : 'Delete branch' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
