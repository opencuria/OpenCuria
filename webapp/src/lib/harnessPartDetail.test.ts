import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { computed, ref } from 'vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'

import { composableHost } from '@/composables/composableHost.fixtures'
import { pinHarnessMessageKey } from './harnessMessagePin'
import {
  pinHarnessPartDetailKey,
  requestHarnessPartDetailKey,
  useHarnessPartDetail,
  type RequestHarnessPartDetail,
} from './harnessPartDetail'

/** A light finished tool part whose details are not loaded yet. */
function lightPart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'p1',
    session_id: 's1',
    message_id: 'm1',
    type: 'tool',
    state: 'completed',
    title: '',
    output: '',
    detail_loaded: false,
    ...overrides,
  }
}

/** Mount the composable for `part` with the chat panel's providers. */
function setup(request: RequestHarnessPartDetail | null, start = lightPart()) {
  const part = ref(start)
  const pinDetail = vi.fn()
  const pinMessage = vi.fn()
  let detail!: ReturnType<typeof useHarnessPartDetail>
  const wrapper = mount(
    composableHost(() => {
      detail = useHarnessPartDetail(computed(() => part.value))
    }),
    {
      global: {
        provide: {
          ...(request ? { [requestHarnessPartDetailKey as symbol]: request } : {}),
          [pinHarnessPartDetailKey as symbol]: pinDetail,
          [pinHarnessMessageKey as symbol]: pinMessage,
        },
      },
    },
  )
  return { part, detail, wrapper, pinDetail, pinMessage }
}

describe('useHarnessPartDetail', () => {
  it('loads missing details once and pins the row while it is open', async () => {
    const request = vi.fn<RequestHarnessPartDetail>(() => Promise.resolve(true))
    const { detail, pinDetail, pinMessage, wrapper } = setup(request)
    const loading = detail.load()
    expect(detail.loading.value).toBe(true)
    await detail.load()
    await loading
    expect(request).toHaveBeenCalledTimes(1)
    expect(request).toHaveBeenCalledWith('s1', 'p1')
    expect(detail.loading.value).toBe(false)
    expect(detail.error.value).toBe('')
    expect(pinDetail).toHaveBeenCalledWith('s1', 'p1', true)
    expect(pinMessage).toHaveBeenCalledWith('m1', true)
    // Unmounting releases the pins.
    wrapper.unmount()
    expect(pinDetail).toHaveBeenLastCalledWith('s1', 'p1', false)
    expect(pinMessage).toHaveBeenLastCalledWith('m1', false)
  })

  it('skips loaded, running and unrequestable parts', async () => {
    const request = vi.fn<RequestHarnessPartDetail>(() => Promise.resolve(true))
    const starts: HarnessPart[] = [
      lightPart({ detail_loaded: true }),
      // Parts without the flag carry their details.
      { id: 'p1', session_id: 's1', type: 'tool', state: 'completed', title: '', output: '' },
      lightPart({ state: 'running' }),
      lightPart({ state: 'pending' }),
    ]
    for (const start of starts) {
      await setup(request, start).detail.load()
    }
    expect(request).not.toHaveBeenCalled()
    const { detail, pinDetail } = setup(null)
    await detail.load()
    expect(pinDetail).not.toHaveBeenCalled()
  })

  it('explains details that are not there yet or failed to load', async () => {
    const missing = setup(() => Promise.resolve(false))
    await missing.detail.load()
    expect(missing.detail.error.value).toBe('Details are not available yet')

    // The part loaded its details while the request ran: no error.
    const raced = setup(() => {
      raced.part.value = lightPart({ detail_loaded: true })
      return Promise.resolve(false)
    })
    await raced.detail.load()
    expect(raced.detail.error.value).toBe('')

    const failed = setup(() => Promise.reject(new Error('Session gone')))
    await failed.detail.load()
    expect(failed.detail.error.value).toBe('Session gone')
    // Rejections that are not errors get a generic message.
    const thrown = setup(vi.fn<RequestHarnessPartDetail>().mockRejectedValue('boom'))
    await thrown.detail.load()
    expect(thrown.detail.error.value).toBe('Failed to load details')
  })

  it('pins on expand and releases on collapse', () => {
    const { detail, pinDetail, pinMessage, wrapper } = setup(null)
    detail.setExpanded(true)
    detail.setExpanded(false)
    expect(pinDetail.mock.calls).toEqual([
      ['s1', 'p1', true],
      ['s1', 'p1', false],
    ])
    expect(pinMessage.mock.calls).toEqual([
      ['m1', true],
      ['m1', false],
    ])
    detail.setExpanded(false)
    wrapper.unmount()
    expect(pinDetail).toHaveBeenCalledTimes(2)
  })
})
