import { vi } from 'vitest'
import { effectScope, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises } from '@vue/test-utils'
import { useDesktopSession } from './useDesktopSession'
import { desktopViewerSession } from '../stores/desktopViewer'
import * as api from '@/services/workspaces.api'
import { copyToClipboard } from '@/stores/clipboard'
import { present } from '@/components/queries.fixtures'
import { desktopNotifications } from './desktopSessionModules.fixtures'

/*
 * Shared setup for the useDesktopSession tests. Every test file mocks
 * `@/stores/clipboard`, `@/services/workspaces.api`, `@/stores/notifications` and
 * `@/services/socket` itself (with the doubles of ./desktopSessionModules.fixtures),
 * because vi.mock is hoisted per file.
 */

const scopes: ReturnType<typeof effectScope>[] = []
const restoreClipboardStubs: (() => void)[] = []

export function stubExecCommand(order: string[] = [], commandResult = true) {
  const descriptor = Object.getOwnPropertyDescriptor(document, 'execCommand')
  const setData = vi.fn()
  const exec = vi.fn(() => {
    order.push('execCommand')
    const event = new Event('copy', { bubbles: true, cancelable: true })
    Object.defineProperty(event, 'clipboardData', { value: { setData } })
    document.dispatchEvent(event)
    return commandResult
  })
  Object.defineProperty(document, 'execCommand', { configurable: true, value: exec })
  restoreClipboardStubs.push(() => {
    if (descriptor) Object.defineProperty(document, 'execCommand', descriptor)
    else Reflect.deleteProperty(document, 'execCommand')
  })
  return { exec, setData }
}

export function clipboardCopyCalls(): Parameters<typeof copyToClipboard>[] {
  return vi.mocked(copyToClipboard).mock.calls
}

export function stubNavigatorClipboard(
  clipboard: { readText?: () => Promise<string> } | undefined,
): void {
  const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: clipboard })
  restoreClipboardStubs.push(() => {
    if (descriptor) Object.defineProperty(navigator, 'clipboard', descriptor)
    else Reflect.deleteProperty(navigator, 'clipboard')
  })
}
export function surface(id: string, observer = false) {
  const scope = effectScope()
  scopes.push(scope)
  const workspaceId = ref(id)
  const session = present(scope.run(() => useDesktopSession(workspaceId, { observer })))
  return { scope, session, workspaceId }
}
export function status(id: string, state = 'held', epoch = 'epoch-1') {
  return {
    active: true,
    proxy_url: `/ws/desktop/${id}/`,
    viewer_held: true,
    computer_use_active: false,
    user_control: false,
    own_control: false,
    mcp_active: true,
    holder_count: 2,
    viewer_lease_state: state,
    revision: desktopViewerSession(id).revision,
    epoch,
  }
}

/** Fresh Pinia, fake timers and a held desktop for every status/renew call. */
export function setupDesktopSessionTest(): void {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  desktopNotifications.success.mockReset()
  desktopNotifications.error.mockReset()
  vi.useFakeTimers()
  vi.mocked(api.startDesktop).mockResolvedValue({ task_id: 'start' })
  vi.mocked(api.stopDesktop).mockResolvedValue({ task_id: 'stop' })
  vi.mocked(api.getDesktopStatus).mockImplementation((id) => Promise.resolve(status(id)))
  vi.mocked(api.renewDesktop).mockImplementation((id) => Promise.resolve(status(id)))
  vi.mocked(copyToClipboard).mockImplementation(() => Promise.resolve(true))
}

export async function teardownDesktopSessionTest(): Promise<void> {
  scopes.splice(0).forEach((scope) => {
    scope.stop()
  })
  restoreClipboardStubs
    .splice(0)
    .reverse()
    .forEach((restore) => {
      restore()
    })
  await flushPromises()
  vi.useRealTimers()
}
