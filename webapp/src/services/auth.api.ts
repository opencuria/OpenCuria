/** Authentication, account and API-key REST API service. */

import { createAccountApi, createApiKeysApi } from '@opencuria/client/settings'
import type {
  AuthProviders,
  AuthUser,
  LoginInput,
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
