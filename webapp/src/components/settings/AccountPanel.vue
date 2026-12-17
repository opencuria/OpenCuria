<!--
  AccountPanel — the signed-in user's own account: name, password and signed-in devices.
  Shown to every member.
-->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useAutosave } from '@/composables/useAutosave'
import { useAuthStore } from '@/stores/auth'
import AccountPasswordSection from './AccountPasswordSection.vue'
import AccountSessionsSection from './AccountSessionsSection.vue'
import AutosaveStatus from './AutosaveStatus.vue'
import SettingsSection from './SettingsSection.vue'

/** Length of first and last names on the server. */
const NAME_MAX_LENGTH = 150

const authStore = useAuthStore()

function storedNames(): { first: string; last: string } {
  return { first: authStore.user?.first_name ?? '', last: authStore.user?.last_name ?? '' }
}

const saved = ref(storedNames())
const firstName = ref(saved.value.first)
const lastName = ref(saved.value.last)
/** SSO accounts may have no local password to change; older stored profiles lack the flag. */
const hasPassword = computed(() => authStore.user?.has_password !== false)

const autosave = useAutosave({
  source: () => [firstName.value, lastName.value],
  // The server trims names, so surrounding spaces alone change nothing.
  dirty: () =>
    firstName.value.trim() !== saved.value.first || lastName.value.trim() !== saved.value.last,
  enabled: () => authStore.user !== null,
  valid: () =>
    firstName.value.length <= NAME_MAX_LENGTH && lastName.value.length <= NAME_MAX_LENGTH,
  errorMessage: 'Failed to update profile',
  save: async (isCurrent) => {
    await authStore.updateProfile({ first_name: firstName.value, last_name: lastName.value })
    if (isCurrent()) saved.value = storedNames()
  },
})

// Take over names saved elsewhere while nothing is being edited.
watch(
  () => JSON.stringify(storedNames()),
  () => {
    if (autosave.dirty || autosave.saving) return
    saved.value = storedNames()
    if (firstName.value.trim() !== saved.value.first) firstName.value = saved.value.first
    if (lastName.value.trim() !== saved.value.last) lastName.value = saved.value.last
  },
)
</script>

<template>
  <div class="space-y-8">
    <SettingsSection title="Profile">
      <div class="overflow-hidden rounded-lg border border-border bg-card">
        <div class="grid gap-4 px-4 py-4 sm:grid-cols-2">
          <div class="space-y-2">
            <Label for="account-first-name">First name</Label>
            <Input
              id="account-first-name"
              v-model="firstName"
              autocomplete="given-name"
              data-testid="account-first-name"
            />
          </div>
          <div class="space-y-2">
            <Label for="account-last-name">Last name</Label>
            <Input
              id="account-last-name"
              v-model="lastName"
              autocomplete="family-name"
              data-testid="account-last-name"
            />
          </div>
        </div>
        <div class="flex items-center justify-between gap-4 border-t border-border px-4 py-4">
          <span class="text-sm font-medium text-foreground">Email</span>
          <span class="min-w-0 truncate text-sm text-muted-foreground" data-testid="account-email">
            {{ authStore.user?.email }}
          </span>
        </div>
      </div>
      <p v-if="!autosave.valid" class="text-xs text-destructive" role="alert">
        Names are at most {{ NAME_MAX_LENGTH }} characters long.
      </p>
      <AutosaveStatus :state="autosave" data-testid="account-profile-status" />
    </SettingsSection>

    <AccountPasswordSection v-if="hasPassword" />

    <AccountSessionsSection />
  </div>
</template>
