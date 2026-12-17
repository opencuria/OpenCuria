<!--
  AccountSessionsSection — devices the user is signed in on: sign one out, or all of them.
-->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Monitor, Smartphone } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import { useSignOut } from '@/composables/useSignOut'
import { formatRelativeTime } from '@/lib/utils'
import { endSession, listSessions } from '@/services/auth.api'
import { useNotificationStore } from '@/stores/notifications'
import type { LoginSession } from '@opencuria/client/types/account'
import SettingsLoadState from './SettingsLoadState.vue'
import SettingsRow from './SettingsRow.vue'
import SettingsSection from './SettingsSection.vue'

const notifications = useNotificationStore()
const { signOutEverywhere } = useSignOut()

const sessions = ref<LoginSession[]>([])
const loading = ref(true)
const error = ref<string | null>(null)
const ending = ref<string | null>(null)
const confirmEverywhere = ref(false)

function errorMessage(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback
}

function isMobile(session: LoginSession): boolean {
  return /\b(iOS|iPadOS|Android)\b/.test(session.device)
}

async function load(): Promise<void> {
  try {
    sessions.value = await listSessions()
  } catch (e: unknown) {
    error.value = errorMessage(e, 'Failed to load devices')
  } finally {
    loading.value = false
  }
}

async function signOutDevice(session: LoginSession): Promise<void> {
  ending.value = session.id
  try {
    await endSession(session.id)
    sessions.value = sessions.value.filter((item) => item.id !== session.id)
  } catch (e: unknown) {
    notifications.error('Failed to sign out device', errorMessage(e, session.device))
  } finally {
    ending.value = null
  }
}

async function signOutAll(): Promise<void> {
  try {
    await signOutEverywhere()
  } catch (e: unknown) {
    notifications.error('Failed to sign out everywhere', errorMessage(e, 'Please try again.'))
  }
}

onMounted(() => void load())
</script>

<template>
  <SettingsSection title="Signed-in devices">
    <template #actions>
      <Button
        variant="outline"
        size="sm"
        data-testid="account-sign-out-everywhere"
        @click="confirmEverywhere = true"
      >
        Sign out everywhere
      </Button>
    </template>
    <SettingsLoadState :loading="loading" :error="error">
      <div
        class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
        data-testid="account-sessions"
      >
        <SettingsRow
          v-for="session in sessions"
          :key="session.id"
          :data-testid="`account-session-${session.id}`"
        >
          <template #icon>
            <component :is="isMobile(session) ? Smartphone : Monitor" :size="16" />
          </template>
          <p class="truncate text-sm font-medium text-foreground">{{ session.device }}</p>
          <p class="text-xs text-muted-foreground">
            {{
              session.current
                ? 'This device'
                : `Last active ${formatRelativeTime(session.last_used_at)}`
            }}
          </p>
          <template v-if="!session.current" #actions>
            <Button
              variant="ghost"
              size="sm"
              :disabled="ending !== null"
              :data-testid="`account-session-sign-out-${session.id}`"
              @click="signOutDevice(session)"
            >
              Sign out
            </Button>
          </template>
        </SettingsRow>
      </div>
    </SettingsLoadState>
    <ConfirmDialog
      v-model:open="confirmEverywhere"
      title="Sign out everywhere?"
      description="Every device, this one included, has to sign in again."
      confirm-label="Sign out everywhere"
      test-id="account-sign-out-everywhere"
      @confirm="signOutAll"
    />
  </SettingsSection>
</template>
