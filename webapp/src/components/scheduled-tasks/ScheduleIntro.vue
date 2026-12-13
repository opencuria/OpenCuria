<!--
  ScheduleIntro — first-use explanation over the schedule calendar. Only the
  card takes clicks, so free slots around it stay plannable.
-->
<script setup lang="ts">
import { CalendarClock, Plus } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import EmptyState from '@/components/common/EmptyState.vue'

const emit = defineEmits<{ new: [] }>()
</script>

<template>
  <div class="pointer-events-none absolute inset-0 z-40 flex items-center justify-center p-4">
    <div
      class="pointer-events-auto w-full max-w-sm rounded-xl border border-border bg-card shadow-[0_2px_4px_rgb(0_0_0/0.04),0_16px_40px_-12px_rgb(0_0_0/0.18)]"
      data-testid="schedule-intro"
    >
      <EmptyState
        :icon="CalendarClock"
        title="Put an agent on a schedule"
        description="Each run starts a new chat in the workspace you pick, for daily reports, dependency checks or weekly cleanups."
        class="py-8"
      >
        <template #action>
          <Button size="sm" data-testid="schedule-intro-new" @click="emit('new')"
            ><Plus />New task</Button
          >
          <p class="mt-1 basis-full text-xs text-muted-foreground">
            Or pick a free slot in the calendar.
          </p>
        </template>
      </EmptyState>
    </div>
  </div>
</template>
