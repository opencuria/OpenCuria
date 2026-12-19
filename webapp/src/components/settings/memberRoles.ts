/** The roles of an organization's members, as the members settings offer them. */
import type { MemberRole } from '@opencuria/client/types/account'

export interface MemberRoleOption {
  value: MemberRole
  label: string
  description: string
}

export const MEMBER_ROLES: readonly MemberRoleOption[] = [
  {
    value: 'member',
    label: 'Member',
    description: 'Works with workspaces and chats.',
  },
  {
    value: 'admin',
    label: 'Admin',
    description: 'Also manages members, runners, providers and organization settings.',
  },
]

/** The role a select reported, or undefined for anything else. */
export function memberRole(value: unknown): MemberRole | undefined {
  return MEMBER_ROLES.find((option) => option.value === value)?.value
}
