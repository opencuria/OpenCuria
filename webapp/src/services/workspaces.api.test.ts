import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiUrl, type UntypedCallOptions } from '@opencuria/client/restContract'
import { get, post } from './api'
import {
  copyDesktopSelectionDuringGesture,
  getDesktopStatus,
  getWorkspace,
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

/** The request URL and body of the `index`-th call of a mocked transport method. */
function sent(method: typeof get | typeof post, index = 0) {
  const call: unknown[] = vi.mocked(method).mock.calls[index] ?? []
  const [path, options = {}] = call as [string, UntypedCallOptions | undefined]
  return { url: apiUrl(path, options), body: options.body, signal: options.signal }
}

describe('workspace paths', () => {
  it('keeps plain ids readable', () => {
    void getWorkspace('ws-1')
    void stopProcess('ws-1', 'proc-1')
    expect(sent(get).url).toBe('/workspaces/ws-1/')
    expect(sent(post).url).toBe('/workspaces/ws-1/processes/proc-1/stop/')
  })

  it('cannot be steered to other API paths by a crafted route id', () => {
    // `/workspaces/..%2Fapi-keys%2F%3F` reaches the view as this id.
    void getWorkspace('../api-keys/?')
    void startTerminal('../workspaces/other/stop/?', 80, 24)
    expect(sent(get).url).toBe('/workspaces/..%2Fapi-keys%2F%3F/')
    expect(sent(post)).toMatchObject({
      url: '/workspaces/..%2Fworkspaces%2Fother%2Fstop%2F%3F/terminal/',
      body: { cols: 80, rows: 24 },
    })
  })
})

describe('desktop viewer transport', () => {
  const intent = { viewer_client_id: 'client-id', intent_revision: 7 }
  it('sends the same viewer intent on start, stop and renew', () => {
    void startDesktop('ws', intent)
    void stopDesktop('ws', intent)
    void renewDesktop('ws', intent)
    expect([0, 1, 2].map((index) => sent(post, index))).toEqual([
      { url: '/workspaces/ws/desktop/', body: intent, signal: undefined },
      { url: '/workspaces/ws/desktop/stop/', body: intent, signal: undefined },
      { url: '/workspaces/ws/desktop/renew/', body: intent, signal: undefined },
    ])
  })
  it('associates own status but allows unaffiliated observers', () => {
    void getDesktopStatus('ws', intent.viewer_client_id)
    void getDesktopStatus('ws')
    expect(sent(get, 0).url).toBe('/workspaces/ws/desktop/status/?viewer_client_id=client-id')
    expect(sent(get, 1).url).toBe('/workspaces/ws/desktop/status/')
  })
})

describe('clipboard selection transport', () => {
  it.each([undefined, null, {}, { text: 42 }, { text: null }])(
    'rejects a malformed or non-string response (%s)',
    (response) => {
      vi.mocked(postDuringClipboardGesture).mockReturnValueOnce(response)
      expect(() => copyDesktopSelectionDuringGesture('ws', window)).toThrow(
        'Invalid clipboard response',
      )
    },
  )
})
