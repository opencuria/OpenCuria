import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick, ref } from 'vue'

import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { resetWorkspaceFiles } from '@/services/workspaceFiles.fixtures'
import { FakeResizeObserver } from '@/components/observers.fixtures'
import HarnessMentionImages from './HarnessMentionImages.vue'
import HarnessUserBubble from './HarnessUserBubble.vue'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

function mountBubble(text: string) {
  return mount(HarnessUserBubble, {
    props: { text },
    global: { provide: { [harnessWorkspaceIdKey as symbol]: ref('ws-bubble') } },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  resetWorkspaceFiles()
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('HarnessUserBubble', () => {
  it('shows the message with thumbnails of the images it mentions', async () => {
    const wrapper = mountBubble('Compare @file:/workspace/shot.png with @file:/workspace/a.ts')
    await nextTick()
    await flushPromises()
    expect(wrapper.get('[data-testid="harness-user-bubble"]').text()).toContain('Compare')
    const strip = wrapper.getComponent(HarnessMentionImages)
    expect(strip.props('workspaceId')).toBe('ws-bubble')
    expect(strip.props('tokens').map((token) => token.path)).toEqual(['/workspace/shot.png'])
  })

  it('has no thumbnail strip without image mentions', async () => {
    const wrapper = mountBubble('Plain text with @file:/workspace/a.ts')
    await nextTick()
    expect(wrapper.findComponent(HarnessMentionImages).exists()).toBe(false)
  })
})
