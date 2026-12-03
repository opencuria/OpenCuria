import { describe, expect, it } from 'vitest'
import { nextTick, ref } from 'vue'
import { useRequestPages } from './useRequestPages'

describe('useRequestPages', () => {
  it('shows one request per page and stays within a shrinking list', async () => {
    const requests = ref([
      { id: 'a', agent_name: null },
      { id: 'b', agent_name: 'explore' },
    ])
    const pages = useRequestPages(() => requests.value)
    expect(pages.total.value).toBe(2)
    expect(pages.request.value?.id).toBe('a')
    expect(pages.sourceLabel.value).toBeNull()

    pages.page.value = 1
    expect(pages.request.value?.id).toBe('b')
    expect(pages.sourceLabel.value).not.toBeNull()

    requests.value = [{ id: 'a', agent_name: null }]
    await nextTick()
    expect(pages.page.value).toBe(0)
    requests.value = []
    expect(pages.request.value).toBeNull()
  })
})
