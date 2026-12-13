<script setup lang="ts">
/** Claude Agent sign-in: an Anthropic API token or a subscription token. */
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import type { ProviderAccountForm } from '@opencuria/chat-core/providerAccounts'

defineProps<{
  /** A token of this kind is saved and a blank field keeps it. */
  keepsToken: boolean
}>()

const authType = defineModel<ProviderAccountForm['claudeAuthType']>('authType', { required: true })
const token = defineModel<string>('token', { required: true })
</script>

<template>
  <div class="space-y-2">
    <Label for="claude-auth-type">Anthropic authentication</Label
    ><Tabs v-model="authType"
      ><TabsList class="grid w-full grid-cols-2"
        ><TabsTrigger value="api_token">API token</TabsTrigger
        ><TabsTrigger value="subscription_token">Subscription token</TabsTrigger></TabsList
      ></Tabs
    >
  </div>
  <div class="space-y-2">
    <Label for="claude-token">{{
      authType === 'api_token' ? 'Anthropic API token' : 'Anthropic subscription token'
    }}</Label
    ><Input
      id="claude-token"
      v-model="token"
      type="password"
      autocomplete="off"
      :placeholder="
        keepsToken ? 'Leave blank to keep existing token' : 'Paste your Anthropic token'
      "
    />
    <p class="text-xs text-muted-foreground">Token usage follows Anthropic's terms.</p>
  </div>
</template>
