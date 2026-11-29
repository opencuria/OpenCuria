import { beforeEach, describe, expect, it, vi } from 'vitest'
import { get, post } from './api'
import {
  copyDesktopSelectionDuringGesture,
  getDesktopStatus,
  getWorkspace,
  recreateWorkspace,
  renewDesktop,
  startDesktop,
  startTerminal,
  stopDesktop,
  stopProcess,
} from './workspaces.api'

const apiMocks = vi.hoisted(() => ({ postDuringClipboardGesture: vi.fn() }))

const postDuringClipboardGesture = apiMocks.postDuringClipboardGesture

vi.mock('./api', () => {
  const get = vi.fn()
  const post = vi.fn()
  return {
    get,
    post,
    // The shared desktop API resolves the same transport per request.
    getApiClient: () => ({ get, post }),
    postDuringClipboardGesture: apiMocks.postDuringClipboardGesture,
    patch: vi.fn(),
    del: vi.fn(),
  }
})

beforeEach(() => vi.clearAllMocks())
describe('workspace paths', () => {
  it('keeps plain ids readable', () => {
    getWorkspace('ws-1')
    stopProcess('ws-1', 'proc-1')
    expect(get).toHaveBeenCalledWith('/workspaces/ws-1/')
    expect(post).toHaveBeenCalledWith('/workspaces/ws-1/processes/proc-1/stop/')
  })

  it('cannot be steered to other API paths by a crafted route id', () => {
    // `/workspaces/..%2Fapi-keys%2F%3F` reaches the view as this id.
    getWorkspace('../api-keys/?')
    startTerminal('../workspaces/other/stop/?', 80, 24)
    expect(get).toHaveBeenCalledWith('/workspaces/..%2Fapi-keys%2F%3F/')
    expect(post).toHaveBeenCalledWith(
      '/workspaces/..%2Fworkspaces%2Fother%2Fstop%2F%3F/terminal/',
      { cols: 80, rows: 24, client_id: undefined },
    )
  })
})

describe('desktop viewer transport', () => {
  const intent = { viewer_client_id: 'client-id', intent_revision: 7 }
  it('sends the same viewer intent on start, stop and renew', () => {
    startDesktop('ws', intent)
    stopDesktop('ws', intent)
    renewDesktop('ws', intent)
    expect(post).toHaveBeenNthCalledWith(1, '/workspaces/ws/desktop/', intent, undefined)
    expect(post).toHaveBeenNthCalledWith(2, '/workspaces/ws/desktop/stop/', intent, undefined)
    expect(post).toHaveBeenNthCalledWith(
      3,
      '/workspaces/ws/desktop/renew/',
      intent,
      undefined,
    )
  })
  it('passes request cancellation through desktop transport helpers', () => {
    const controller = new AbortController()
    startDesktop('ws', intent, controller.signal)
    renewDesktop('ws', intent, controller.signal)
    getDesktopStatus('ws', intent.viewer_client_id, controller.signal)

    expect(post).toHaveBeenNthCalledWith(
      1,
      '/workspaces/ws/desktop/',
      intent,
      controller.signal,
    )
    expect(post).toHaveBeenNthCalledWith(
      2,
      '/workspaces/ws/desktop/renew/',
      intent,
      controller.signal,
    )
    expect(get).toHaveBeenNthCalledWith(
      1,
      '/workspaces/ws/desktop/status/?viewer_client_id=client-id',
      controller.signal,
    )
  })
  it('associates own status but allows unaffiliated observers', () => {
    getDesktopStatus('ws', intent.viewer_client_id)
    getDesktopStatus('ws')
    expect(get).toHaveBeenNthCalledWith(
      1,
      '/workspaces/ws/desktop/status/?viewer_client_id=client-id',
      undefined,
    )
    expect(get).toHaveBeenNthCalledWith(2, '/workspaces/ws/desktop/status/', undefined)
  })
})

describe('clipboard selection transport', () => {
  it('requests selection text synchronously with the exact copy intent and shift flag', () => {
    const response = { text: 'Unicode: café — 東京 🐈' }
    vi.mocked(postDuringClipboardGesture).mockReturnValueOnce(response)

    expect(copyDesktopSelectionDuringGesture('workspace/a', window, true)).toBe(response.text)
    expect(postDuringClipboardGesture).toHaveBeenCalledOnce()
    expect(postDuringClipboardGesture).toHaveBeenCalledWith(
      '/workspaces/workspace%2Fa/desktop/clipboard/read/',
      { copy_selection: true, shift: true },
      window,
    )
  })

  it.each([undefined, null, {}, { text: 42 }, { text: null }])(
    'rejects a malformed or non-string response (%s)',
    (response) => {
      vi.mocked(postDuringClipboardGesture).mockReturnValueOnce(response as never)
      expect(() => copyDesktopSelectionDuringGesture('ws', window)).toThrow(
        'Invalid clipboard response',
      )
    },
  )
})

describe('workspace recreation transport', () => {
  it('recreates a workspace on an explicit version', () => {
    recreateWorkspace('ws', 'v3')
    expect(post).toHaveBeenCalledWith('/workspaces/ws/recreate/', { image_id: 'v3' })
  })
})
