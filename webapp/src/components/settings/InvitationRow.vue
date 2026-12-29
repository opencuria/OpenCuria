<!--
  InvitationRow — one open invitation: address, role, inviter and when it
  expires, with a new link and revoking at hand.
-->
<script setup lang="ts">
import { computed } from 'vue'
import { Mail, RotateCw, X } from '@lucide/vue'
import type { Invitation } from '@opencuria/client/types/account'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { formatDate } from '@/lib/utils'
import SettingsRow from './SettingsRow.vue'

const props = defineProps<{ invitation: Invitation; busy: boolean; emailEnabled: boolean }>()
const emit = defineEmits<{ resend: []; revoke: [] }>()

const details = computed(() => {
  const role = props.invitation.role === 'admin' ? 'Admin' : 'Member'
  const by = props.invitation.invited_by ? ` · invited by ${props.invitation.invited_by}` : ''
  const until = props.invitation.expired
    ? ''
    : ` · until ${formatDate(props.invitation.expires_at)}`
  return `${role}${by}${until}`
})
</script>

<template>
  <SettingsRow :data-testid="`invitation-${invitation.id}`">
    <template #icon><Mail :size="16" /></template>
    <p class="truncate text-sm font-medium text-foreground">{{ invitation.email }}</p>
    <p class="truncate text-xs text-muted-foreground">{{ details }}</p>
    <template #badges>
      <Badge v-if="invitation.expired" variant="outline">Expired</Badge>
    </template>
    <template #actions>
      <Button
        variant="ghost"
        size="sm"
        :disabled="busy"
        :data-testid="`invitation-resend-${invitation.id}`"
        @click="emit('resend')"
      >
        <RotateCw />{{ emailEnabled ? 'Resend' : 'New link' }}
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        :disabled="busy"
        :aria-label="`Revoke the invitation of ${invitation.email}`"
        :data-testid="`invitation-revoke-${invitation.id}`"
        @click="emit('revoke')"
      >
        <X />
      </Button>
    </template>
  </SettingsRow>
</template>
