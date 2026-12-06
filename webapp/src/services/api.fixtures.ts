/** A global fetch double for service tests that go through the real API client. */
import { vi } from 'vitest'

/** Stub `fetch` to answer `body` with `status` (no body for 204); returns the mock. */
export function stubFetch(body: unknown = {}, status = 200) {
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockImplementation(() =>
      Promise.resolve(
        status === 204
          ? new Response(null, { status })
          : new Response(JSON.stringify(body), { status }),
      ),
    )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

/** URL and method of every request the stub saw. */
export function requests(fetchMock: ReturnType<typeof stubFetch>): [string, string][] {
  return fetchMock.mock.calls.map(([url, init]) => [
    typeof url === 'string' ? url : url instanceof URL ? url.href : url.url,
    init?.method ?? 'GET',
  ])
}

/** The JSON body of the `index`-th request, parsed. */
export function requestBody(fetchMock: ReturnType<typeof stubFetch>, index = 0): unknown {
  const body = fetchMock.mock.calls[index]?.[1]?.body
  return typeof body === 'string' ? (JSON.parse(body) as unknown) : undefined
}

/** Stub `fetch` with requests that never answer and reject once aborted. */
export function stubHangingFetch() {
  const fetchMock = vi.fn<typeof fetch>(
    (_url, init) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'))
        })
      }),
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}
