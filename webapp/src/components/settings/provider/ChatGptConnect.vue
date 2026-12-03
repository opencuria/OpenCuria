<script setup lang="ts">
/** ChatGPT sign-in by device code: start it, then show the code until OpenAI confirms. */
import { ExternalLink, Loader2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import CopyButton from '@/components/common/CopyButton.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'

defineProps<{
  pending: boolean
  userCode: string
  verificationUrl: string
  error: string | null
  saving: boolean
  /** The account has a name, so the sign-in can start. */
  ready: boolean
  /** An existing account signs in again. */
  reconnect: boolean
}>()

const emit = defineEmits<{ connect: [] }>()
</script>

<template>
  <div v-if="pending" class="space-y-3 text-center">
    <p class="text-sm text-muted-foreground">Enter this code at OpenAI:</p>
    <p class="font-mono text-3xl font-semibold tracking-widest" data-testid="chatgpt-user-code">
      {{ userCode }}
    </p>
    <div class="flex justify-center gap-2">
      <CopyButton :text="userCode" label="login code" size="sm" variant="outline"
        >Copy code</CopyButton
      ><Button size="sm" variant="outline" as-child
        ><a :href="verificationUrl" target="_blank" rel="noopener noreferrer"
          ><ExternalLink class="size-4" /> Open authorization page</a
        ></Button
      >
    </div>
    <p class="flex items-center justify-center gap-2 text-sm text-muted-foreground">
      <Loader2 class="size-4 animate-spin" />Waiting for authorization…
    </p>
  </div>
  <template v-else>
    <p v-if="error" class="text-sm text-destructive">{{ error }}</p>
    <Button
      class="w-full"
      :disabled="saving || !ready"
      data-testid="chatgpt-connect"
      @click="emit('connect')"
      ><LoadingSpinner v-if="saving" :size="12" /><span v-else>{{
        reconnect ? 'Reconnect with ChatGPT' : 'Connect with ChatGPT'
      }}</span></Button
    >
  </template>
</template>
