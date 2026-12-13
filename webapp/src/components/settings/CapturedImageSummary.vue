<script setup lang="ts">
/** Name (renamable in place), version badges and the versions toggle of a captured image. */
import { Check, ChevronDown, HardDrive, Pencil, WifiOff, X } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CollapsibleTrigger } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { formatStorageBytes } from '@opencuria/chat-core/workspaceDisk'
import type { CapturedImage } from '@opencuria/client/types/images'

defineProps<{
  image: CapturedImage
  /** A new version is being captured. */
  capturing: boolean
  editing: boolean
}>()

const draftName = defineModel<string>('draftName', { required: true })
const emit = defineEmits<{ 'start-rename': []; 'confirm-rename': []; 'cancel-rename': [] }>()
</script>

<template>
  <div class="min-w-0 space-y-1.5">
    <div v-if="editing" class="flex items-center gap-1.5">
      <Input
        v-model="draftName"
        class="h-8 max-w-xs"
        @keydown.enter="emit('confirm-rename')"
        @keydown.escape="emit('cancel-rename')"
      />
      <Button
        variant="ghost"
        size="icon-sm"
        class="text-success hover:text-success"
        @click="emit('confirm-rename')"
      >
        <Check />
      </Button>
      <Button variant="ghost" size="icon-sm" @click="emit('cancel-rename')">
        <X />
      </Button>
    </div>
    <div v-else class="flex items-center gap-2">
      <span class="min-w-0 text-sm font-medium break-words text-foreground">
        {{ image.name }}
      </span>
      <Button
        v-if="image.status === 'active'"
        variant="ghost"
        size="icon-sm"
        title="Rename image"
        @click="emit('start-rename')"
      >
        <Pencil />
      </Button>
    </div>

    <div class="flex flex-wrap items-center gap-1.5">
      <Badge v-if="image.latest_version" variant="secondary"> v{{ image.latest_version }} </Badge>
      <Badge v-else variant="destructive">No ready version</Badge>
      <Badge v-if="capturing" variant="outline">Capturing…</Badge>
      <Badge v-if="image.status === 'pending_deletion'" variant="destructive">
        Deleting when unused
      </Badge>
      <Badge v-if="!image.runner_online" variant="outline" class="inline-flex items-center gap-1">
        <WifiOff :size="11" />
        Runner offline
      </Badge>
    </div>

    <CollapsibleTrigger
      class="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground [&[data-state=open]>svg]:rotate-180"
      data-testid="captured-image-versions-toggle"
    >
      <HardDrive :size="12" />
      {{ image.versions.length }}
      {{ image.versions.length === 1 ? 'version' : 'versions' }} ·
      {{ formatStorageBytes(image.total_size_bytes) }}
      <template v-if="image.workspace_count">
        · used by {{ image.workspace_count }}
        {{ image.workspace_count === 1 ? 'workspace' : 'workspaces' }}
      </template>
      <ChevronDown :size="12" class="transition-transform" />
    </CollapsibleTrigger>
  </div>
</template>
