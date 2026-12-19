/** Authentication, account and API-key REST API service. */

import { createAccountApi, createApiKeysApi } from '@opencuria/client/settings'
import type {
  AuthProviders,
  AuthUser,
  LoginInput,
  PasswordResetAccount,
  PasswordResetInput,
  RefreshInput,
  SsoCallbackInput,
  TokenPair,
} from '@opencuria/client/types/account'
import { get, getApiClient, post } from './api'

export function login(data: LoginInput): Promise<TokenPair> {
  return post('/auth/login/', { body: data })
}

export function refresh(data: RefreshInput): Promise<TokenPair> {
  return post('/auth/refresh/', { body: data })
}

export function getAuthProviders(): Promise<AuthProviders> {
  return get('/auth/providers/')
}

export function exchangeSsoCode(data: SsoCallbackInput): Promise<TokenPair> {
  return post('/auth/sso/callback/', { body: data })
}

export function getMe(): Promise<AuthUser> {
  return get('/auth/me/')
}

export const {
  updateProfile,
  changePassword,
  sessions: listSessions,
  endSession,
  endAllSessions,
  logout,
} = createAccountApi(getApiClient)

export const {
  list: listApiKeys,
  create: createApiKey,
  updatePermissions: updateApiKey,
  revoke: deleteApiKey,
  permissions: listApiKeyPermissions,
} = createApiKeysApi(getApiClient)

/** Email a reset link if the address has an account; the answer never tells. */
export async function forgotPassword(email: string): Promise<void> {
  await post('/auth/password/forgot/', { body: { email } })
}

/** The account a reset link still works for. */
export function checkPasswordReset(token: string): Promise<PasswordResetAccount> {
  return post('/auth/password/reset/check/', { body: { token } })
}

/** Set a new password through a reset link; every device is signed out. */
export function resetPassword(input: PasswordResetInput): Promise<PasswordResetAccount> {
  return post('/auth/password/reset/', { body: input })
}
