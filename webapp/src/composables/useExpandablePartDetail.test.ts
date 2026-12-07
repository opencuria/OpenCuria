import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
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

function setup() {
  const request = vi.fn(() => Promise.resolve(true))
  let result!: ReturnType<typeof useExpandablePartDetail>
  mount(
    composableHost(() => {
      result = useExpandablePartDetail(() => PART)
    }),
    { global: { provide: { [requestHarnessPartDetailKey as symbol]: request } } },
  )
  return { request, result }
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
})
