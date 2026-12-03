<script setup lang="ts">
/** One physical storage resource behind a dependency map node. */
import { computed } from 'vue'
import { formatStorageBytes } from '@opencuria/chat-core/workspaceDisk'
import type { RunnerStorageResource } from '@opencuria/client/types/runners'
import { runnerStateLabel } from '@/lib/runnerPresentation'

const props = defineProps<{ member: RunnerStorageResource }>()

const sizes = computed(() => ({
  Allocated: props.member.allocated_bytes,
  Logical: props.member.logical_bytes,
  Virtual: props.member.virtual_bytes,
  Shared: props.member.shared_bytes,
  Reclaimable: props.member.reclaimable_bytes,
}))
</script>

<template>
  <div class="space-y-1 rounded-lg border p-3">
    <p>
      Physical ID: <code>{{ member.physical_id }}</code>
    </p>
    <p>
      {{ member.kind }} · Observed: {{ runnerStateLabel(member.state) }} ·
      {{ member.managed ? 'Managed' : 'Unmanaged' }}
    </p>
    <dl class="grid grid-cols-2 gap-2">
      <div v-for="(value, label) in sizes" :key="label">
        <dt>{{ label }}</dt>
        <dd>{{ formatStorageBytes(value) }}</dd>
      </div>
    </dl>
    <p>Aliases: {{ member.aliases.join(', ') || 'None' }}</p>
    <p>Physical dependencies: {{ member.dependencies.join(', ') || 'None' }}</p>
    <p>Provenance: {{ member.provenance || 'Unknown' }}</p>
  </div>
</template>
