/**
 * Shared REST transport for the webapp.
 *
 * Authentication, retries, response parsing, and structured errors are owned by
 * `@opencuria/client`; the Socket.IO adapter shares its auth context.
 */
import { ApiClient, ApiRequestError, type FetchLike } from '@opencuria/client/api'
import type { ApiPath, CallArgs, Operation, SuccessBody } from '@opencuria/client/restContract'
import {
  accessToken,
  activeOrganizationId,
  clearStoredAuth,
  refreshToken,
  storeTokens,
} from '@/lib/storedSession'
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
  if (token) headers['Authorization'] = `Bearer ${token}`
  if (organizationId) headers['X-Organization-Id'] = organizationId
  return headers
}

/** The XMLHttpRequest members the clipboard gesture uses. */
type GestureRequest = Pick<
  XMLHttpRequest,
  'open' | 'setRequestHeader' | 'send' | 'status' | 'responseText'
>

/** The realm (the focused frame) whose XMLHttpRequest sends a gesture request. */
export interface RequestRealm {
  XMLHttpRequest: new () => GestureRequest
}

/**
 * HTTP desktop copy must finish inside Safari's original trusted key handler.
 * Keep this exceptional synchronous transport out of normal API actions.
 * Returns the parsed JSON body, which the caller validates.
 */
export function postDuringClipboardGesture(
  path: string,
  body: unknown,
  realm: RequestRealm,
): unknown {
  const xhr = new realm.XMLHttpRequest()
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
  return JSON.parse(xhr.responseText) as unknown
}

export function get<P extends ApiPath<'get'>>(
  path: P,
  ...options: CallArgs<Operation<'get', P>>
): Promise<SuccessBody<Operation<'get', P>>> {
  return getApiClient().get(path, ...options)
}

export function post<P extends ApiPath<'post'>>(
  path: P,
  ...options: CallArgs<Operation<'post', P>>
): Promise<SuccessBody<Operation<'post', P>>> {
  return getApiClient().post(path, ...options)
}

export function del<P extends ApiPath<'delete'>>(
  path: P,
  ...options: CallArgs<Operation<'delete', P>>
): Promise<SuccessBody<Operation<'delete', P>>> {
  return getApiClient().delete(path, ...options)
}

export function patch<P extends ApiPath<'patch'>>(
  path: P,
  ...options: CallArgs<Operation<'patch', P>>
): Promise<SuccessBody<Operation<'patch', P>>> {
  return getApiClient().patch(path, ...options)
}

export function put<P extends ApiPath<'put'>>(
  path: P,
  ...options: CallArgs<Operation<'put', P>>
): Promise<SuccessBody<Operation<'put', P>>> {
  return getApiClient().put(path, ...options)
}
