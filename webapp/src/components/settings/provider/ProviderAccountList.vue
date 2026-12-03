<script setup lang="ts">
/** The provider's accounts: which one new responses use, and entry points to manage them. */
import { Button } from '@/components/ui/button'
import type { ProviderAccount } from '@opencuria/chat-core/providerAccounts'

defineProps<{
  accounts: ProviderAccount[]
  saving: boolean
}>()

const emit = defineEmits<{
  /** null stops using any account. */
  use: [accountId: string | null]
  edit: [account: ProviderAccount]
  add: []
}>()
</script>

<template>
  <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
    <div v-for="account in accounts" :key="account.id" class="flex items-center gap-3 px-3 py-3">
      <div class="min-w-0 flex-1">
        <p class="truncate text-sm font-medium">{{ account.label }}</p>
        <p class="text-xs text-muted-foreground">
          {{ account.scope === 'organization' ? 'Organization shared' : 'Personal' }}
          <span v-if="!account.connected"> · Not connected</span>
        </p>
      </div>
      <span v-if="account.is_active" class="text-xs font-medium text-success">Active</span>
      <Button
        v-else
        size="sm"
        variant="outline"
        :disabled="saving || !account.connected"
        @click="emit('use', account.id)"
        >Use</Button
      >
      <Button
        v-if="account.can_manage"
        size="sm"
        variant="ghost"
        :data-testid="`edit-account-${account.id}`"
        @click="emit('edit', account)"
        >Edit</Button
      >
    </div>
    <div v-if="!accounts.length" class="px-3 py-5 text-center text-sm text-muted-foreground">
      No accounts yet.
    </div>
  </div>
  <Button
    v-if="accounts.length"
    size="sm"
    variant="ghost"
    class="w-full"
    :disabled="saving || !accounts.some((account) => account.is_active)"
    data-testid="select-no-account"
    @click="emit('use', null)"
    >Use no account</Button
  >
  <Button class="w-full" :disabled="saving" data-testid="add-provider-account" @click="emit('add')"
    >Add account</Button
  >
</template>
