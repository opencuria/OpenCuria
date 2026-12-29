/**
 * Authentication Pinia store.
 *
 * Manages JWT tokens, user state, and organization context.
 * Token persistence via browser storage (`@/lib/browserStorage`).
 */

import { errorMessage } from '@opencuria/client/failures'
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

import type {
  AuthUser,
  Organization,
  PasswordChangeInput,
  ProfileUpdateInput,
  TokenPair,
  User,
} from '@opencuria/client/types/account'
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
import { clearChatDrafts } from '@/lib/chatDrafts'
import { clearWorkspaceDrafts } from '@/lib/workspaceDraft'
import { clearQuestionInputCaches } from '@/lib/questionInputCache'
import { clearRecentModels } from '@/services/recentModels'
import { notifyProviderCatalogContextChanged } from '@/services/providerCatalog'
import { useEditorStore } from '@/stores/editor'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { isRecord } from '@opencuria/chat-core/records'

/** Bound on the server logout, so signing out never waits long for an unreachable server. */
const LOGOUT_TIMEOUT_MS = 3000
/** Longest look at an empty page while the server does not send the profile. */
const PROFILE_WAIT_MS = 1500

function isStoredUser(value: unknown): value is User {
  return (
    isRecord(value) &&
    typeof value['id'] === 'number' &&
    ['email', 'first_name', 'last_name'].every((field) => typeof value[field] === 'string') &&
    ['is_instance_admin', 'has_password'].every((field) => typeof value[field] === 'boolean')
  )
}

function isStoredOrganization(value: unknown): value is Organization {
  return (
    isRecord(value) &&
    ['id', 'name', 'slug', 'role', 'created_at'].every((field) => typeof value[field] === 'string')
  )
}

function isStoredOrganizationList(value: unknown): value is Organization[] {
  return Array.isArray(value) && value.every(isStoredOrganization)
}

/** The stored profile value if it has the expected shape; a corrupt one is removed. */
function loadStoredProfile<T>(key: StoredKey, valid: (value: unknown) => value is T): T | null {
  const rawValue = readStored(key)
  if (!rawValue) return null
  try {
    const value: unknown = JSON.parse(rawValue)
    if (valid(value)) return value
  } catch {
    // Unparsable: removed below like a value of the wrong shape.
  }
  removeStored(key)
  return null
}

/**
 * True if the JWT access token is expired or expires within 30 seconds (so it
 * does not expire mid-request); unreadable tokens count as expired.
 */
function isTokenExpired(token: string): boolean {
  try {
    const parts = token.split('.')
    if (parts.length !== 3) return true
    const encodedPayload = parts[1]
    if (!encodedPayload) return true
    const payload: unknown = JSON.parse(atob(encodedPayload.replace(/-/g, '+').replace(/_/g, '/')))
    if (payload === null) return true
    const exp = isRecord(payload) ? payload['exp'] : undefined
    if (!exp) return false
    return Date.now() / 1000 >= Number(exp) - 30
  } catch {
    return true
  }
}

/** The stored part of a profile response: the user without their organizations. */
function profileOf(data: AuthUser): User {
  const { id, email, first_name, last_name, is_instance_admin, has_password } = data
  return { id, email, first_name, last_name, is_instance_admin, has_password }
}

/** Data that belongs to one session: editor tabs, workspace drafts, unsent answers. */
function forgetSessionData(): void {
  useEditorStore().reset()
  clearWorkspaceDrafts()
  clearQuestionInputCaches()
  clearRecentModels()
}

/** What the user wrote and has not sent: no other user of this tab may see it. */
function forgetUnsentTexts(): void {
  clearChatDrafts()
  useUnsentMessageStore().clear()
}

