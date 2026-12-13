<script setup lang="ts">
/** Title and consequences of capturing a workspace as an image. */
import { DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
</script>

<template>
  <DialogHeader>
    <DialogTitle>Capture Image</DialogTitle>
    <DialogDescription>
      The workspace briefly stops and continues on the captured version. Files, chats and settings
      are kept; running processes stop. Persistent process definitions are included; start them
      manually in new workspaces.
    </DialogDescription>
  </DialogHeader>
</template>
