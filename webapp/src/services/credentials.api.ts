/** Credentials and service REST APIs, including service-scoped OAuth actions. */

import { createCredentialServicesApi, createCredentialsApi } from '@opencuria/client/settings'
import type { OAuthConnectResult } from '@opencuria/client/types/credentials'
import { getApiClient } from './api'

export const {
  list: listCredentials,
  create: createCredential,
  update: updateCredential,
  delete: deleteCredential,
  publicKey: getPublicKey,
  usage: getCredentialUsage,
  disconnectOAuth: disconnectOAuthCredential,
  listServices: listCredentialServices,
} = createCredentialsApi(getApiClient)

export const {
  list: listOrganizationCredentialServices,
  create: createOrganizationCredentialService,
  setActive: toggleOrganizationCredentialService,
} = createCredentialServicesApi(getApiClient)

// Starting an OAuth flow sets its callback cookie, so these include credentials.

export function connectOAuthService(
  serviceId: string,
  data: { name?: string; organization_credential: boolean },
): Promise<OAuthConnectResult> {
  return getApiClient().post('/credential-services/{service_id}/oauth/connect/', {
    path: { service_id: serviceId },
    body: data,
    credentials: 'include',
  })
}

export function reconnectOAuthCredential(
  credentialId: string,
  name?: string,
): Promise<OAuthConnectResult> {
  return getApiClient().post('/credentials/{credential_id}/oauth/reconnect/', {
    path: { credential_id: credentialId },
    body: name === undefined ? {} : { name },
    credentials: 'include',
  })
}
