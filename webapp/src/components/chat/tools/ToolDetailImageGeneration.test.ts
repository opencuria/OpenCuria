import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref } from 'vue'
import HarnessMentionImages from '../HarnessMentionImages.vue'
import ToolDetailImageGeneration from './ToolDetailImageGeneration.vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { FakeResizeObserver } from '@/components/observers.fixtures'
import { MEDIA, makePart } from './toolDetails.fixtures'

describe('tool detail components', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  })

  it('shows generated image prompt, saved path, and sanitized workspace images', () => {
    const wrapper = mount(ToolDetailImageGeneration, {
      props: {
        part: makePart({
          tool: 'image_generation',
          input: { arguments: '{"prompt":"a blue bird","transparent_background":true}' },
          output: '{"savedPath":"/workspace/bird.png","status":"saved"}',
          meta: {
            attachments: [
              { type: 'file', mime: 'image/png', path: `${MEDIA}/bird.png` },
              { type: 'file', mime: 'image/png', url: 'https://example.com/unsafe.png' },
            ],
          },
        }),
      },
      global: {
        stubs: { HarnessMentionImages: true },
        provide: { [harnessWorkspaceIdKey as symbol]: ref('workspace-a') },
      },
    })
    expect(wrapper.text()).toContain('a blue bird')
    expect(wrapper.text()).toContain('/workspace/bird.png')
    expect(wrapper.getComponent(HarnessMentionImages).props('tokens')).toEqual([
      { kind: 'file', path: `${MEDIA}/bird.png`, label: 'Generated image 1', start: 0, end: 0 },
    ])
  })
})
