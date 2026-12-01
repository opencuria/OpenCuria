/** Browser storage of the signed-in session, shared by the auth store and the transports. */

import type { TokenPair } from '@/types'

export const AUTH_KEYS = {
  accessToken: 'opencuria:access-token',
  refreshToken: 'opencuria:refresh-token',
  activeOrganization: 'opencuria:active-org',
  user: 'opencuria:user',
  organizations: 'opencuria:organizations',
  /** OAuth `state` of a pending SSO login, kept in sessionStorage. */
  ssoState: 'opencuria:sso-state',
} as const

export function accessToken(): string | null {
  return localStorage.getItem(AUTH_KEYS.accessToken)
}

export function refreshToken(): string | null {
  return localStorage.getItem(AUTH_KEYS.refreshToken)
}

export function activeOrganizationId(): string | null {
  return localStorage.getItem(AUTH_KEYS.activeOrganization)
}

/** ID of the stored user, or an empty string when none or unreadable. */
export function storedUserId(): string {
  try {
    const user = JSON.parse(localStorage.getItem(AUTH_KEYS.user) ?? 'null') as {
      id?: string | number
    } | null
    return user?.id == null ? '' : String(user.id)
  } catch {
    return ''
  }
}

export function storeTokens(tokens: TokenPair): void {
  localStorage.setItem(AUTH_KEYS.accessToken, tokens.access_token)
  localStorage.setItem(AUTH_KEYS.refreshToken, tokens.refresh_token)
}

/** Forget the whole stored session (tokens, organization, profile). */
export function clearStoredAuth(): void {
  for (const key of [
    AUTH_KEYS.accessToken,
    AUTH_KEYS.refreshToken,
    AUTH_KEYS.activeOrganization,
    AUTH_KEYS.user,
    AUTH_KEYS.organizations,
  ]) {
    localStorage.removeItem(key)
  }
}
