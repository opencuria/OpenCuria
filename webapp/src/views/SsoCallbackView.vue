<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { useAuthStore } from '@/stores/auth'
import * as authApi from '@/services/auth.api'
import { STORED, readStored, removeStored } from '@/lib/browserStorage'
import { loginTarget } from '@/lib/loginTarget'
import { connect as connectSocket } from '@/services/socket'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const error = ref('')

/** Where a signed-in user goes: the page that asked, else home or the organization setup. */
function landing(next: string): string {
  return !authStore.hasOrganizations && next === '/' ? '/create-organization' : next
}

onMounted(async () => {
  const { code: rawCode, state: rawState } = route.query
  const code = typeof rawCode === 'string' ? rawCode : ''
  const state = typeof rawState === 'string' ? rawState : ''
  const expectedState = readStored(STORED.ssoState)

  if (!code || !state || !expectedState || state !== expectedState) {
    error.value = 'Invalid SSO callback parameters.'
    setTimeout(() => router.replace('/login'), 1500)
    return
  }

  removeStored(STORED.ssoState)
  const next = loginTarget(readStored(STORED.ssoNext))
  removeStored(STORED.ssoNext)

  let success = false
  try {
    const redirectUri = `${window.location.origin}/sso/callback`
    const tokens = await authApi.exchangeSsoCode({ code, redirect_uri: redirectUri })
    success = await authStore.loginWithTokens(tokens)
  } catch {
    success = false
  }

  if (!success) {
    error.value = 'SSO sign-in failed.'
    setTimeout(() => router.replace('/login'), 1500)
    return
  }

  connectSocket()
  void router.replace(landing(next))
})
</script>

<template>
  <div class="min-h-screen flex items-center justify-center px-4">
    <div class="flex flex-col items-center gap-3 text-center">
      <LoadingSpinner :size="32" />
      <p v-if="!error" class="text-sm text-muted-foreground">Signing in with SSO…</p>
      <p v-else class="text-sm text-destructive">{{ error }}</p>
    </div>
  </div>
</template>
