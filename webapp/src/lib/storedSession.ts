/** The signed-in session as kept in browser storage, shared by the auth store and the transports. */

import type { TokenPair } from '@opencuria/client/types/account'
import { STORED, readStored, removeStored, writeStored } from '@/lib/browserStorage'

export function accessToken(): string | null {
  return readStored(STORED.accessToken)
}

export function refreshToken(): string | null {
  return readStored(STORED.refreshToken)
}

export function activeOrganizationId(): string | null {
  return readStored(STORED.activeOrganization)
}

/** ID of the stored user, or an empty string when none or unreadable. */
export function storedUserId(): string {
  try {
    const user = JSON.parse(readStored(STORED.user) ?? 'null') as {
      id?: string | number
    } | null
    return user?.id == null ? '' : String(user.id)
  } catch {
    return ''
  }
}

export function storeTokens(tokens: TokenPair): void {
  writeStored(STORED.accessToken, tokens.access_token)
  writeStored(STORED.refreshToken, tokens.refresh_token)
}

/** Forget the whole stored session (tokens, organization, profile). */
export function clearStoredAuth(): void {
  for (const stored of [
    STORED.accessToken,
    STORED.refreshToken,
    STORED.activeOrganization,
    STORED.user,
    STORED.organizations,
  ]) {
    removeStored(stored)
  }
}
