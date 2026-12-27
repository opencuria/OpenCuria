<!--
  AccountPasswordSection — change the own password. The server signs out every other
  device; this one continues with the new session it returns.
-->
<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { computed, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useAuthStore } from '@/stores/auth'
import { useNotificationStore } from '@/stores/notifications'
import SettingsSection from './SettingsSection.vue'

const authStore = useAuthStore()
const notifications = useNotificationStore()

const currentPassword = ref('')
const newPassword = ref('')
const confirmation = ref('')
const saving = ref(false)
const error = ref<string | null>(null)

const mismatch = computed(
  () => confirmation.value.length > 0 && confirmation.value !== newPassword.value,
)
const canSubmit = computed(
  () =>
    !saving.value &&
    currentPassword.value.length > 0 &&
    newPassword.value.length > 0 &&
    confirmation.value === newPassword.value,
)

async function submit(): Promise<void> {
  if (!canSubmit.value) return
  saving.value = true
  error.value = null
  try {
    await authStore.changePassword({
      current_password: currentPassword.value,
      new_password: newPassword.value,
    })
    currentPassword.value = ''
    newPassword.value = ''
    confirmation.value = ''
    notifications.success('Password changed', 'Your other devices were signed out.')
  } catch (e: unknown) {
    error.value = errorMessage(e, 'Failed to change password')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <SettingsSection title="Password" description="Changing it signs out your other devices.">
    <form
      class="overflow-hidden rounded-lg border border-border bg-card"
      data-testid="account-password-form"
      @submit.prevent="submit"
    >
      <fieldset :disabled="saving" class="min-w-0 space-y-4 px-4 py-4">
        <div class="space-y-2">
          <Label for="account-current-password">Current password</Label>
          <Input
            id="account-current-password"
            v-model="currentPassword"
            type="password"
            autocomplete="current-password"
            data-testid="account-current-password"
          />
        </div>
        <div class="grid gap-4 sm:grid-cols-2">
          <div class="space-y-2">
            <Label for="account-new-password">New password</Label>
            <Input
              id="account-new-password"
              v-model="newPassword"
              type="password"
              autocomplete="new-password"
              data-testid="account-new-password"
            />
          </div>
          <div class="space-y-2">
            <Label for="account-confirm-password">Confirm new password</Label>
            <Input
              id="account-confirm-password"
              v-model="confirmation"
              type="password"
              autocomplete="new-password"
              :aria-invalid="mismatch || undefined"
              data-testid="account-confirm-password"
            />
          </div>
        </div>
        <p v-if="mismatch" class="text-xs text-destructive" role="alert">
          The passwords do not match.
        </p>
        <p v-else-if="error" class="text-sm text-destructive" role="alert">{{ error }}</p>
      </fieldset>
      <div class="flex justify-end border-t border-border px-4 py-3">
        <Button type="submit" :disabled="!canSubmit" data-testid="account-password-submit">
          {{ saving ? 'Changing…' : 'Change password' }}
        </Button>
      </div>
    </form>
  </SettingsSection>
</template>