/** Tokens, profile and active organization, mirrored to browser storage. */
function createSessionState() {
  const accessToken = ref<string | null>(storedAccessToken())
  const refreshToken = ref<string | null>(storedRefreshToken())
  const user = ref<User | null>(loadStoredProfile(STORED.user, isStoredUser))
  const organizations = ref<Organization[]>(
    loadStoredProfile(STORED.organizations, isStoredOrganizationList) ?? [],
  )
  const activeOrganizationId = ref<string | null>(storedOrganizationId())

  function saveTokens(tokens: TokenPair): void {
    accessToken.value = tokens.access_token
    refreshToken.value = tokens.refresh_token
    storeTokens(tokens)
  }

  /** Take over tokens the API client refreshed in browser storage meanwhile. */
  function syncStoredTokens(): void {
    const storedToken = storedAccessToken()
    if (storedToken && storedToken !== accessToken.value) accessToken.value = storedToken
    const storedRefresh = storedRefreshToken()
    if (storedRefresh && storedRefresh !== refreshToken.value) refreshToken.value = storedRefresh
  }

  function saveProfile(userData: User | null, organizationData: Organization[]): void {
    user.value = userData
    organizations.value = organizationData
    if (userData) writeStored(STORED.user, JSON.stringify(userData))
    else removeStored(STORED.user)
    writeStored(STORED.organizations, JSON.stringify(organizationData))
  }

  function storeActiveOrganization(orgId: string | null): void {
    activeOrganizationId.value = orgId
    if (orgId === null) removeStored(STORED.activeOrganization)
    else writeStored(STORED.activeOrganization, orgId)
  }

  /** Unsent texts stay: after an expired session the same user goes on with them. */
  function clearAuth(): void {
    forgetSessionData()
    accessToken.value = null
    refreshToken.value = null
    saveProfile(null, [])
    activeOrganizationId.value = null
    clearStoredAuth()
  }

  return {
    accessToken,
    refreshToken,
    user,
    organizations,
    activeOrganizationId,
    saveTokens,
    syncStoredTokens,
    saveProfile,
    storeActiveOrganization,
    clearAuth,
  }
}

type SessionState = ReturnType<typeof createSessionState>

/** Load the signed-in user's profile and keep the active organization one of theirs. */
function createProfileSync(session: SessionState) {
  const { user, activeOrganizationId } = session

  /** Pick the first organization when none or a foreign one is active; true if it changed. */
  function ensureActiveOrganization(organizations: Organization[]): boolean {
    const current = activeOrganizationId.value
    if (current && organizations.some((o) => o.id === current)) return false
    const first = organizations[0]
    session.storeActiveOrganization(first ? first.id : null)
    return first ? current !== first.id : Boolean(current)
  }

  /** From now on the tab is `userId`'s; true if it kept data of another user, now gone. */
  function takeOverTab(userId: number): boolean {
    const lastUserId = readStored(STORED.tabUser) ?? user.value?.id ?? userId
    writeStored(STORED.tabUser, String(userId))
    if (String(lastUserId) === String(userId)) return false
    forgetSessionData()
    forgetUnsentTexts()
    return true
  }

  async function fetchMe(): Promise<void> {
    try {
      const data = await authApi.getMe()
      const userChanged = takeOverTab(data.id)
      const { organizations } = data
      session.saveProfile(profileOf(data), organizations)
      session.syncStoredTokens()
      const organizationChanged = ensureActiveOrganization(organizations)
      if (organizationChanged) useEditorStore().reset()
      if (userChanged || organizationChanged) notifyProviderCatalogContextChanged()
    } catch (e) {
      // Only clear auth state on confirmed auth failures (401 after failed refresh).
      // api.ts already handles 401 by clearing the stored session and redirecting to /login.
      // For network errors or server errors (5xx), keep tokens so the user stays
      // logged in and can retry — don't force logout on transient failures.
      if (e instanceof ApiRequestError && e.status === 401) {
        session.clearAuth()
      }
    }
  }

  /** Rename the signed-in user; throws the server's refusal. */
  async function updateProfile(input: ProfileUpdateInput): Promise<void> {
    const data = await authApi.updateProfile(input)
    if (user.value?.id === data.id)
      session.saveProfile(profileOf(data), session.organizations.value)
  }

  function setActiveOrganization(orgId: string): void {
    const changed = Boolean(activeOrganizationId.value && activeOrganizationId.value !== orgId)
    if (changed) {
      clearWorkspaceDrafts()
      useEditorStore().reset()
    }
    session.storeActiveOrganization(orgId)
    if (changed) notifyProviderCatalogContextChanged()
  }

  return { fetchMe, updateProfile, setActiveOrganization }
}

