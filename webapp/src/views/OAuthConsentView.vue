<script setup lang="ts">
/**
 * OAuthConsentView — an app (Claude, Claude Code, ...) asks to connect to the
 * signed-in user's account.
 *
 * The backend checked the app's request and sent the browser here. The page
 * names the app, who vouches for its name and, prominently, where the browser
 * returns to; the decision answers with the app's URL to continue at. Requests
 * the backend refused arrive with an `error` to show instead.
 */
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { TriangleAlert } from '@lucide/vue'
import OpenCuriaLogo from '@/components/branding/OpenCuriaLogo.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { errorMessage } from '@opencuria/client/failures'
import { decideConsent, getConsent } from '@/services/connectedApps.api'
import { useAuthStore } from '@/stores/auth'
import type { OAuthConsent } from '@opencuria/client/types/account'

const route = useRoute()
const auth = useAuthStore()

const consent = ref<OAuthConsent | null>(null)
const error = ref('')
const deciding = ref<'allow' | 'deny' | null>(null)
const leaving = ref(false)

const organizations = computed(() => auth.organizations.map((org) => org.name).join(', '))

function queryText(key: string): string {
  const value = route.query[key]
  return typeof value === 'string' ? value : ''
}

async function decide(approve: boolean): Promise<void> {
  const request = consent.value
  if (!request || deciding.value) return
  deciding.value = approve ? 'allow' : 'deny'
  try {
    const { redirect_url } = await decideConsent(request.request_id, approve)
    leaving.value = true
    window.location.assign(redirect_url)
  } catch (failure: unknown) {
    error.value = errorMessage(failure, 'The decision could not be saved.')
  } finally {
    deciding.value = null
  }
}

onMounted(async () => {
  error.value = queryText('error')
  const request = queryText('request')
  if (error.value) return
  if (!request) {
    error.value = 'This page opens when an app asks to connect to OpenCuria.'
    return
  }
  try {
    consent.value = await getConsent(request)
  } catch (failure: unknown) {
    error.value = errorMessage(failure, 'The sign-in request could not be loaded.')
  }
})
</script>

<template>
  <main class="flex min-h-screen items-center justify-center bg-background px-4 py-8">
    <Card class="w-full max-w-md">
      <CardContent class="space-y-5 pt-6">
        <div class="flex justify-center">
          <OpenCuriaLogo class="h-12 w-auto" alt="OpenCuria" />
        </div>

        <div v-if="error" class="space-y-3 text-center" data-testid="oauth-consent-error">
          <p class="text-sm text-destructive">{{ error }}</p>
          <RouterLink to="/" class="text-sm underline">Back to OpenCuria</RouterLink>
        </div>

        <div
          v-else-if="!consent || leaving"
          class="flex flex-col items-center gap-3 py-6 text-center"
        >
          <LoadingSpinner :size="24" />
          <p v-if="leaving" class="text-sm text-muted-foreground">Returning to the app…</p>
        </div>

        <template v-else>
          <div class="space-y-1 text-center">
            <h1 class="text-lg font-semibold text-foreground" data-testid="oauth-consent-title">
              Connect {{ consent.client_name }}?
            </h1>
            <p class="text-sm text-muted-foreground" data-testid="oauth-consent-vouched">
              {{
                consent.client_host
                  ? `Identified by ${consent.client_host}`
                  : 'This app registered itself; OpenCuria cannot confirm its name.'
              }}
            </p>
          </div>

          <div class="space-y-2 rounded-lg border border-border bg-muted/40 p-4 text-sm">
            <p class="text-foreground">
              It gets full access to your account
              <span class="font-medium">{{ auth.user?.email }}</span>
              in all your organizations<span v-if="organizations">: {{ organizations }}</span
              >.
            </p>
            <p class="text-muted-foreground">
              It can start and steer agents and manage workspaces, plugins and scheduled tasks, like
              you.
            </p>
          </div>

          <p class="text-center text-sm text-foreground" data-testid="oauth-consent-redirect">
            You then return to
            <span class="rounded bg-muted px-1.5 py-0.5 font-mono font-medium">{{
              consent.redirect_host
            }}</span>
          </p>

          <div
            v-if="consent.loopback_only"
            class="flex gap-2 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-foreground"
            data-testid="oauth-consent-loopback"
          >
            <TriangleAlert :size="16" class="mt-0.5 shrink-0 text-warning" />
            <span
              >This app runs on your device. Allow it only if you just started the sign-in
              there.</span
            >
          </div>

          <div class="grid grid-cols-2 gap-2">
            <Button
              variant="outline"
              :disabled="deciding !== null"
              data-testid="oauth-consent-deny"
              @click="decide(false)"
            >
              Deny
            </Button>
            <Button
              :disabled="deciding !== null"
              data-testid="oauth-consent-allow"
              @click="decide(true)"
            >
              {{ deciding === 'allow' ? 'Allowing…' : 'Allow' }}
            </Button>
          </div>
        </template>
      </CardContent>
    </Card>
  </main>
</template>
