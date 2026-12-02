/**
 * Authentication Pinia store.
 *
 * Manages JWT tokens, user state, and organization context.
 * Token persistence via browser storage (`@/lib/browserStorage`).
 */

import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

import type { Organization, TokenPair, User } from '@opencuria/client/types/account'
import * as authApi from '@/services/auth.api'
import * as orgApi from '@/services/organizations.api'
import { ApiRequestError } from '@opencuria/client/api'
import { useNotificationStore } from './notifications'
import { STORED, readStored, removeStored, writeStored, type StoredKey } from '@/lib/browserStorage'
import {
  accessToken as storedAccessToken,
  activeOrganizationId as storedOrganizationId,
  clearStoredAuth,
  refreshToken as storedRefreshToken,
  storeTokens,
} from '@/lib/storedSession'
import { clearWorkspaceDrafts } from '@/lib/workspaceDraft'
import { clearQuestionInputCaches } from '@/lib/questionInputCache'
import { notifyProviderCatalogContextChanged } from '@/services/providerCatalog'
import { useEditorStore } from '@/stores/editor'

function loadStoredJson<T>(key: StoredKey): T | null {
  const rawValue = readStored(key)
  if (!rawValue) {
    return null
  }

  try {
    return JSON.parse(rawValue) as T
  } catch {
    removeStored(key)
    return null
  }
}

