/** Invitation links: check one, then join with an existing or a new account. */
import type {
  InvitationAccepted,
  InvitationPreview,
  InvitationRegisterInput,
  TokenPair,
} from '@opencuria/client/types/account'
import { post } from './api'

/** What a link offers; rejects with code `link_invalid` when it no longer works. */
export function previewInvitation(token: string): Promise<InvitationPreview> {
  return post('/invitations/preview/', { body: { token } })
}

/** Create the invited account, join and receive its tokens. */
export function registerInvitation(input: InvitationRegisterInput): Promise<TokenPair> {
  return post('/invitations/register/', { body: input })
}

/** Join with the signed-in account. */
export function acceptInvitation(token: string): Promise<InvitationAccepted> {
  return post('/invitations/accept/', { body: { token } })
}
