<!-- Shown in place of a lazily loaded view whose code did not load (lazyComponent). -->
<script setup lang="ts">
import { computed } from 'vue'
import { RefreshCw, TriangleAlert } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import EmptyState from './EmptyState.vue'
import { isModuleLoadFailure } from '@/lib/moduleLoad'

const props = defineProps<{ error: unknown }>()
defineEmits<{ reload: [] }>()

const description = computed(() =>
  isModuleLoadFailure(props.error)
    ? 'Its code did not load. Check your connection and reload.'
    : 'Reload the page to try again.',
)
</script>

<template>
  <EmptyState :icon="TriangleAlert" title="Could not load this view" :description="description">
    <template #action>
      <Button size="sm" variant="outline" data-testid="lazy-load-reload" @click="$emit('reload')">
        <RefreshCw /> Reload
      </Button>
    </template>
  </EmptyState>
</template>
