import { vi } from 'vitest'

import type { Credential } from '@opencuria/client/types/credentials'
import type { CredentialService } from '@opencuria/chat-core/plugins'

/*
 * Store doubles of the PluginEditorDialog tests. Each test file mocks
 * `@/stores/plugins`, `@/stores/auth` and `@/stores/credentials` with this
 * module, because vi.mock is hoisted per file.
 */

export const pluginStoreMock = {
  createPlugin: vi.fn(),
  updatePlugin: vi.fn(),
  lastError: null as string | null,
}

export const authMock = { isAdmin: false, activeOrganizationId: 'org-1' }

export const credentialStoreMock = {
  credentials: [] as Credential[],
  servicesLoaded: true,
  servicesError: null,
  services: [] as CredentialService[],
  loading: false,
  error: null,
  fetchCredentials: vi.fn(),
  fetchServices: vi.fn(),
}

export const usePluginStore = () => pluginStoreMock
export const useAuthStore = () => authMock
export const useCredentialStore = () => credentialStoreMock
