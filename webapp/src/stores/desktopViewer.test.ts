import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { isReactive } from 'vue'
import { buildDesktopStatus } from '@opencuria/chat-core/desktopViewer.fixtures'

import * as api from '@/services/workspaces.api'
import {
  acquireDesktopViewer,
  closeDesktopViewer,
  desktopViewerClientId,
  desktopViewerSession,
  refreshDesktopViewer,
  releaseDesktopViewer,
  retainDesktopViewer,
} from './desktopViewer'

vi.mock('@/services/workspaces.api', () => ({
  startDesktop: vi.fn(() => Promise.resolve({ task_id: 't' })),
  stopDesktop: vi.fn(() => Promise.resolve({ task_id: 't' })),
  renewDesktop: vi.fn(() =>
    Promise.resolve({ epoch: 'e1', revision: 1, viewer_lease_state: 'held' }),
  ),
  getDesktopStatus: vi.fn(),
}))

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('desktop viewer store', () => {
  it('keeps one reactive session per workspace with a tab-local viewer id', () => {
    const session = desktopViewerSession('ws-1')
    expect(isReactive(session)).toBe(true)
    expect(desktopViewerSession('ws-1')).toBe(session)
    expect(desktopViewerSession('ws-2')).not.toBe(session)
    expect(desktopViewerClientId).toMatch(/^[0-9a-f-]{36}$/)
  })

  it('reads the status for this viewer through the workspace REST functions', async () => {
    vi.mocked(api.getDesktopStatus).mockResolvedValue(
      buildDesktopStatus({ active: false, viewer_lease_state: 'none' }),
    )
    await refreshDesktopViewer('ws-status')
    expect(api.getDesktopStatus).toHaveBeenCalledWith(
      'ws-status',
      desktopViewerClientId,
      expect.anything(),
    )
  })

  it('starts the desktop for a wanted viewer and releases it after the grace', async () => {
    vi.mocked(api.getDesktopStatus).mockResolvedValue(
      buildDesktopStatus({
        active: true,
        proxy_url: '/ws/desktop/ws-3/',
        viewer_held: true,
        viewer_lease_state: 'held',
        revision: 1,
        epoch: 'e1',
      }),
    )
    const surface = {}
    retainDesktopViewer('ws-3', surface)
    void acquireDesktopViewer('ws-3')
    await vi.advanceTimersByTimeAsync(0)
    expect(api.startDesktop).toHaveBeenCalledWith(
      'ws-3',
      expect.objectContaining({ viewer_client_id: desktopViewerClientId }),
      expect.anything(),
    )
    const released = releaseDesktopViewer('ws-3', surface)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.stopDesktop).toHaveBeenCalledWith(
      'ws-3',
      expect.objectContaining({ viewer_client_id: desktopViewerClientId }),
    )
    await expect(released).resolves.toBe(true)
    await expect(closeDesktopViewer('ws-3')).resolves.toBeDefined()
  })
})
