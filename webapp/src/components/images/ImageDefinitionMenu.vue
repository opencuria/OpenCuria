<!-- The actions menu of one image definition row (admins only). -->
<script setup lang="ts">
import { computed } from 'vue'
import { Copy, Eye, MoreHorizontal, Pencil, RotateCcw, Trash2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { ImageDefinition } from '@opencuria/client/types/images'
import { getDefinitionActions } from '@opencuria/chat-core/imageDefinitionLifecycle'

const props = defineProps<{ definition: ImageDefinition; busy: boolean }>()

const emit = defineEmits<{ edit: []; duplicate: []; activate: []; delete: [] }>()

const actions = computed(() => getDefinitionActions(props.definition))
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <Button
        variant="ghost"
        size="icon-sm"
        class="text-muted-foreground"
        :disabled="busy"
        :aria-label="`More actions for ${definition.name}`"
        title="More actions"
        data-testid="image-definition-menu"
      >
        <MoreHorizontal />
      </Button>
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end" class="w-44">
      <DropdownMenuItem
        v-if="actions.canEdit"
        data-testid="image-definition-edit"
        @select="emit('edit')"
      >
        <Pencil />
        Edit
      </DropdownMenuItem>
      <DropdownMenuItem
        v-if="actions.canDuplicate"
        data-testid="image-definition-duplicate"
        @select="emit('duplicate')"
      >
        <Copy />
        Duplicate
      </DropdownMenuItem>
      <DropdownMenuItem
        v-if="actions.canEnable"
        data-testid="image-definition-enable"
        @select="emit('activate')"
      >
        <Eye />
        Enable
      </DropdownMenuItem>
      <DropdownMenuItem
        v-if="actions.canRestore"
        data-testid="image-definition-restore"
        @select="emit('activate')"
      >
        <RotateCcw />
        Restore
      </DropdownMenuItem>
      <template v-if="actions.canDelete || actions.canRetryDelete">
        <DropdownMenuSeparator />
        <DropdownMenuItem
          variant="destructive"
          data-testid="image-definition-delete"
          @select="emit('delete')"
        >
          <Trash2 />
          {{ actions.canRetryDelete ? 'Retry delete' : 'Delete' }}
        </DropdownMenuItem>
      </template>
    </DropdownMenuContent>
  </DropdownMenu>
</template>