export const useAuthStore = defineStore('auth', () => {
  // --- State ---
  const accessToken = ref<string | null>(storedAccessToken())
  const refreshToken = ref<string | null>(storedRefreshToken())
  const user = ref<User | null>(loadStoredJson<User>(STORED.user))
  const organizations = ref<Organization[]>(
    loadStoredJson<Organization[]>(STORED.organizations) ?? [],
  )
  const activeOrganizationId = ref<string | null>(storedOrganizationId())
  const loading = ref(false)
  const initialized = ref(false)
  let initializePromise: Promise<void> | null = null

  // --- Getters ---
  const isAuthenticated = computed(() => !!accessToken.value)

  const activeOrganization = computed(
    () => organizations.value.find((o) => o.id === activeOrganizationId.value) ?? null,
  )

  const isAdmin = computed(() => activeOrganization.value?.role === 'admin')

  const hasOrganizations = computed(() => organizations.value.length > 0)

  // --- Internal helpers ---

  function _saveTokens(tokens: TokenPair): void {
    accessToken.value = tokens.access_token
    refreshToken.value = tokens.refresh_token
    storeTokens(tokens)
  }

  function _saveProfile(userData: User | null, organizationData: Organization[]): void {
    user.value = userData
    organizations.value = organizationData

    if (userData) {
      writeStored(STORED.user, JSON.stringify(userData))
    } else {
      removeStored(STORED.user)
    }

    writeStored(STORED.organizations, JSON.stringify(organizationData))
  }

  function _clearAuth(): void {
    useEditorStore().reset()
    clearQuestionInputCaches()
    clearWorkspaceDrafts()
    accessToken.value = null
    refreshToken.value = null
    _saveProfile(null, [])
    activeOrganizationId.value = null
    clearStoredAuth()
  }

  // --- Actions ---

  /** Sign in with a password; resolves `null` on success, else why it failed. */
  async function login(email: string, password: string): Promise<string | null> {
    loading.value = true
    try {
      const tokens = await authApi.login({ email, password })
      _saveTokens(tokens)
      await fetchMe()
      return null
    } catch (e: unknown) {
      return e instanceof Error && e.message ? e.message : 'Login failed. Please try again.'
    } finally {
      loading.value = false
    }
  }

  async function loginWithTokens(tokens: TokenPair): Promise<boolean> {
    const notifications = useNotificationStore()
    loading.value = true
    try {
      _saveTokens(tokens)
      await fetchMe()
      return true
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Login failed'
      notifications.error('Login failed', msg)
      _clearAuth()
      return false
    } finally {
      loading.value = false
    }
  }

  function logout(): void {
    _clearAuth()
  }

  async function refreshAccessToken(): Promise<boolean> {
    if (!refreshToken.value) return false
    try {
      const tokens = await authApi.refresh({ refresh_token: refreshToken.value })
      _saveTokens(tokens)
      return true
    } catch {
      _clearAuth()
      return false
    }
  }

  async function fetchMe(): Promise<void> {
    try {
      const data = await authApi.getMe()
      const userChanged = Boolean(user.value && user.value.id !== data.id)
      if (userChanged) {
        useEditorStore().reset()
        clearWorkspaceDrafts()
        clearQuestionInputCaches()
      }
      const nextUser: User = {
        id: data.id,
        email: data.email,
        first_name: data.first_name,
        last_name: data.last_name,
      }
      _saveProfile(nextUser, data.organizations)

      // Sync token state from browser storage in case api.ts refreshed it
      const storedToken = storedAccessToken()
      if (storedToken && storedToken !== accessToken.value) {
        accessToken.value = storedToken
      }
      const storedRefresh = storedRefreshToken()
      if (storedRefresh && storedRefresh !== refreshToken.value) {
        refreshToken.value = storedRefresh
      }

      // Set active org if not set or invalid
      let organizationChanged = false
      if (
        !activeOrganizationId.value ||
        !data.organizations.find((o) => o.id === activeOrganizationId.value)
      ) {
        const firstOrganization = data.organizations[0]
        if (firstOrganization) {
          organizationChanged = activeOrganizationId.value !== firstOrganization.id
          activeOrganizationId.value = firstOrganization.id
          writeStored(STORED.activeOrganization, firstOrganization.id)
        } else {
          organizationChanged = Boolean(activeOrganizationId.value)
          activeOrganizationId.value = null
          removeStored(STORED.activeOrganization)
        }
      }
      if (organizationChanged) useEditorStore().reset()
      if (userChanged || organizationChanged) notifyProviderCatalogContextChanged()
    } catch (e) {
      // Only clear auth state on confirmed auth failures (401 after failed refresh).
      // api.ts already handles 401 by clearing the stored session and redirecting to /login.
      // For network errors or server errors (5xx), keep tokens so the user stays
      // logged in and can retry — don't force logout on transient failures.
      if (e instanceof ApiRequestError && e.status === 401) {
        _clearAuth()
      }
    }
  }

  function setActiveOrganization(orgId: string): void {
    const changed = Boolean(activeOrganizationId.value && activeOrganizationId.value !== orgId)
    if (changed) {
      clearWorkspaceDrafts()
      useEditorStore().reset()
    }
    activeOrganizationId.value = orgId
    writeStored(STORED.activeOrganization, orgId)
    if (changed) notifyProviderCatalogContextChanged()
  }

  async function createOrganization(name: string): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      const org = await orgApi.createOrganization(name)
      const nextOrganizations = [
        ...organizations.value,
        {
          id: org.id,
          name: org.name,
          slug: org.slug,
          role: org.role,
          created_at: org.created_at,
        },
      ]
      _saveProfile(user.value, nextOrganizations)
      setActiveOrganization(org.id)
      notifications.success('Organization created', `"${org.name}" is ready.`)
      return true
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to create organization'
      notifications.error('Creation failed', msg)
      return false
    }
  }

  /**
   * Returns true if the given JWT access token is expired or will expire
   * within the next 30 seconds (to avoid using a token that expires mid-request).
   */
  function _isTokenExpired(token: string): boolean {
    try {
      const parts = token.split('.')
      if (parts.length !== 3) return true
      const encodedPayload = parts[1]
      if (!encodedPayload) return true
      const payload = JSON.parse(atob(encodedPayload.replace(/-/g, '+').replace(/_/g, '/')))
      const exp = payload.exp
      if (!exp) return false
      return Date.now() / 1000 >= exp - 30
    } catch {
      return true
    }
  }

  /**
   * Initialize auth state on app start.
   * If we have a token, try to fetch the user profile.
   * Proactively refreshes the access token if it is expired or about to expire.
   */
  async function initialize(): Promise<void> {
    if (initialized.value) return
    if (initializePromise) {
      await initializePromise
      return
    }

    initializePromise = (async () => {
      if (accessToken.value) {
        // Proactively refresh if the access token is expired/expiring soon
        if (_isTokenExpired(accessToken.value)) {
          const refreshed = await refreshAccessToken()
          if (!refreshed) {
            // Both tokens are invalid — clear any stale state,
            // the router guard will redirect to /login
            _clearAuth()
            initialized.value = true
            return
          }
        }
        // fetchMe uses whatever token is stored (possibly freshly refreshed)
        await fetchMe()
      }
      initialized.value = true
    })()

    try {
      await initializePromise
    } finally {
      initializePromise = null
    }
  }

  return {
    // State
    accessToken,
    refreshToken,
    user,
    organizations,
    activeOrganizationId,
    loading,
    initialized,
    // Getters
    isAuthenticated,
    activeOrganization,
    isAdmin,
    hasOrganizations,
    // Actions
    login,
    loginWithTokens,
    logout,
    refreshAccessToken,
    fetchMe,
    setActiveOrganization,
    createOrganization,
    initialize,
  }
})
