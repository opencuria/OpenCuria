<script setup lang="ts">
/** HarnessSkillPills — the skills a user message was sent with, below its bubble. */
import { BookText } from '@lucide/vue'
import type { MessageSkill } from '@opencuria/chat-core/messageSkills'

defineProps<{ skills: MessageSkill[] }>()
</script>

<template>
  <div
    v-if="skills.length > 0"
    class="mt-1.5 flex flex-wrap justify-end gap-1.5"
    data-testid="message-skills"
  >
    <span
      v-for="skill in skills"
      :key="skill.id"
      class="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-primary"
      data-testid="message-skill-pill"
    >
      <BookText :size="10" />
      {{ skill.name }}
    </span>
  </div>
</template>
