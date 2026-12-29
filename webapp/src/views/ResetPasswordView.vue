<!--
  ResetPasswordView — choose a new password through a reset link (mailed, or
  handed over by an admin). Every device, API key and connected app is signed out afterwards.
-->
<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiRequestError } from '@opencuria/client/api'
import AuthCard from '@/components/branding/AuthCard.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { checkPasswordReset, resetPassword } from '@/services/auth.api'

const route = useRoute()
const router = useRouter()
const rawToken = route.params['token']
const token = typeof rawToken === 'string' ? rawToken : ''

type LinkState = 'checking' | 'valid' | 'invalid'
const state = ref<LinkState>('checking')
const email = ref('')
const password = ref('')
const confirmation = ref('')
const saving = ref(false)
const error = ref('')

const mismatch = computed(
  () => confirmation.value.length > 0 && password.value !== confirmation.value,
)
const canSave = computed(
  () => password.value.length > 0 && password.value === confirmation.value && !saving.value,
)

function linkInvalid(e: unknown): boolean {
  return e instanceof ApiRequestError && e.code === 'link_invalid'
}

onMounted(async () => {
  try {
    email.value = (await checkPasswordReset(token)).email
    state.value = 'valid'
  } catch {
    state.value = 'invalid'
  }
})

async function save(): Promise<void> {
  if (!canSave.value) return
  error.value = ''
  saving.value = true
  try {
    const account = await resetPassword({ token, new_password: password.value })
    void router.replace({ path: '/login', query: { email: account.email, reset: '1' } })
  } catch (e: unknown) {
    if (linkInvalid(e)) state.value = 'invalid'
    else error.value = errorMessage(e, 'Please try again.')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AuthCard
    title="Choose a new password"
    :description="
      state === 'valid'
        ? `For ${email}. This signs out every device and ends API keys and connected apps.`
        : undefined
    "
  >
    <div v-if="state === 'checking'" class="flex justify-center py-6">
      <LoadingSpinner :size="24" />
    </div>
    <div v-else-if="state === 'invalid'" class="space-y-4 text-center" data-testid="reset-invalid">
      <p class="text-sm text-muted-foreground">
        This link is invalid or has expired. Request a new one, or ask an admin of your organization
        for one.
      </p>
      <Button as-child variant="outline" class="w-full">
        <RouterLink to="/forgot-password">Request a new link</RouterLink>
      </Button>
    </div>
    <form v-else class="space-y-4" @submit.prevent="save">
      <div class="space-y-2">
        <Label for="reset-password">New password</Label>
        <Input
          id="reset-password"
          v-model="password"
          type="password"
          autocomplete="new-password"
          required
        />
      </div>
      <div class="space-y-2">
        <Label for="reset-confirmation">Repeat the new password</Label>
        <Input
          id="reset-confirmation"
          v-model="confirmation"
          type="password"
          autocomplete="new-password"
          required
        />
        <p v-if="mismatch" class="text-xs text-destructive">The passwords do not match.</p>
      </div>
      <p v-if="error" class="text-sm text-destructive" role="alert">{{ error }}</p>
      <Button type="submit" class="w-full" :disabled="!canSave" data-testid="reset-submit">
        {{ saving ? 'Saving…' : 'Set password' }}
      </Button>
    </form>
  </AuthCard>
</template>
