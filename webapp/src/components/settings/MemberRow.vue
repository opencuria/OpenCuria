<!--
  MemberRow — one member: name, address, role and the admin's actions. Admins
  never change their own membership here; another admin does.
-->
<script setup lang="ts">
import { computed } from 'vue'
import { KeyRound, MoreHorizontal, Trash2, UserRound } from '@lucide/vue'
import type { Member, MemberRole } from '@opencuria/client/types/account'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import SettingsRow from './SettingsRow.vue'
import { MEMBER_ROLES, memberRole } from './memberRoles'

const props = defineProps<{ member: Member; self: boolean; busy: boolean }>()
const emit = defineEmits<{
  role: [role: MemberRole]
  resetLink: []
  remove: []
}>()

const name = computed(
  () => [props.member.first_name, props.member.last_name].join(' ').trim() || props.member.email,
)
/** A reset link needs an active account that signs in with a password. */
const canReset = computed(() => props.member.is_active && props.member.has_password)

function chooseRole(value: unknown): void {
  const role = memberRole(value)
  if (role && role !== props.member.role) emit('role', role)
}
</script>

<template>
  <SettingsRow :data-testid="`member-${member.user_id}`">
    <template #icon><UserRound :size="16" /></template>
    <p class="truncate text-sm font-medium text-foreground">{{ name }}</p>
    <p class="truncate text-xs text-muted-foreground">{{ member.email }}</p>
    <template #badges>
      <Badge v-if="self" variant="secondary">You</Badge>
      <Badge v-if="!member.is_active" variant="outline">Deactivated</Badge>
    </template>
    <template #actions>
      <span v-if="self" class="px-2 text-sm text-muted-foreground">{{
        member.role === 'admin' ? 'Admin' : 'Member'
      }}</span>
      <template v-else>
        <Select :model-value="member.role" :disabled="busy" @update:model-value="chooseRole">
          <SelectTrigger
            class="h-8 w-28"
            :aria-label="`Role of ${name}`"
            :data-testid="`member-role-${member.user_id}`"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem v-for="option in MEMBER_ROLES" :key="option.value" :value="option.value">
              {{ option.label }}
            </SelectItem>
          </SelectContent>
        </Select>
        <DropdownMenu>
          <DropdownMenuTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              :disabled="busy"
              :aria-label="`Actions for ${name}`"
              :data-testid="`member-actions-${member.user_id}`"
            >
              <MoreHorizontal />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem
              v-if="canReset"
              :data-testid="`member-reset-link-${member.user_id}`"
              @select="emit('resetLink')"
            >
              <KeyRound />Password reset link
            </DropdownMenuItem>
            <DropdownMenuItem
              variant="destructive"
              :data-testid="`member-remove-${member.user_id}`"
              @select="emit('remove')"
            >
              <Trash2 />Remove from organization
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </template>
    </template>
  </SettingsRow>
</template>
