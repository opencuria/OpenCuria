/** Credential Pinia store: service catalog and real credentials. */

import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

import type {
  Credential,
  CredentialCreateInput,
  CredentialUpdateInput,
  CredentialUsage,
} from '@opencuria/client/types/credentials'
import type { CredentialService } from '@opencuria/chat-core/plugins'
import * as credentialsApi from '@/services/credentials.api'
import { useAuthStore } from './auth'
import { useNotificationStore } from './notifications'

/** Credentials and the service catalog of the active organization. */
function createCredentialCatalog() {
  const credentials = ref<Credential[]>([])
  const services = ref<CredentialService[]>([])
  const servicesLoaded = ref(false)
  const loading = ref(false)
  const error = ref<string | null>(null)
  const servicesError = ref<string | null>(null)
  const requests = { credentials: 0, services: 0 }

  watch(
    () => useAuthStore().activeOrganizationId,
    () => {
      requests.credentials += 1
      requests.services += 1
      credentials.value = []
      services.value = []
      servicesLoaded.value = false
      error.value = null
      servicesError.value = null
      loading.value = false
    },
  )

  async function fetchCredentials(): Promise<void> {
    const authStore = useAuthStore()
    const organizationId = authStore.activeOrganizationId
    const requestId = ++requests.credentials
    const current = () =>
      authStore.activeOrganizationId === organizationId && requestId === requests.credentials
    loading.value = true
    error.value = null
    try {
      const result = await credentialsApi.listCredentials()
      if (current()) credentials.value = result
    } catch (e: unknown) {
      if (current()) error.value = e instanceof Error ? e.message : 'Failed to load credentials'
    } finally {
      if (requestId === requests.credentials) loading.value = false
    }
  }

  async function fetchServices(): Promise<void> {
    const authStore = useAuthStore()
    const organizationId = authStore.activeOrganizationId
    const requestId = ++requests.services
    const current = () =>
      authStore.activeOrganizationId === organizationId && requestId === requests.services
    try {
      const result = await credentialsApi.listCredentialServices()
      if (!current()) return
      services.value = result
      servicesLoaded.value = true
      servicesError.value = null
    } catch (e: unknown) {
      if (!current()) return
      servicesLoaded.value = true
      servicesError.value = e instanceof Error ? e.message : 'Failed to load credential services'
    }
  }

  return {
    credentials,
    services,
    loading,
    error,
    servicesError,
    servicesLoaded,
    fetchCredentials,
    fetchServices,
  }
}

type CredentialCatalog = ReturnType<typeof createCredentialCatalog>

/** Create, update and delete credentials; each reports its outcome as a toast and reloads the list. */
function createCredentialEdits(catalog: CredentialCatalog) {
  async function createCredential(data: CredentialCreateInput): Promise<boolean> {
    try {
      await credentialsApi.createCredential(data)
      useNotificationStore().success('Credential created', 'The credential has been saved.')
      await catalog.fetchCredentials()
      return true
    } catch (e: unknown) {
      useNotificationStore().error(
        'Creation failed',
        e instanceof Error ? e.message : 'Failed to create credential',
      )
      return false
    }
  }

  async function updateCredential(
    id: string,
    data: CredentialUpdateInput,
    options: { silent?: boolean } = {},
  ): Promise<boolean> {
    try {
      await credentialsApi.updateCredential(id, data)
      if (!options.silent)
        useNotificationStore().success('Credential updated', 'The credential has been updated.')
      await catalog.fetchCredentials()
      return true
    } catch (e: unknown) {
      if (!options.silent)
        useNotificationStore().error(
          'Update failed',
          e instanceof Error ? e.message : 'Failed to update credential',
        )
      return false
    }
  }

  async function deleteCredential(id: string): Promise<boolean> {
    try {
      await credentialsApi.deleteCredential(id)
      useNotificationStore().success('Credential deleted', 'The credential has been removed.')
      await catalog.fetchCredentials()
      return true
    } catch (e: unknown) {
      useNotificationStore().error(
        'Deletion failed',
        e instanceof Error ? e.message : 'Failed to delete credential',
      )
      return false
    }
  }

  async function getPublicKey(credentialId: string): Promise<string | null> {
    try {
      return (await credentialsApi.getPublicKey(credentialId)).public_key
    } catch (e: unknown) {
      useNotificationStore().error(
        'Error',
        e instanceof Error ? e.message : 'Failed to load public key',
      )
      return null
    }
  }

  async function getUsage(credentialId: string): Promise<CredentialUsage[] | null> {
    try {
      return await credentialsApi.getCredentialUsage(credentialId)
    } catch (e: unknown) {
      useNotificationStore().error('Error', e instanceof Error ? e.message : 'Failed to load usage')
      return null
    }
  }

  return { createCredential, updateCredential, deleteCredential, getPublicKey, getUsage }
}

/** OAuth grants: connecting and reconnecting leave the app for the provider's authorization page. */
function createOAuthActions(catalog: CredentialCatalog) {
  async function connectOAuthService(
    serviceId: string,
    name: string | undefined,
    organizationCredential: boolean,
  ): Promise<boolean> {
    try {
      const service = catalog.services.value.find((entry) => entry.id === serviceId)
      if (!service || !service.is_active || service.credential_type !== 'mcp_oauth') {
        throw new Error(
          service
            ? `${service.name} is inactive or is not an OAuth service.`
            : 'Credential service is unavailable in this organization.',
        )
      }
      const result = await credentialsApi.connectOAuthService(serviceId, {
        name: name ?? '',
        organization_credential: organizationCredential,
      })
      window.location.assign(validateAuthorizationUrl(result.authorization_url))
      return true
    } catch (e: unknown) {
      useNotificationStore().error(
        'OAuth connection failed',
        e instanceof Error ? e.message : 'Could not start OAuth connection.',
      )
      return false
    }
  }

  async function reconnectOAuthCredential(credentialId: string, name?: string): Promise<boolean> {
    try {
      const result = await credentialsApi.reconnectOAuthCredential(credentialId, name)
      window.location.assign(validateAuthorizationUrl(result.authorization_url))
      return true
    } catch (e: unknown) {
      useNotificationStore().error(
        'OAuth reconnection failed',
        e instanceof Error ? e.message : 'Could not reconnect OAuth credential.',
      )
      return false
    }
  }

  async function disconnectOAuthCredential(credentialId: string): Promise<boolean> {
    try {
      await credentialsApi.disconnectOAuthCredential(credentialId)
      await catalog.fetchCredentials()
      useNotificationStore().success(
        'OAuth disconnected',
        'The grant was disconnected. Workspace attachments are preserved.',
      )
      return true
    } catch (e: unknown) {
      useNotificationStore().error(
        'Disconnect failed',
        e instanceof Error ? e.message : 'Could not disconnect OAuth credential.',
      )
      return false
    }
  }

  return { connectOAuthService, reconnectOAuthCredential, disconnectOAuthCredential }
}

export const useCredentialStore = defineStore('credentials', () => {
  const catalog = createCredentialCatalog()
  return { ...catalog, ...createCredentialEdits(catalog), ...createOAuthActions(catalog) }
})

/** OAuth authorization redirects are credential-free HTTPS URLs only. */
function validateAuthorizationUrl(value: string): string {
  const url = new URL(value)
  if (url.protocol !== 'https:' || !url.hostname || url.username || url.password) {
    throw new Error('The OAuth provider returned an unsafe authorization URL.')
  }
  return url.toString()
}
