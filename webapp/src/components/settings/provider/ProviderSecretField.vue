<script setup lang="ts">
/** An API key field; a saved key may be kept blank unless a changed base URL needs it again. */
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

defineProps<{
  id: string
  label: string
  placeholder: string
  /** The account already has a saved key. */
  hasSavedSecret: boolean
  /** The saved key no longer applies and must be entered again. */
  required: boolean
  hint: string
}>()

const value = defineModel<string>({ required: true })
</script>

<template>
  <div class="space-y-2">
    <Label :for="id">{{ label }}</Label
    ><Input
      :id="id"
      v-model="value"
      type="password"
      autocomplete="off"
      :placeholder="placeholder"
    />
    <p
      v-if="hasSavedSecret"
      class="text-xs"
      :class="required ? 'text-destructive' : 'text-muted-foreground'"
      data-testid="account-key-hint"
    >
      {{ hint }}
    </p>
  </div>
</template>