/** Password and SSO sign-in, token refresh and the one-time start-up check. */
function createSignIn(session: SessionState, fetchMe: () => Promise<void>) {
  const { accessToken, refreshToken } = session
  const loading = ref(false)
  const initialized = ref(false)
  let initializePromise: Promise<void> | null = null

  /** Sign in with a password; resolves `null` on success, else why it failed. */
  async function login(email: string, password: string): Promise<string | null> {
    loading.value = true
    try {
      session.saveTokens(await authApi.login({ email, password }))
      await fetchMe()
      return null
    } catch (e: unknown) {
      return errorMessage(e, 'Login failed. Please try again.')
    } finally {
      loading.value = false
    }
  }

  async function loginWithTokens(tokens: TokenPair): Promise<boolean> {
    const notifications = useNotificationStore()
    loading.value = true
    try {
      session.saveTokens(tokens)
      await fetchMe()
      return true
    } catch (e: unknown) {
      const msg = errorMessage(e, 'Login failed')
      notifications.error('Login failed', msg)
      session.clearAuth()
      return false
    } finally {
      loading.value = false
    }
  }

  /** Renew an expiring access token; false only when the server refuses. */
  async function renewSession(): Promise<boolean> {
    if (!refreshToken.value) return false
    try {
      session.saveTokens(await authApi.refresh({ refresh_token: refreshToken.value }))
      return true
    } catch (e: unknown) {
      // A server that is away says nothing about the session: later requests renew it.
      return !(e instanceof ApiRequestError && (e.status === 401 || e.status === 403))
    }
  }

  /** The stored profile opens the app when the server takes long to send the current one. */
  function loadProfile(): Promise<void> {
    const loaded = fetchMe()
    if (!session.user.value) return loaded
    const enough = new Promise<void>((resolve) => setTimeout(resolve, PROFILE_WAIT_MS))
    return Promise.race([loaded, enough])
  }

  /** Refresh an expiring access token first, then load the profile with whatever token is stored. */
  async function restoreSession(): Promise<void> {
    if (accessToken.value) {
      if (isTokenExpired(accessToken.value) && !(await renewSession())) {
        // Both tokens are invalid: clear any stale state, the router guard redirects to /login.
        session.clearAuth()
        initialized.value = true
        return
      }
      await loadProfile()
    }
    initialized.value = true
  }

  /** Initialize auth state on app start (once, concurrent callers share the run). */
  async function initialize(): Promise<void> {
    if (initialized.value) return
    if (initializePromise) {
      await initializePromise
      return
    }
    initializePromise = restoreSession()
    try {
      await initializePromise
    } finally {
      initializePromise = null
    }
  }

  return {
    loading,
    initialized,
    login,
    loginWithTokens,
    initialize,
  }
}

/** Signing out of one or every device; a password change renews this device's session. */
function createSignOut(session: SessionState) {
  function forgetSession(): void {
    session.clearAuth()
    forgetUnsentTexts()
  }

  /**
   * End this device's session on the server (best effort, bounded), then forget it here.
   * The API client renews an expired access token on the way, as for every request.
   */
  async function logout(): Promise<void> {
    if (session.accessToken.value) {
      const controller = new AbortController()
      const timer = setTimeout(() => {
        controller.abort()
      }, LOGOUT_TIMEOUT_MS)
      try {
        await authApi.logout(controller.signal)
      } catch {
        // Offline, slow or already ended: this device signs out regardless.
      } finally {
        clearTimeout(timer)
      }
    }
    forgetSession()
  }

  /** Sign out every device, this one included; throws, still signed in, when the server refuses. */
  async function logoutEverywhere(): Promise<void> {
    await authApi.endAllSessions()
    forgetSession()
  }

  /**
   * Change the password. The server ends every session, this device's too, and
   * returns the tokens of a new one, which this device continues with.
   */
  async function changePassword(input: PasswordChangeInput): Promise<void> {
    session.saveTokens(await authApi.changePassword(input))
  }

  return { logout, logoutEverywhere, changePassword }
}

export const useAuthStore = defineStore('auth', () => {
  const session = createSessionState()
  const { user, organizations, activeOrganizationId } = session
  const profile = createProfileSync(session)

  const isAuthenticated = computed(() => !!session.accessToken.value)
  const activeOrganization = computed(
    () => organizations.value.find((o) => o.id === activeOrganizationId.value) ?? null,
  )
  const isAdmin = computed(() => activeOrganization.value?.role === 'admin')
  /** Manages the instance runners, which serve every organization. */
  const isInstanceAdmin = computed(() => user.value?.is_instance_admin === true)
  const hasOrganizations = computed(() => organizations.value.length > 0)

  async function createOrganization(name: string): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      const org = await orgApi.createOrganization(name)
      const { id, name: orgName, slug, role, created_at } = org
      session.saveProfile(user.value, [
        ...organizations.value,
        { id, name: orgName, slug, role, created_at },
      ])
      profile.setActiveOrganization(org.id)
      notifications.success('Organization created', `"${org.name}" is ready.`)
      return true
    } catch (e: unknown) {
      const msg = errorMessage(e, 'Failed to create organization')
      notifications.error('Creation failed', msg)
      return false
    }
  }

  return {
    accessToken: session.accessToken,
    refreshToken: session.refreshToken,
    user,
    organizations,
    activeOrganizationId,
    isAuthenticated,
    activeOrganization,
    isAdmin,
    isInstanceAdmin,
    hasOrganizations,
    ...profile,
    ...createSignIn(session, profile.fetchMe),
    ...createSignOut(session),
    createOrganization,
  }
})
