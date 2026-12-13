import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import type { HarnessEngine } from '@opencuria/chat-core/harnessModels'

import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import ComposerModeMenu from './ComposerModeMenu.vue'

const ENGINES: HarnessEngine[] = [
  {
    id: 'native',
    name: 'OpenCuria',
    modes: ['build', 'plan'],
    connected: true,
    default_model: null,
    default_effort: null,
  },
  {
    id: 'claude',
    name: 'Claude',
    modes: ['build', 'plan'],
    connected: false,
    default_model: null,
    default_effort: null,
  },
]

const stubs = {
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    inheritAttrs: false,
    props: ['disabled'],
    emits: ['click'],
    template:
      '<button type="button" v-bind="$attrs" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
}

function mountMenu(
  props: {
    harnessId?: HarnessId
    mode?: HarnessSessionMode
    engineLocked?: boolean
    engineUnavailable?: (id: HarnessId) => boolean
  } = {},
) {
  return mount(ComposerModeMenu, {
    props: {
      engines: ENGINES,
      harnessId: 'native',
      mode: 'build',
      engineUnavailable: (id: HarnessId) => id === 'claude',
      ...props,
    },
    global: { stubs },
  })
}

function item(wrapper: ReturnType<typeof mountMenu>, id: string) {
  return wrapper.get(`[data-testid="composer-mode-${id}"]`)
}

describe('ComposerModeMenu', () => {
  it('names the engine and mode and marks the current choice', () => {
    const wrapper = mountMenu({ mode: 'plan' })
    expect(wrapper.get('[data-testid="composer-mode-trigger"]').text()).toBe('OpenCuria Plan')
    expect(item(wrapper, 'native-plan').find('svg.ml-auto').exists()).toBe(true)
    expect(item(wrapper, 'native-build').find('svg.ml-auto').exists()).toBe(false)
  })

  it('switches mode and engine', async () => {
    const wrapper = mountMenu({ engineUnavailable: () => false })
    await item(wrapper, 'native-plan').trigger('click')
    await item(wrapper, 'claude-build').trigger('click')
    expect(wrapper.emitted('select')).toEqual([
      ['native', 'plan'],
      ['claude', 'build'],
    ])
  })

  it('sends to provider settings for an engine that is not connected', async () => {
    const wrapper = mountMenu()
    expect(item(wrapper, 'claude-build').attributes('disabled')).toBeDefined()
    expect(item(wrapper, 'claude-build').attributes('title')).toBe(
      'Connect Claude in Provider settings first.',
    )
    expect(wrapper.find('[data-testid="native-provider-settings"]').exists()).toBe(false)
    await wrapper.get('[data-testid="claude-provider-settings"]').trigger('click')
    expect(wrapper.emitted('open-settings')).toHaveLength(1)
  })

  it('keeps an existing chat on its engine', () => {
    const wrapper = mountMenu({ harnessId: 'claude', engineLocked: true })
    expect(item(wrapper, 'native-build').attributes('disabled')).toBeDefined()
    expect(item(wrapper, 'claude-plan').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-testid="composer-mode-trigger"]').text()).toBe('Claude Build')
  })
})
