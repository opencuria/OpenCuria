<!--
  InviteMemberDialog — invite an email address as admin or member. The new
  link is handed to the parent, which shows it once.
-->
<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { computed, ref, watch } from 'vue'
import type { IssuedInvitation, MemberRole } from '@opencuria/client/types/account'
import FormDialog from '@/components/common/FormDialog.vue'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { inviteMember } from '@/services/organizations.api'
import { MEMBER_ROLES, memberRole } from './memberRoles'

const props = defineProps<{ organizationId: string; emailEnabled: boolean }>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ invited: [invitation: IssuedInvitation] }>()

const email = ref('')
const role = ref<MemberRole>('member')
const saving = ref(false)
const error = ref<string | null>(null)

const description = computed(() =>
  props.emailEnabled
    ? 'They get an email with a link to join. You can copy the link as well.'
    : 'Copy the link and send it to them. It works for 7 days.',
)

watch(open, (isOpen) => {
  if (!isOpen) return
  email.value = ''
  role.value = 'member'
  error.value = null
})

function chooseRole(value: unknown): void {
  role.value = memberRole(value) ?? role.value
}

async function submit(): Promise<void> {
  const address = email.value.trim()
  if (!address) return
  saving.value = true
  error.value = null
  try {
    const invitation = await inviteMember(props.organizationId, {
      email: address,
      role: role.value,
    })
    open.value = false
    emit('invited', invitation)
  } catch (e: unknown) {
    error.value = errorMessage(e, 'Failed to invite')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <FormDialog
    v-model:open="open"
    title="Invite someone"
    :description="description"
    form-id="invite-member-form"
    :saving="saving"
    :can-submit="email.trim().length > 0"
    submit-label="Invite"
    :error="error"
    test-id="invite-member"
    @submit="submit"
  >
    <div class="space-y-2">
      <Label for="invite-member-email">Email</Label>
      <Input
        id="invite-member-email"
        v-model="email"
        type="email"
        autocomplete="off"
        placeholder="name@example.com"
        data-testid="invite-member-email"
      />
    </div>
    <div class="space-y-2">
      <Label for="invite-member-role">Role</Label>
      <Select :model-value="role" @update:model-value="chooseRole">
        <SelectTrigger id="invite-member-role" class="w-full" data-testid="invite-member-role">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="option in MEMBER_ROLES" :key="option.value" :value="option.value">
            {{ option.label }}
          </SelectItem>
        </SelectContent>
      </Select>
      <p class="text-xs text-muted-foreground">
        {{ MEMBER_ROLES.find((option) => option.value === role)?.description }}
      </p>
    </div>
  </FormDialog>
</template>
