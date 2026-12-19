<!--
  MembersPanel — the organization's members and open invitations (admins only).
  Admins invite by email, change roles, remove members and hand out password
  reset links. Links are shown once: OpenCuria stores only their hashes.
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { UserPlus } from '@lucide/vue'
import type {
  Invitation,
  IssuedInvitation,
  Member,
  MemberRole,
} from '@opencuria/client/types/account'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import { Button } from '@/components/ui/button'
import { getAuthProviders } from '@/services/auth.api'
import {
  changeMemberRole,
  createPasswordResetLink,
  listInvitations,
  listMembers,
  removeMember,
  resendInvitation,
  revokeInvitation,
} from '@/services/organizations.api'
import { useAuthStore } from '@/stores/auth'
import { useNotificationStore } from '@/stores/notifications'
import InvitationRow from './InvitationRow.vue'
import InviteMemberDialog from './InviteMemberDialog.vue'
import MemberLinkDialog from './MemberLinkDialog.vue'
import MemberRow from './MemberRow.vue'
import SettingsLoadState from './SettingsLoadState.vue'
import SettingsSection from './SettingsSection.vue'

/** A link shown once, with what it is for. */
interface ShownLink {
  url: string
  title: string
  description: string
}

const authStore = useAuthStore()
const notifications = useNotificationStore()
const organizationId = authStore.activeOrganizationId ?? ''

const members = ref<Member[]>([])
const invitations = ref<Invitation[]>([])
const emailEnabled = ref(false)
const loading = ref(true)
const error = ref<string | null>(null)
const busy = ref(false)
const inviting = ref(false)
const link = ref<ShownLink | null>(null)
const removing = ref<Member | null>(null)
const revoking = ref<Invitation | null>(null)

const removeOpen = computed({
  get: () => removing.value !== null,
  set: (open: boolean) => {
    if (!open) removing.value = null
  },
})
const revokeOpen = computed({
  get: () => revoking.value !== null,
  set: (open: boolean) => {
    if (!open) revoking.value = null
  },
})

function message(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback
}

function nameOf(member: Member): string {
  return [member.first_name, member.last_name].join(' ').trim() || member.email
}

async function load(): Promise<void> {
  try {
    const [memberList, invitationList, providers] = await Promise.all([
      listMembers(organizationId),
      listInvitations(organizationId),
      getAuthProviders(),
    ])
    members.value = memberList
    invitations.value = invitationList
    emailEnabled.value = providers.email_enabled
  } catch (e: unknown) {
    error.value = message(e, 'Failed to load members')
  } finally {
    loading.value = false
  }
}

/** Run one change at a time; failures are reported, the lists stay as they were. */
async function act(failure: string, change: () => Promise<void>): Promise<void> {
  busy.value = true
  try {
    await change()
  } catch (e: unknown) {
    notifications.error(failure, message(e, 'Please try again.'))
  } finally {
    busy.value = false
  }
}

function showInvitation(issued: IssuedInvitation): void {
  const { url, email_sent: sent, ...invitation } = issued
  invitations.value = [invitation, ...invitations.value.filter((i) => i.id !== invitation.id)]
  link.value = {
    url,
    title: sent ? `Invitation sent to ${invitation.email}` : `Invitation for ${invitation.email}`,
    description: sent
      ? 'They got an email with this link. It works for 7 days, only for their address.'
      : 'Send them this link. It works for 7 days, only for their address, and is shown only now.',
  }
}

function setRole(member: Member, role: MemberRole): Promise<void> {
  return act('Failed to change the role', async () => {
    const updated = await changeMemberRole(organizationId, member.user_id, role)
    members.value = members.value.map((m) => (m.user_id === updated.user_id ? updated : m))
  })
}

function resetLink(member: Member): Promise<void> {
  return act('Failed to create a reset link', async () => {
    const created = await createPasswordResetLink(organizationId, member.user_id)
    link.value = {
      url: created.url,
      title: `Password reset link for ${nameOf(member)}`,
      description:
        'Send this link to them. It works once, for one day, and signs them out on every device.',
    }
  })
}

function remove(member: Member): Promise<void> {
  return act('Failed to remove the member', async () => {
    await removeMember(organizationId, member.user_id)
    members.value = members.value.filter((m) => m.user_id !== member.user_id)
  })
}

function resend(invitation: Invitation): Promise<void> {
  return act('Failed to renew the invitation', async () => {
    showInvitation(await resendInvitation(organizationId, invitation.id))
  })
}

function revoke(invitation: Invitation): Promise<void> {
  return act('Failed to revoke the invitation', async () => {
    await revokeInvitation(organizationId, invitation.id)
    invitations.value = invitations.value.filter((i) => i.id !== invitation.id)
  })
}

onMounted(() => void load())
</script>

<template>
  <div class="space-y-8">
    <SettingsSection
      title="Members"
      description="Everyone in this organization. Admins manage members and organization settings."
    >
      <template #actions>
        <Button size="sm" :disabled="loading" data-testid="invite-member" @click="inviting = true">
          <UserPlus />Invite
        </Button>
      </template>
      <SettingsLoadState :loading="loading" :error="error">
        <div
          class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
          data-testid="members-list"
        >
          <MemberRow
            v-for="member in members"
            :key="member.user_id"
            :member="member"
            :self="member.user_id === authStore.user?.id"
            :busy="busy"
            @role="(role) => setRole(member, role)"
            @reset-link="resetLink(member)"
            @remove="removing = member"
          />
        </div>
      </SettingsLoadState>
    </SettingsSection>

    <SettingsSection
      v-if="!loading && !error && invitations.length > 0"
      title="Invitations"
      description="Open invitations. A new link replaces the old one and works for 7 days."
    >
      <div
        class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
        data-testid="invitations-list"
      >
        <InvitationRow
          v-for="invitation in invitations"
          :key="invitation.id"
          :invitation="invitation"
          :busy="busy"
          :email-enabled="emailEnabled"
          @resend="resend(invitation)"
          @revoke="revoking = invitation"
        />
      </div>
    </SettingsSection>

    <InviteMemberDialog
      v-model:open="inviting"
      :organization-id="organizationId"
      :email-enabled="emailEnabled"
      @invited="showInvitation"
    />
    <MemberLinkDialog
      :url="link?.url ?? null"
      :title="link?.title ?? ''"
      :description="link?.description ?? ''"
      @close="link = null"
    />
    <ConfirmDialog
      v-model:open="removeOpen"
      :title="`Remove ${removing ? nameOf(removing) : ''}?`"
      description="They lose access to this organization at once. Their account and their workspaces stay; invite them again to give access back."
      confirm-label="Remove"
      test-id="member-remove"
      @confirm="removing && remove(removing)"
    />
    <ConfirmDialog
      v-model:open="revokeOpen"
      :title="`Revoke the invitation of ${revoking?.email ?? ''}?`"
      description="Its link stops working."
      confirm-label="Revoke"
      test-id="invitation-revoke"
      @confirm="revoking && revoke(revoking)"
    />
  </div>
</template>
