import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ref } from 'vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'

import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { FakeResizeObserver } from '@/components/observers.fixtures'
import HarnessMentionImages from '../HarnessMentionImages.vue'
import ToolDetailDefault from './ToolDetailDefault.vue'
import { MEDIA, makePart } from './toolDetails.fixtures'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

function mountDetail(part: HarnessPart) {
  return mount(ToolDetailDefault, {
    props: { part },
    global: {
      provide: { [harnessWorkspaceIdKey as symbol]: ref('ws-tool') },
      stubs: { HarnessMentionImages: true },
    },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ToolDetailDefault', () => {
  it('names the tool and pretty-prints JSON input and output', () => {
    const wrapper = mountDetail(
      makePart({
        tool: 'mcp_lookup',
        input: { arguments: '{"query":"auth"}' },
        output: '{"hits":1}',
      }),
    )
    expect(wrapper.get('code').text()).toBe('mcp_lookup')
    expect(wrapper.get('[data-testid="tool-detail-default-input"]').text()).toBe(
      '{\n  "query": "auth"\n}',
    )
    expect(wrapper.get('[data-testid="tool-detail-default-output"]').text()).toBe(
      '{\n  "hits": 1\n}',
    )
  })

  it('keeps plain text output, colours errors and shows a running step', () => {
    const failed = mountDetail(makePart({ title: 'Lookup', state: 'error', output: 'Timed out' }))
    expect(failed.get('code').text()).toBe('Lookup')
    expect(failed.find('[data-testid="tool-detail-default-input"]').exists()).toBe(false)
    const output = failed.get('[data-testid="tool-detail-default-output"]')
    expect(output.text()).toBe('Timed out')
    expect(output.classes()).toContain('text-destructive')

    const running = mountDetail(makePart({ state: 'running' }))
    expect(running.get('code').text()).toBe('tool')
    expect(running.text()).toContain('Running…')
  })

  it('shows image attachments from the workspace only', () => {
    const wrapper = mountDetail(
      makePart({
        meta: {
          attachments: [
            { type: 'file', mime: 'image/png', path: `${MEDIA}/a.png` },
            { type: 'file', mime: 'text/plain', path: `${MEDIA}/b.txt` },
          ],
        },
      }),
    )
    const strip = wrapper.getComponent(HarnessMentionImages)
    expect(strip.props('workspaceId')).toBe('ws-tool')
    expect(strip.props('tokens')).toEqual([
      { kind: 'file', path: `${MEDIA}/a.png`, label: 'Image attachment 1', start: 0, end: 0 },
    ])
    expect(mountDetail(makePart()).findComponent(HarnessMentionImages).exists()).toBe(false)
  })
})
