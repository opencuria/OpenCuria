import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'

import { requestHarnessPartDetailKey } from '@/lib/harnessPartDetail'
import { composableHost } from './composableHost.fixtures'
import { useExpandablePartDetail } from './useExpandablePartDetail'

const PART: HarnessPart = {
  id: 'p1',
  session_id: 's1',
  type: 'tool',
  state: 'completed',
  title: '',
  output: '',
  detail_loaded: false,
}

function setup(reloadWhenSettled = false, part = PART) {
  const request = vi.fn(() => Promise.resolve(false))
  const current = ref(part)
  let result!: ReturnType<typeof useExpandablePartDetail>
  mount(
    composableHost(() => {
      result = useExpandablePartDetail(() => current.value, { reloadWhenSettled })
    }),
    { global: { provide: { [requestHarnessPartDetailKey as symbol]: request } } },
  )
  return { request, result, current }
}

describe('useExpandablePartDetail', () => {
  it('loads the detail when the row opens', async () => {
    const { request, result } = setup()
    await flushPromises()
    expect(request).not.toHaveBeenCalled()
    result.open.value = true
    await flushPromises()
    expect(request).toHaveBeenCalledWith('s1', 'p1')
    result.open.value = false
    await flushPromises()
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('loads the final detail when an open running part settles, if asked to', async () => {
    const running: HarnessPart = { ...PART, state: 'running' }
    const plain = setup(false, running)
    plain.result.open.value = true
    await flushPromises()
    plain.current.value = { ...PART, state: 'completed' }
    await flushPromises()
    expect(plain.request).not.toHaveBeenCalled()

    const settling = setup(true, running)
    settling.current.value = { ...PART, state: 'completed' }
    await flushPromises()
    expect(settling.request).not.toHaveBeenCalled()
    settling.result.open.value = true
    settling.current.value = { ...PART, state: 'running' }
    await flushPromises()
    settling.current.value = { ...PART, state: 'error' }
    await flushPromises()
    expect(settling.request).toHaveBeenCalledTimes(1)
  })
})
