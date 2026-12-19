import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { ref } from 'vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'

import HarnessDesktopControlCard from './HarnessDesktopControlCard.vue'
import { useDesktopStore } from '@/stores/desktop'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'

const session = vi.hoisted(() => ({
  takeControl: vi.fn(),
  releaseControl: vi.fn(),
  takeControlBusy: { value: false },
}))
vi.mock('@/composables/useDesktopSession', () => ({ useDesktopSession: () => session }))

function request(state: HarnessPart['state']): HarnessPart {
  return {
    id: 'part-1',
    session_id: 's1',
    type: 'tool',
    state,
    title: 'Desktop: waiting for you to take over',
    output: '',
    display: { tool: 'mcp_computer-use_cua_repl_desktop', desktop_control: { reason: '2FA' } },
  }
}

function mountCard(state: HarnessPart['state'] = 'running') {
  return mount(HarnessDesktopControlCard, {
    props: { part: request(state) },
    global: { provide: { [harnessWorkspaceIdKey as symbol]: ref('ws-1') } },
  })
}

describe('HarnessDesktopControlCard', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('opens the desktop and takes control once the viewer is held', async () => {
    const store = useDesktopStore()
    const wrapper = mountCard()
    expect(wrapper.text()).toContain('The agent asks you to take over the desktop')
    expect(wrapper.text()).toContain('2FA')
    expect(store.controlRequested).toBe(true)

    await wrapper.get('[data-testid="harness-desktop-control-take"]').trigger('click')
    expect(store.isOpen).toBe(true)
    expect(session.takeControl).not.toHaveBeenCalled()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    store.setViewerIntent(1, 'held')
    await flushPromises()

    expect(session.takeControl).toHaveBeenCalledOnce()
  })

  it('gives control back from the card while the agent waits', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    store.setControl(true, true)
    const wrapper = mountCard()

    await wrapper.get('[data-testid="harness-desktop-control-release"]').trigger('click')

    expect(session.releaseControl).toHaveBeenCalledOnce()
  })

  it('settles the request once the agent continued', () => {
    const store = useDesktopStore()
    const wrapper = mountCard('completed')

    expect(wrapper.text()).toContain('You gave control back')
    expect(wrapper.find('button').exists()).toBe(false)
    expect(store.controlRequested).toBe(false)
    const waiting = mountCard()
    expect(store.controlRequested).toBe(true)
    waiting.unmount()
    expect(store.controlRequested).toBe(false)
  })
})
