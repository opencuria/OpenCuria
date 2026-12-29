<!--
  MemberLinkDialog — shows a link to hand to someone once: an invitation or a
  password reset link. OpenCuria stores only its hash, so it is shown only here.
-->
<script setup lang="ts">
import CopyButton from '@/components/common/CopyButton.vue'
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

defineProps<{ url: string | null; title: string; description: string }>()
const emit = defineEmits<{ close: [] }>()
</script>

<template>
  <Dialog :open="url !== null" @update:open="(open) => !open && emit('close')">
    <DialogContent data-testid="member-link-dialog">
      <DialogHeader>
        <DialogTitle>{{ title }}</DialogTitle>
        <DialogDescription>{{ description }}</DialogDescription>
      </DialogHeader>
      <DialogBody>
        <div class="flex gap-2">
          <div
            class="min-w-0 flex-1 break-all rounded-md border border-border bg-background px-3 py-2 font-mono text-xs text-foreground select-all"
            data-testid="member-link-url"
          >
            {{ url }}
          </div>
          <CopyButton v-if="url" :text="url" label="link" variant="outline" size="icon" />
        </div>
      </DialogBody>
      <DialogFooter>
        <Button data-testid="member-link-done" @click="emit('close')">Done</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
