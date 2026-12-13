import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { Server } from '@lucide/vue'

import PluginEntryHeader from './PluginEntryHeader.vue'

function mountHeader(props: { open?: boolean; errors?: string[]; monoSummary?: boolean } = {}) {
  return mount(PluginEntryHeader, {
    props: {
      icon: Server,
      title: 'GitHub',
      summary: 'npx github-mcp',
      open: false,
      errors: [],
      removeTestId: 'remove-server-1',
      disabled: false,
      ...props,
    },
    global: {
      stubs: { CollapsibleTrigger: { template: '<button type="button"><slot /></button>' } },
    },
  })
}

describe('PluginEntryHeader', () => {
  it('summarises a collapsed entry and its first error', () => {
    const wrapper = mountHeader({ errors: ['Command required', 'Other'], monoSummary: true })
    expect(wrapper.text()).toContain('npx github-mcp')
    expect(wrapper.get('.font-mono').text()).toBe('npx github-mcp')
    expect(wrapper.get('.text-destructive').text()).toBe('Command required')
  })

  it('hides summary and error while open', () => {
    const wrapper = mountHeader({ open: true, errors: ['Command required'] })
    expect(wrapper.text()).not.toContain('npx github-mcp')
    expect(wrapper.find('.text-destructive').exists()).toBe(false)
    expect(wrapper.find('.rotate-90').exists()).toBe(true)
  })

  it('removes the entry unless disabled', async () => {
    const wrapper = mountHeader()
    const remove = wrapper.get('[data-testid="remove-server-1"]')
    expect(remove.attributes('aria-label')).toBe('Remove GitHub')
    await remove.trigger('click')
    expect(wrapper.emitted('remove')).toHaveLength(1)
    const disabled = mount(PluginEntryHeader, {
      props: { ...mountHeader().props(), disabled: true },
      global: { stubs: { CollapsibleTrigger: true } },
    })
    expect(disabled.get('[data-testid="remove-server-1"]').attributes('disabled')).toBeDefined()
  })
})
