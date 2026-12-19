<script setup lang="ts">
import { ref } from 'vue'
import type { CredentialUsage } from '@opencuria/client/types/credentials'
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
import { useCredentialStore } from '@/stores/credentials'
import { formatRelativeTime } from '@/lib/utils'
import { useCredentialDialog } from './credentialDialog'
import type { CredentialDialogEmits, CredentialDialogProps } from './credentialDialog'

const props = defineProps<CredentialDialogProps>()
const emit = defineEmits<CredentialDialogEmits>()

const credentialStore = useCredentialStore()
const usage = ref<CredentialUsage[]>([])
const loading = ref(false)

const RESULTS: Record<CredentialUsage['result'], string> = {
  submitted: 'Signed in',
  filled: 'Filled',
  origin_not_allowed: 'Refused: origin not allowed',
  no_login_form: 'No login form',
}

async function load(credentialId: string): Promise<void> {
  loading.value = true
  usage.value = (await credentialStore.getUsage(credentialId)) ?? []
  loading.value = false
}

const { open, close: handleClose } = useCredentialDialog(props, emit, {
  accepts: (credential) => credential.credential_type === 'website_login',
  onOpen: (credential) => {
    void load(credential.id)
  },
  onClosed: () => {
    usage.value = []
  },
  closeDelayMs: 200,
})
</script>

<template>
  <Dialog :open="open" @update:open="(v) => (v ? null : handleClose())">
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Usage</DialogTitle>
        <DialogDescription>
          When agents used {{ credential?.name }}. Values are never logged.
        </DialogDescription>
      </DialogHeader>
      <DialogBody>
        <p v-if="loading" class="text-sm text-muted-foreground">Loading…</p>
        <p v-else-if="!usage.length" class="text-sm text-muted-foreground">Not used yet.</p>
        <ul v-else class="divide-y divide-border text-sm" data-testid="credential-usage">
          <li v-for="use in usage" :key="use.id" class="space-y-0.5 py-2">
            <p class="text-foreground">
              {{ RESULTS[use.result] }} on <span class="font-mono">{{ use.origin }}</span>
            </p>
            <p class="text-xs text-muted-foreground">
              {{ formatRelativeTime(use.created_at) }}
              <template v-if="use.user_label"> · {{ use.user_label }}</template>
              <template v-if="use.workspace_name"> · {{ use.workspace_name }}</template>
            </p>
          </li>
        </ul>
      </DialogBody>
      <DialogFooter>
        <Button variant="outline" @click="handleClose">Close</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
