/**
 * Shared REST transport for the webapp.
 *
 * Authentication, retries, response parsing, and structured errors are owned by
 * `@opencuria/client`; the Socket.IO adapter shares its auth context.
 */
import { ApiClient, ApiRequestError, type FetchLike } from '@opencuria/client/api'
import {
  accessToken,
  activeOrganizationId,
  clearStoredAuth,
  refreshToken,
  storeTokens,
} from '@/lib/authStorage'
import { clearQuestionInputCaches } from '@/lib/questionInputCache'
import { getConfig } from './config'

let client: ApiClient | null = null
let clientBaseUrl = ''

function getApiBaseUrl(): string {
  return getConfig().apiBaseUrl
}

/** Share REST authentication and organization context with the realtime transport. */
export function getApiClient(): ApiClient {
  const apiBaseUrl = getApiBaseUrl()
  if (!client || clientBaseUrl !== apiBaseUrl) {
    clientBaseUrl = apiBaseUrl
    client = new ApiClient({
      apiBaseUrl,
      getAccessToken: accessToken,
      getRefreshToken: refreshToken,
      setTokens: storeTokens,
      getOrganizationId: activeOrganizationId,
      onAuthenticationExpired: () => {
        clearQuestionInputCaches()
        clearStoredAuth()
        window.location.href = '/login'
      },
      // Resolve fetch per request, so spies and polyfills installed after
      // module import are used.
      fetch: ((...args) => globalThis.fetch(...args)) as FetchLike,
      credentials: 'same-origin',
    })
  }
  return client
}

function getAuthHeaders(): Record<string, string> {
  const headers: Record<string, string> = {}
  const token = accessToken()
  const organizationId = activeOrganizationId()
  if (token) headers.Authorization = `Bearer ${token}`
  if (organizationId) headers['X-Organization-Id'] = organizationId
  return headers
}

/**
 * HTTP desktop copy must finish inside Safari's original trusted key handler.
 * Keep this exceptional synchronous transport out of normal API actions.
 */
export function postDuringClipboardGesture<T>(path: string, body: unknown, context: Window): T {
  const win = context as Window & typeof globalThis
  const xhr = new win.XMLHttpRequest()
  xhr.open('POST', `${getApiBaseUrl()}${path}`, false)
  for (const [key, value] of Object.entries({
    'Content-Type': 'application/json',
    ...getAuthHeaders(),
  })) {
    xhr.setRequestHeader(key, value)
  }
  xhr.send(JSON.stringify(body))
  // Never refresh/retry a non-idempotent selection copy inside this gesture.
  if (xhr.status < 200 || xhr.status >= 300) {
    throw new ApiRequestError(xhr.status, 'Unable to copy the desktop selection')
  }
  return JSON.parse(xhr.responseText) as T
}

export function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  return getApiClient().get<T>(path, signal)
}

export function post<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  return getApiClient().post<T>(path, body, signal)
}

export function del<T>(path: string): Promise<T> {
  return getApiClient().delete<T>(path)
}

export function patch<T>(path: string, body?: unknown): Promise<T> {
  return getApiClient().patch<T>(path, body)
}

export function put<T>(path: string, body?: unknown): Promise<T> {
  return getApiClient().put<T>(path, body)
}
