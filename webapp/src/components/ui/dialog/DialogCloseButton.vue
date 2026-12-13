<script setup lang="ts">
import { XIcon } from '@lucide/vue'
import { DialogClose } from 'reka-ui'
import { Button } from '@/components/ui/button'
</script>

<template>
  <DialogClose as-child>
    <Button variant="ghost" class="absolute top-4 right-4" size="icon-sm">
      <XIcon />
      <span class="sr-only">Close</span>
    </Button>
  </DialogClose>
</template>
