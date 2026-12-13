<script setup lang="ts">
/**
 * A dialog around one form: title and description, the server error,
 * fields locked while saving, Cancel and a submit button. It cannot be
 * closed while it saves.
 */
import type { HTMLAttributes } from 'vue'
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

const props = defineProps<{
  open: boolean
  title: string
  description: string
  /** Screen readers only, when the title says enough. */
  hideDescription?: boolean
  formId: string
  saving: boolean
  canSubmit: boolean
  submitLabel: string
  error?: string | null
  contentClass?: HTMLAttributes['class']
  testId?: string
}>()

const emit = defineEmits<{ 'update:open': [value: boolean]; submit: [] }>()

function setOpen(value: boolean): void {
  if (!props.saving) emit('update:open', value)
}
</script>

<template>
  <Dialog :open="open" @update:open="setOpen">
    <DialogContent :class="contentClass" :data-testid="testId ? `${testId}-dialog` : undefined">
      <DialogHeader>
        <DialogTitle>{{ title }}</DialogTitle>
        <DialogDescription :class="hideDescription ? 'sr-only' : undefined">
          {{ description }}
        </DialogDescription>
      </DialogHeader>

      <DialogBody>
        <p v-if="error" class="mb-4 text-sm text-destructive" role="alert">{{ error }}</p>
        <form :id="formId" @submit.prevent="emit('submit')">
          <fieldset :disabled="saving" class="min-w-0 space-y-4">
            <slot />
          </fieldset>
        </form>
      </DialogBody>

      <DialogFooter>
        <Button variant="outline" type="button" :disabled="saving" @click="setOpen(false)">
          Cancel
        </Button>
        <Button
          type="submit"
          :form="formId"
          :disabled="saving || !canSubmit"
          :data-testid="testId ? `${testId}-submit` : undefined"
        >
          {{ saving ? 'Saving…' : submitLabel }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
