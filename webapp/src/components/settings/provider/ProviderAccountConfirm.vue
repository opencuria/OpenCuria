<script setup lang="ts">
/** Confirms deleting or unsharing an account; both interrupt running responses. */
import { Button } from '@/components/ui/button'

defineProps<{
  action: 'delete' | 'unshare'
  saving: boolean
}>()

const emit = defineEmits<{ confirm: []; cancel: [] }>()
</script>

<template>
  <div
    class="space-y-2 rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm"
    data-testid="account-confirm"
  >
    <p v-if="action === 'delete'">
      Deleting this account immediately interrupts responses using it. They will not switch to
      another account.
    </p>
    <p v-else>
      Unsharing transfers this account to you and immediately interrupts other members' responses
      using it. They will not switch to another account.
    </p>
    <div class="flex gap-2">
      <Button
        size="sm"
        variant="destructive"
        :disabled="saving"
        data-testid="confirm-account-action"
        @click="emit('confirm')"
        >Confirm</Button
      ><Button size="sm" variant="outline" @click="emit('cancel')">Cancel</Button>
    </div>
  </div>
</template>
