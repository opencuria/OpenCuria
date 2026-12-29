<script setup lang="ts">
import type { WebsiteLoginForm } from '@opencuria/chat-core/websiteLogins'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'

/** The fields of a website login; password and TOTP seed are write-only. */
const form = defineModel<WebsiteLoginForm>({ required: true })
defineProps<{ editing?: boolean; disabled?: boolean }>()
</script>

<template>
  <div class="space-y-1.5">
    <Label for="website-login-username">User name</Label>
    <Input
      id="website-login-username"
      v-model="form.username"
      :disabled="disabled"
      autocomplete="off"
      placeholder="name@example.com"
    />
  </div>
  <div class="space-y-1.5">
    <Label for="website-login-password">Password</Label>
    <Input
      id="website-login-password"
      v-model="form.password"
      :disabled="disabled"
      type="password"
      autocomplete="new-password"
      :placeholder="editing ? 'Leave empty to keep the current password' : ''"
    />
  </div>
  <div class="space-y-1.5">
    <Label for="website-login-totp">TOTP seed (optional)</Label>
    <Input
      id="website-login-totp"
      v-model="form.totpSeed"
      :disabled="disabled || form.removeTotp"
      type="password"
      autocomplete="off"
      :placeholder="
        editing ? 'Leave empty to keep the current seed' : 'Base32 secret or otpauth:// link'
      "
    />
    <div v-if="editing" class="flex items-center justify-between gap-3">
      <Label for="website-login-remove-totp" class="font-normal">Remove TOTP</Label>
      <Switch id="website-login-remove-totp" v-model="form.removeTotp" :disabled="disabled" />
    </div>
  </div>
  <div class="space-y-1.5">
    <Label for="website-login-origins">Allowed origins</Label>
    <Textarea
      id="website-login-origins"
      v-model="form.origins"
      :disabled="disabled"
      :rows="3"
      placeholder="https://github.com"
    />
    <p class="text-xs text-muted-foreground">
      One per line. The login is only filled on these exact https origins.
    </p>
  </div>
  <p class="text-xs text-muted-foreground" data-testid="website-login-hint">
    Agents sign in with it in the workspace browser without seeing it. Anyone who can use the
    workspace can use its signed-in sessions, and code in the workspace could read what is typed
    into the browser.
  </p>
</template>
