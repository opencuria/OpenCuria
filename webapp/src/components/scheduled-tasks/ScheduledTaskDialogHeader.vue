<script setup lang="ts">
/** Header of the scheduled task dialog: title, task actions, close and the tab list. */
import { MoreHorizontal, Trash2, X } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { TabsList, TabsTrigger } from '@/components/ui/tabs'

defineProps<{ title: string; isNew: boolean; busy: boolean }>()

const emit = defineEmits<{
  delete: []
  close: []
  'update:tab': [value: 'settings' | 'runs']
}>()
</script>

<template>
  <DialogHeader class="shrink-0 border-b border-border px-4 py-4 sm:px-6">
    <div class="flex items-center justify-between gap-3">
      <div class="min-w-0">
        <DialogTitle class="text-base font-semibold">{{ title }}</DialogTitle>
        <DialogDescription class="mt-1 text-xs"
          >Work and schedule · each run starts a new chat.</DialogDescription
        >
      </div>
      <div class="flex shrink-0 items-center gap-1">
        <DropdownMenu v-if="!isNew">
          <DropdownMenuTrigger as-child
            ><Button
              variant="ghost"
              size="icon-sm"
              aria-label="Task actions"
              data-testid="task-actions"
              ><MoreHorizontal class="size-4" /></Button
          ></DropdownMenuTrigger>
          <DropdownMenuContent align="end"
            ><DropdownMenuItem
              variant="destructive"
              data-testid="delete-task"
              :disabled="busy"
              @select.prevent="emit('delete')"
              ><Trash2 class="mr-2 size-4" />Delete schedule</DropdownMenuItem
            ></DropdownMenuContent
          >
        </DropdownMenu>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Close task settings"
          data-testid="close-task-dialog"
          :disabled="busy"
          @click="emit('close')"
          ><X class="size-4"
        /></Button>
      </div>
    </div>
    <TabsList variant="line" class="mt-2 h-8 w-full justify-start gap-4">
      <TabsTrigger
        value="settings"
        class="h-8 max-w-fit flex-none px-0 text-xs data-active:after:bottom-[-1px]"
        data-testid="task-settings-tab"
        @click="emit('update:tab', 'settings')"
        >Settings</TabsTrigger
      >
      <TabsTrigger
        v-if="!isNew"
        value="runs"
        class="h-8 max-w-fit flex-none px-0 text-xs data-active:after:bottom-[-1px]"
        data-testid="task-runs-tab"
        @click="emit('update:tab', 'runs')"
        >Runs</TabsTrigger
      >
    </TabsList>
  </DialogHeader>
</template>
