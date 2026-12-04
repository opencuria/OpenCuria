<script setup lang="ts">
import { ref } from 'vue'
import { useCredentialStore } from '@/stores/credentials'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useCredentialDialog } from './credentialDialog'
import type { CredentialDialogEmits, CredentialDialogProps } from './credentialDialog'

const props = defineProps<CredentialDialogProps>()
const emit = defineEmits<CredentialDialogEmits>()

const credentialStore = useCredentialStore()

const deleting = ref(false)
const { open, close: handleClose } = useCredentialDialog(props, emit, { closeDelayMs: 200 })

async function handleDelete(): Promise<void> {
  if (!props.credential) return

  deleting.value = true
  const deleted = await credentialStore.deleteCredential(props.credential.id)
  deleting.value = false
  if (deleted) handleClose()
}
</script>

<template>
  <Dialog :open="open" @update:open="(v) => (v ? null : handleClose())">
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Delete Credential</DialogTitle>
        <DialogDescription>This action cannot be undone.</DialogDescription>
      </DialogHeader>

      <DialogBody>
        <div class="flex flex-col gap-4">
          <div
            v-if="credential"
            class="p-4 rounded-[var(--radius-md)] bg-destructive/10 border border-destructive/30"
          >
            <p class="text-sm text-foreground">
              Are you sure you want to delete <strong>{{ credential.name }}</strong
              >?
            </p>
            <p class="text-xs text-muted-foreground mt-1">
              Deletion may be blocked while a workspace or required plugin depends on this
              credential.
            </p>
          </div>
        </div>
      </DialogBody>

      <DialogFooter>
        <Button variant="outline" type="button" @click="handleClose">Cancel</Button>
        <Button variant="destructive" :disabled="deleting" @click="handleDelete">
          {{ deleting ? 'Deleting…' : 'Delete' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
