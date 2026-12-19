<!--
  InvitationView — open an invitation link: join with the signed-in account,
  sign in with the invited address, or create its account. Signed-in and
  signed-out visitors both land here.
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { InvitationPreview } from '@opencuria/client/types/account'
import AuthCard from '@/components/branding/AuthCard.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { acceptInvitation, previewInvitation, registerInvitation } from '@/services/invitations.api'
import { connect as connectSocket, disconnect as disconnectSocket } from '@/services/socket'
import { useAuthStore } from '@/stores/auth'
import { useNotificationStore } from '@/stores/notifications'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const notifications = useNotificationStore()
const rawToken = route.params['token']
const token = typeof rawToken === 'string' ? rawToken : ''

const loading = ref(true)
const invitation = ref<InvitationPreview | null>(null)
const busy = ref(false)
const error = ref('')
const firstName = ref('')
const lastName = ref('')
const password = ref('')

const signedInEmail = computed(() => authStore.user?.email ?? '')
const isInvitedAccount = computed(
  () =>
    invitation.value !== null &&
    signedInEmail.value.toLowerCase() === invitation.value.email.toLowerCase(),
)
const roleLabel = computed(() => (invitation.value?.role === 'admin' ? 'an admin' : 'a member'))
const description = computed(() => {
  const offer = invitation.value
  if (!offer) return undefined
  const by = offer.invited_by ? `${offer.invited_by} invited you` : 'You are invited'
  return `${by} to join as ${roleLabel.value}.`
})

function message(e: unknown): string {
  return e instanceof Error && e.message ? e.message : 'Please try again.'
}

onMounted(async () => {
  try {
    invitation.value = await previewInvitation(token)
  } catch {
    invitation.value = null
  } finally {
    loading.value = false
  }
})

async function join(): Promise<void> {
  error.value = ''
  busy.value = true
  try {
    const { organization } = await acceptInvitation(token)
    await authStore.fetchMe()
    authStore.setActiveOrganization(organization.id)
    notifications.success('Welcome', `You joined ${organization.name}.`)
    await router.replace('/')
  } catch (e: unknown) {
    error.value = message(e)
  } finally {
    busy.value = false
  }
}

async function register(): Promise<void> {
  const offer = invitation.value
  if (!offer || !password.value) return
  error.value = ''
  busy.value = true
  try {
    const tokens = await registerInvitation({
      token,
      first_name: firstName.value.trim(),
      last_name: lastName.value.trim(),
      password: password.value,
    })
    // A new account belongs to this organization only, so it is the active one.
    if (!(await authStore.loginWithTokens(tokens))) return
    connectSocket()
    notifications.success('Welcome', `You joined ${offer.organization_name}.`)
    await router.replace('/')
  } catch (e: unknown) {
    error.value = message(e)
  } finally {
    busy.value = false
  }
}

function signIn(): void {
  const email = invitation.value?.email ?? ''
  void router.push({ path: '/login', query: { next: route.path, email } })
}

/** Sign out here, then sign in with the invited address. */
async function switchAccount(): Promise<void> {
  await authStore.logout()
  disconnectSocket()
  signIn()
}
</script>

<template>
  <AuthCard
    :title="invitation ? `Join ${invitation.organization_name}` : 'Invitation'"
    :description="description"
  >
    <div v-if="loading" class="flex justify-center py-6">
      <LoadingSpinner :size="24" />
    </div>

    <div v-else-if="!invitation" class="space-y-4 text-center" data-testid="invitation-invalid">
      <p class="text-sm text-muted-foreground">
        This invitation is invalid, was used or has expired. Ask an admin of the organization for a
        new one.
      </p>
      <Button as-child variant="outline" class="w-full">
        <RouterLink to="/">Open OpenCuria</RouterLink>
      </Button>
    </div>

    <div v-else-if="authStore.isAuthenticated && isInvitedAccount" class="space-y-4">
      <p class="text-center text-sm text-muted-foreground">
        Signed in as <strong>{{ signedInEmail }}</strong>
      </p>
      <p v-if="error" class="text-sm text-destructive" role="alert">{{ error }}</p>
      <Button class="w-full" :disabled="busy" data-testid="invitation-join" @click="join">
        {{ busy ? 'Joining…' : `Join ${invitation.organization_name}` }}
      </Button>
    </div>

    <div
      v-else-if="authStore.isAuthenticated"
      class="space-y-4 text-center"
      data-testid="invitation-other-account"
    >
      <p class="text-sm text-muted-foreground">
        This invitation is for <strong>{{ invitation.email }}</strong
        >, but you are signed in as <strong>{{ signedInEmail }}</strong
        >.
      </p>
      <Button
        variant="outline"
        class="w-full"
        data-testid="invitation-switch-account"
        @click="switchAccount"
      >
        Sign out and sign in as {{ invitation.email }}
      </Button>
    </div>

    <div v-else-if="invitation.account_exists" class="space-y-4 text-center">
      <p class="text-sm text-muted-foreground">
        Sign in as <strong>{{ invitation.email }}</strong> to join.
      </p>
      <Button class="w-full" data-testid="invitation-sign-in" @click="signIn">
        Sign in to join
      </Button>
    </div>

    <form v-else class="space-y-4" data-testid="invitation-register" @submit.prevent="register">
      <div class="space-y-2">
        <Label for="invitation-email">Email</Label>
        <Input id="invitation-email" :model-value="invitation.email" type="email" readonly />
      </div>
      <div class="grid grid-cols-2 gap-3">
        <div class="space-y-2">
          <Label for="invitation-first-name">First name</Label>
          <Input id="invitation-first-name" v-model="firstName" autocomplete="given-name" />
        </div>
        <div class="space-y-2">
          <Label for="invitation-last-name">Last name</Label>
          <Input id="invitation-last-name" v-model="lastName" autocomplete="family-name" />
        </div>
      </div>
      <div class="space-y-2">
        <Label for="invitation-password">Password</Label>
        <Input
          id="invitation-password"
          v-model="password"
          type="password"
          autocomplete="new-password"
          required
        />
      </div>
      <p v-if="error" class="text-sm text-destructive" role="alert">{{ error }}</p>
      <Button
        type="submit"
        class="w-full"
        :disabled="busy || !password"
        data-testid="invitation-create-account"
      >
        {{ busy ? 'Creating account…' : 'Create account and join' }}
      </Button>
    </form>
  </AuthCard>
</template>
