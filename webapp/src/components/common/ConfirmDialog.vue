<script setup lang="ts">
/** Asks before a destructive action; the action runs only on the confirm button. */
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'

defineProps<{
  title: string
  description: string
  confirmLabel: string
  /** Prefix of the dialog's (`-dialog`) and confirm button's (`-confirm`) test ids. */
  testId: string
}>()

const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ confirm: [] }>()

/** Confirm before closing, so the parent still knows what was confirmed. */
function confirm(): void {
  emit('confirm')
  open.value = false
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent :data-testid="`${testId}-dialog`">
      <DialogHeader>
        <DialogTitle>{{ title }}</DialogTitle>
        <DialogDescription>{{ description }}</DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button variant="outline" @click="open = false">Cancel</Button>
        <Button variant="destructive" :data-testid="`${testId}-confirm`" @click="confirm">
          {{ confirmLabel }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
