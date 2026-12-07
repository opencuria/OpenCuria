import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildImageDefinition } from '@opencuria/client/types/images.fixtures'

import ImageDefinitionSummary from './ImageDefinitionSummary.vue'
import ImageStatusBadge from './ImageStatusBadge.vue'

describe('ImageDefinitionSummary', () => {
  it('joins the facts that are set', () => {
    const full = mount(ImageDefinitionSummary, {
      props: {
        definition: buildImageDefinition({
          name: 'Python',
          is_standard: true,
          description: 'Python tools',
        }),
      },
    })
    expect(full.text()).toContain('Python')
    expect(full.find('.block').text()).toBe('Standard · ubuntu:24.04 · Python tools')
    const plain = mount(ImageDefinitionSummary, {
      props: { definition: buildImageDefinition({ base_distro: 'ubuntu:22.04' }) },
    })
    expect(plain.find('.block').text()).toBe('ubuntu:22.04')
  })

  it('shows the status across runners', () => {
    const wrapper = mount(ImageDefinitionSummary, {
      props: {
        definition: buildImageDefinition({
          runner_build_summary: { active: 1, building: 1, failed: 0, inactive: 0, removing: 0 },
        }),
      },
    })
    expect(wrapper.getComponent(ImageStatusBadge).props('status')).toEqual({
      label: 'Building',
      tone: 'progress',
    })
  })
})
