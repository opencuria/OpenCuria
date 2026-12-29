<!--
  ForgotPasswordView — ask for a password reset link by email. The answer is
  the same whether the address has an account or not.
-->
<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { ref } from 'vue'
import { useRoute } from 'vue-router'
import AuthCard from '@/components/branding/AuthCard.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { forgotPassword } from '@/services/auth.api'

const route = useRoute()
const queryEmail = route.query['email']
const email = ref(typeof queryEmail === 'string' ? queryEmail : '')
const sending = ref(false)
const sentTo = ref('')
const error = ref('')

async function send(): Promise<void> {
  const address = email.value.trim()
  if (!address) return
  error.value = ''
  sending.value = true
  try {
    await forgotPassword(address)
    sentTo.value = address
  } catch (e: unknown) {
    error.value = errorMessage(e, 'Please try again.')
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <AuthCard
    title="Reset your password"
    :description="
      sentTo ? undefined : 'Enter your email address and we will send you a link to reset it.'
    "
  >
    <div v-if="sentTo" class="space-y-4 text-center" data-testid="forgot-password-sent">
      <p class="text-sm text-muted-foreground">
        If an account with a password exists for <strong>{{ sentTo }}</strong
        >, it gets an email with a link. The link works for one hour.
      </p>
      <Button as-child variant="outline" class="w-full">
        <RouterLink to="/login">Back to sign in</RouterLink>
      </Button>
    </div>
    <form v-else class="space-y-4" @submit.prevent="send">
      <div class="space-y-2">
        <Label for="forgot-email">Email</Label>
        <Input
          id="forgot-email"
          v-model="email"
          type="email"
          autocomplete="email"
          required
          placeholder="you@example.com"
        />
      </div>
      <p v-if="error" class="text-sm text-destructive" role="alert">{{ error }}</p>
      <Button
        type="submit"
        class="w-full"
        :disabled="sending || !email.trim()"
        data-testid="forgot-password-submit"
      >
        {{ sending ? 'Sending…' : 'Send reset link' }}
      </Button>
      <p class="text-center text-sm">
        <RouterLink to="/login" class="text-muted-foreground hover:text-foreground">
          Back to sign in
        </RouterLink>
      </p>
    </form>
  </AuthCard>
</template>
